"""Local episode search and cross-episode montage matching."""
from __future__ import annotations
from dataclasses import replace
from pathlib import Path
import re
import numpy as np

from . import match as m, adaptive


def natural(path):
    return [int(v) if v.isdecimal() else v.casefold() for v in re.split(r'(\d+)', str(path))]


def unique_sources(paths):
    return sorted(dict.fromkeys(Path(p).resolve() for p in paths), key=natural)


def gaps(results, duration, minimum=.30):
    if not results or results[0].ref_start is None:
        return []
    blank, last = [], 0.
    for c in sorted(results, key=lambda x:x.ref_start):
        if c.ref_start-last >= minimum:
            blank.append((last, c.ref_start))
        last = max(last,c.ref_end)
    if duration-last >= minimum:
        blank.append((last,duration))
    return blank


def seeds(indexes, vectors, reliable, say):
    """Compete 1.5s windows against every episode. Bound the largest dot product."""
    width, stride = (4, 1) if len(vectors)<=30*m.INDEX_FPS else (6, 2)
    positions = np.arange(0, len(vectors)-width+1, stride)
    if not len(positions):
        return
    quality = np.full(len(positions),-2.,dtype=np.float32)
    runner = quality.copy()
    episode = np.full(len(positions),-1,dtype=int)
    peak = np.zeros(len(positions),dtype=int)
    for ep, index in indexes:
        if len(index) < width:
            continue
        say(f'分段搜索 · 正片 {ep+1:02d} · 在整集中比对滑动窗口')
        for begin in range(0,len(positions),60):
            m.checkpoint()
            rows = slice(begin,begin+60)
            pos = positions[rows]
            first, stop = pos[0], pos[-1]+width
            mask = reliable[first:stop]
            count = sum(mask[k:k+len(pos)*stride:stride].astype(int) for k in range(width))
            if not np.any(count>=4):
                continue
            for left in range(0,len(index)-width+1,8192):
                m.checkpoint()
                size = min(8192,len(index)-width+1-left)
                sim = vectors[first:stop] @ index[left:left+size+width-1].T
                sim[~mask] = 0
                scores = np.zeros((len(pos),size),dtype=np.float32)
                for k in range(width):
                    scores += sim[k:k+len(pos)*stride:stride,k:k+size]
                scores /= np.maximum(count[:,None],1)
                scores[count<4] = -2.
                top = scores.argmax(axis=1)
                vals = scores[np.arange(len(pos)),top]
                for dx in range(-4,5):
                    scores[np.arange(len(pos)),np.clip(top+dx,0,size-1)] = -2.
                other = scores.max(axis=1)
                take = vals>quality[rows]
                runner[rows] = np.maximum(runner[rows],np.maximum(other, np.minimum(vals,quality[rows])))
                quality[rows][take] = vals[take]
                peak[rows][take] = left + top[take]
                episode[rows][take] = ep
    for i,p in enumerate(positions):
        if quality[i] >= .80 and quality[i]-runner[i] >= .022:
            yield int(episode[i]),int(p),int(peak[i]-p),float(quality[i])


def groups(hits):
    block = []
    for hit in hits:
        if block:
            prev = block[-1]
            if hit[0]!=prev[0] or hit[1]-prev[1]>10 or abs(hit[2]-prev[2])>1:
                yield block
                block = []
        block.append(hit)
    if block:
        yield block


