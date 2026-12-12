"""Extra matching pass for centered crops, overlays and uniform retiming."""
from dataclasses import replace
import numpy as np
from . import match as m


def center(vectors, scale=1.):
    # Resample only the inner region of the original 10 by 16 feature grid.
    y=(np.arange(1,8)-5.7)*scale+5.7
    x=(np.arange(1,15)-7.6)*scale+7.6
    x0,y0=x.astype(int),y.astype(int)
    dx=(x-x0).astype('f')
    dy=(y-y0).astype('f')[:,None]
    grid=vectors.reshape(-1,10,16)
    p=grid[:,y0,:]*(1-dy)+grid[:,y0+1,:]*dy
    v=(p[:,:,x0]*(1-dx)+p[:,:,x0+1]*dx).reshape(len(grid),-1)
    v-=v.mean(axis=1,keepdims=True)
    v/=np.maximum(np.linalg.norm(v,axis=1,keepdims=True),1e-6)
    return v


def learned_order(query, reliable, items, top):
    """Fit ridge regression on local frame pairs; only prioritize refinement, never approve a cut."""
    rows=np.flatnonzero(reliable)
    if len(rows)<12 or len(top)<2:
        return sorted(top, reverse=True)
    rows=rows[np.linspace(0,len(rows)-1,min(180,len(rows))).astype(int)]
    x=query[rows]
    def describe(a,b):
        diff=np.abs(a-b).reshape(-1,7,14)
        return np.column_stack([diff.mean(axis=1),diff.mean(axis=2),np.ones(len(a))])
    rng=np.random.default_rng(120)
    positive=describe(x,x+rng.normal(0,.024,x.shape))
    negative=describe(x,np.roll(x,len(x)//2,axis=0))
    train=np.vstack([positive,negative])
    y=np.repeat([1.,0.],len(x))
    weights=np.linalg.solve(train.T@train+.025*np.eye(train.shape[1]),train.T@y)
    def rank(hit):
        score,ep,t,rate,scale=hit
        source=items[ep].index[0]
        ids=np.clip(np.rint(t*m.INDEX_FPS+rows*rate).astype(int),0,len(source)-1)
        evidence=describe(x,center(source[ids],scale))@weights
        return score+.10*float(np.clip(evidence,0,1).mean())
    return sorted(top,key=rank,reverse=True)


def fallback(items, ref, clip, vectors, reliable, area, say):
    say('复核遮挡与居中裁切 · 对比画面中部')
    query=center(vectors)
    top=[]
    for ep,search in items.items():
        if clip.duration>search.info.duration*2.001: continue
        for ratio in (1.,.9,.8,.7):
            m.checkpoint()
            index=center(search.index[0],ratio)
            pts=m.indexed_candidates(index,query,reliable,clip.duration,24,
                (1.,.96,1.042,.5,.75,.8,.9,1.1,1.2,1.25,1.5,2.),ratings=True)
            for t,r,q in pts[:2]:
                if q>=.54: top.append((q,ep,t,r,ratio))
    if not top: return []
    h,ok=m.features(m.frames(ref,m.FINE_FPS),area)
    hv=center(h)
    samples=m.anchors(hv,ok,70)
    hits=[]
    tried=[]
    for quality,ep,t,rate,ratio in learned_order(query,reliable,items,top):
        if len(tried)>=6: break
        if any(e==ep and abs(p-t)<.35 and abs(z-ratio)<.09 for e,p,z in tried): continue
        tried.append((ep,t,ratio))
        search=items[ep]
        idx,box=search.index
        y,b,x,r=box
        dy=round((b-y)*(1-ratio)/2)
        dx=round((r-x)*(1-ratio)/2)
        frame=(y+dy,b-dy,x+dx,r-dx)
        c=m.refine(search.path,search.info,frame,(max(0,t-.9),t+.9),rate,clip.duration,hv,samples,transform=center)
        if c is None or c.score<.72: continue
        q,coverage,continuous=m.alignment_quality(center(idx,ratio),query,reliable,c.start,c.speed)
        if coverage<.72 or q<.70: continue
        if any(o.episode==ep and abs(c.start-o.start)<.2 for o in hits): continue
        hits.append(replace(c,episode=ep,coverage=min(c.coverage,coverage),
            boundary_score=c.boundary_score if continuous else 0.))
    return sorted(hits,key=lambda c:-c.score)