def coarse_sections(library, vectors, reliable, say):
    indexes = ((i, s.index[0]) for i,s in library.items())
    width_samples=4 if len(vectors)<=30*m.INDEX_FPS else 6
    spans = []
    for block in groups(seeds(indexes,vectors,reliable,say)):
        m.checkpoint()
        if len(block)<2 and block[0][3]<.91:
            continue
        ep, a, _, _ = block[0]
        b = min(len(vectors),block[-1][1]+width_samples)
        source = library[ep].index[0]
        # Fit the local speed drift, keeping the end points close to actual hits.
        width = max(1, min(len(block)//3, 4))
        head = float(np.median([x[2] for x in block[:width]]))
        tail = float(np.median([x[2] for x in block[-width:]]))
        rate = 1. + (tail-head)/max(1,b-a-width_samples) if b-a>30 else 1.
        if abs(1.-rate)>.07:
            rate = 1.
        shift = head - (rate-1.)*(a+3)
        def valid(k):
            j = round(k*rate+shift)
            return 0<=k<len(vectors) and 0<=j<len(source) and reliable[k] and vectors[k]@source[j]>=.80
        while a<b and not valid(a):
            a+=1
        while b>a and not valid(b-1):
            b-=1
        if b-a<4:
            continue
        # Extend at most one window. Never absorb long ambiguous repetitions.
        for _ in range(6):
            if not valid(a-1): break
            a-=1
        for _ in range(6):
            if not valid(b): break
            b+=1
        if spans and spans[-1][2]>a:
            middle = (spans[-1][2]+a)//2
            spans[-1][2] = middle
            a = middle
        spans.append([ep,a,b,shift,rate])
    return [s for s in spans if s[2]-s[1]>=4]


def native_window(path, start, length, area):
    """Decode a bounded region, keeping demuxed presentation times and original cadence."""
    result=m.run('-v','info','-ss',f'{start:.6f}','-t',f'{length:.6f}','-copyts',
                 '-start_at_zero','-i',path,'-map','0:V:0','-an','-sn','-dn','-vf',
                 f'scale={m.WIDTH}:{m.HEIGHT}:flags=area,format=gray,showinfo=checksum=0',
                 '-fps_mode:v','passthrough','-threads','1','-f','rawvideo','pipe:1')
    log=result.stderr.decode('utf-8','replace')
    tb=re.search(r'config in time_base:\s*(\d+)/(\d+)',log)
    pts=np.array([int(v) for v in re.findall(r'\bn:\s*\d+\s+pts:\s*(-?\d+)',log)],dtype=float)
    if result.returncode or tb is None or len(pts)<3 or len(result.stdout)!=m.FRAME_BYTES*len(pts):
        return None
    pts*=int(tb[1])/int(tb[2])
    if np.any(np.diff(pts)<=0):
        return None
    raw=np.frombuffer(result.stdout,dtype=np.uint8).reshape(-1,m.HEIGHT,m.WIDTH)
    vectors,usable=m.features(raw,area)
    return pts,vectors,usable


def native_section(search, ref, ref_area, duration, span):
    ep,a,b,shift,rate=span
    left,right=a/m.INDEX_FPS,min(duration,b/m.INDEX_FPS)
    # Correlate original frames around both edges. A reference re-encoded with a
    # different cadence may not have a stable frame offset; keep the time-based
    # matcher in that case.
    if abs(rate-1)>.04:
        return None
    def side(begin,end):
        pad=.85
        ref_begin=max(0,begin-pad)
        ref_end=min(duration,end+pad)
        offset=((begin+end)/2)*(rate-1)+shift/m.INDEX_FPS
        src_begin=max(0,ref_begin+offset-.9)
        src_end=min(search.info.duration,ref_end+offset+.9)
        if src_end-src_begin<.5:
            return None
        r=native_window(ref,ref_begin,ref_end-ref_begin,ref_area)
        s=native_window(search.path,src_begin,src_end-src_begin,search.index[1])
        if r is None or s is None:
            return None
        rt,rv,good=r
        st,sv,_=s
        lo,hi=np.searchsorted(rt,[begin-.001,end-.001])
        inside=np.flatnonzero((rt>=begin-.001)&(rt<end-.001)&good)
        if len(inside)<4:
            return None
        mid=inside[len(inside)//2]
        center=int(np.searchsorted(st,rt[mid]+offset))-int(mid)
        radius=min(100,max(5,round(search.info.fps*.65)))
        best=None
        for delta in range(center-radius,center+radius+1):
            source=inside+delta
            valid=(source>=0)&(source<len(st))
            if valid.sum()<.7*len(inside):
                continue
            score=float(np.einsum('ij,ij->',rv[inside[valid]],sv[source[valid]]))/len(inside)
            rank=score-.00003*abs(delta-center)
            if best is None or rank>best[0]:
                best=rank,delta
        if not best or best[0]<.82:
            return None
        delta=best[1]
        x=max(0,-delta)
        y=min(len(rt),len(st)-delta)
        scores=np.zeros(len(rt))
        scores[x:y]=np.einsum('ij,ij->i',rv[x:y],sv[x+delta:y+delta])
        runs=m.matching_run((scores>=.89)&good)
        if not runs:
            return None
        i,j=max(runs,key=lambda pair:min(hi,pair[1])-max(lo,pair[0]))
        if min(j,hi)-max(i,lo)<.72*(hi-lo) or j-i<4:
            return None
        first=float(st[i+delta])
        last=float(st[j+delta]) if j+delta<len(st) else search.info.duration
        first_ref=float(rt[i])
        last_ref=float(rt[j]) if j<len(rt) else duration
        if j==len(rt) and ref_end<duration-.002:
            last_ref=min(duration,float(rt[-1]+np.median(np.diff(rt))))
        if j+delta==len(st) and src_end<search.info.duration-.002:
            return None
        return first,last,first_ref,last_ref,float(scores[i:j].mean()),float(min(scores[i],scores[j-1]))
    if right-left<=45:
        head=tail=side(left,right)
    else:
        head=side(left,left+3.)
        tail=side(right-3.,right)
    if not head or not tail:
        return None
    first,last,first_ref,last_ref=head[0],tail[1],head[2],tail[3]
    if min(last-first,last_ref-first_ref)<.45 or first_ref<0:
        return None
    rate=(last-first)/(last_ref-first_ref)
    if not .93<=rate<=1.07:
        return None
    return m.Candidate(first,last,min(head[4],tail[4]),rate,1.,min(head[5],tail[5]),first_ref,last_ref,ep)


def combine(cuts):
    joined=[]
    for c in cuts:
        if joined:
            prev=joined[-1]
            dt=c.ref_start-prev.ref_end
            if (prev.episode==c.episode and -2.0<=dt<=.08
                    and abs((c.start-prev.end)-dt)<.075 and abs(c.speed-prev.speed)<.015):
                if c.ref_end>prev.ref_end:
                    joined[-1]=replace(prev,end=c.end,ref_end=c.ref_end,
                                       speed=(c.end-prev.start)/(c.ref_end-prev.ref_start),
                                       score=min(prev.score,c.score),coverage=min(prev.coverage,c.coverage),
                                       boundary_score=min(prev.boundary_score,c.boundary_score))
                continue
            if dt<-.001:
                if c.ref_end<=prev.ref_end+.05:
                    continue
                # Keep competing boundaries visible for manual checking.
                joined[-1]=replace(prev,boundary_score=0.)
                c=replace(c,boundary_score=0.)
        joined.append(c)
    return joined



def fine_section(search, ref, ref_area, ref_vectors, reliable, duration, span):
    ep,a,b,shift,rate = span
    fps=m.INDEX_FPS
    begin, end = a/fps, min(duration,b/fps)
    head = max(0., (a*rate+shift)/fps)
    tail = min(search.info.duration, (b*rate+shift)/fps)
    if tail-head<.6 or end-begin<.6:
        return None
    index,area = search.index
    precise = native_section(search,ref,ref_area,duration,span)
    if precise:
        if end-begin<=45:
            return precise
        offset=precise.start+(begin-precise.ref_start)*precise.speed
        score,coverage,continuous=m.alignment_quality(index,ref_vectors[a:b],reliable[a:b],offset,precise.speed)
        if coverage>=.75 and score>=.77:
            return replace(precise,score=min(precise.score,score),coverage=coverage,
                           boundary_score=precise.boundary_score if continuous else 0.)

    def probe(point, expected):
        length = min(2.5,end-begin)
        pixels=m.frames(ref,m.FINE_FPS,point,length)
        query, usable = m.features(pixels,ref_area)
        if usable.sum()<4:
            return expected,0.
        samples = m.anchors(query,usable,32)
        return m.boundary_probe(search.path, search.info,area,(query[samples],samples,length),expected,rate)

    start, qs = probe(begin,head)
    if end-begin<=2.5:
        stop,qe = start+(end-begin)*rate,qs
    else:
        near,qe = probe(end-2.5,tail-2.5*rate)
        stop=near+2.5*rate
    if qs<.72: start=head
    if qe<.72: stop=tail
    stop=min(search.info.duration,stop)
    fitted=(stop-start)/(end-begin)
    if not .91<=fitted<=1.09:
        start,stop,qs,qe=head,tail,0.,0.
        fitted=(stop-start)/(end-begin)
    if not reliable[a:b].any() or stop<=start:
        return None
    score, coverage, continuous = m.alignment_quality(index,ref_vectors[a:b],reliable[a:b],start,fitted)
    if score<.77 or coverage<.72:
        return None
    return m.Candidate(float(start),float(stop),score,float(fitted),coverage,
                       min(qs,qe) if continuous else 0.,float(begin),float(end),ep)


class Library:
    def __init__(self,paths,cache=m.DEFAULT_CACHE):
        self.paths = tuple(map(Path,paths))
        self.stamps = {}
        self.items = {}
        self.cache = cache
        self.unreadable = []

    def prepare(self,say):
        if self.items:
            for i in self.items:
                if m.fingerprint(self.paths[i]) != self.stamps[i]:
                    raise ValueError('正片库已变化，请重新匹配。')
            return
        for i,path in enumerate(self.paths):
            m.checkpoint()
            prefix=f'正片 {i+1}/{len(self.paths)} · {path.name[:32]} · '
            try:
                say(prefix+'读取视频')
                self.stamps[i]=m.fingerprint(path)
                search=m.SourceSearch(path,self.cache)
                search.index=m.source_index(search.path,search.info,search.cache,lambda msg:say(prefix+msg))
                self.items[i]=search
            except (ValueError,OSError) as exc:
                self.unreadable.append(f'{path.name} · {exc}')
        if not self.items:
            raise ValueError('没有可读取的正片。请重新选择视频文件。')

    def locate(self,ref,clip,say,split=False):
        if not .45<=clip.duration<=m.REFERENCE_MAX_SECONDS:
            raise ValueError('参考时长需在 0.45 秒与 90 分钟之间。')
        self.prepare(say)
        long=clip.duration>m.SHORT_REFERENCE_SECONDS
        if long:
            vectors, ref_area=m.source_index(ref,clip,self.cache,say,'长参考')
            reliable=np.einsum('ij,ij->i',vectors,vectors)>=.99
            low=None
        else:
            low=m.frames(ref,m.INDEX_FPS)
            ref_area=m.picture_area(low)
            vectors,reliable=m.features(low,ref_area)
        m.anchors(vectors,reliable,2)
        full=[]
        if not split:
            rankings=[]
            for ep,search in self.items.items():
                if clip.duration>search.info.duration*2.001:
                    continue
                say(f'筛选整段候选 · {ep+1}/{len(self.paths)} · {search.path.name[:42]}')
                points=m.indexed_candidates(search.index[0],vectors,reliable,clip.duration,
                    72 if long else 28,m.LONG_RATES if long else m.COARSE_RATES,ratings=True)
                if points:
                    rankings.append((points[0][2],ep,[(t,r) for t,r,_ in points]))
            rankings.sort(key=lambda x:-x[0])
            for score,ep,points in rankings[:4]:
                m.checkpoint()
                if score<rankings[0][0]-.18 and full and full[0].score>.83:
                    break
                search=self.items[ep]
                refined=search.locate(ref,lambda msg:say(f'{ep+1:02d} · {msg}'),allow_split=False,
                                      low=low,points=points,clip=clip)
                full.extend(replace(c,episode=ep) for c in refined)
            full.sort(key=lambda c:-c.score)
            if (full and full[0].score>=.78 and full[0].coverage>=.86
                                     and full[0].boundary_score>=.78):
                return full
            if not long:
                extra=adaptive.fallback(self.items,ref,clip,vectors,reliable,ref_area,say)
                if extra and (not full or extra[0].score>full[0].score+.015):
                    for c in extra:
                        full=[x for x in full if x.episode!=c.episode or abs(x.start-c.start)>.2]
                    full=sorted(extra+full,key=lambda c:-c.score)
                    if m.confidence(full)=='相似度高': return full
            if clip.duration<2.5: return full
        say('整段未确认，正在查找跨集或拼接镜头…' if not split else '正在按参考顺序拆分镜头…')
        spans=coarse_sections(self.items,vectors,reliable,say)
        cuts=[]
        for k,span in enumerate(spans,1):
            m.checkpoint()
            say(f'校准分段 {k}/{len(spans)} · {self.paths[span[0]].name[:40]}')
            c=fine_section(self.items[span[0]],ref,ref_area,vectors,reliable,clip.duration,span)
            if c: cuts.append(c)
        cuts=combine(cuts)
        if cuts and (split or len(cuts)>1 or not full or full[0].score<.72):
            return cuts
        # Retain the fine-frame detector for very short edits within one episode.
        if not long and len(self.items)==1 and clip.duration>=2.5:
            ep,search=next(iter(self.items.items()))
            high=m.frames(ref,m.FINE_FPS)
            fine,usable=m.features(high,m.picture_area(high))
            tiny=m.segment_matches(search.path,search.info,*search.index,low,fine,usable,clip.duration)
            if tiny:
                return [replace(c,episode=ep) for c in tiny]
        return full
