"""Versioned JSON manifests with local media paths and optional reference sidecars."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import hashlib
import json
import math
import os
import re
import tempfile

from . import match as m

FORMAT = 'AnimeCardFinder/8'
MAX_JSON = 32*1024*1024


def remote(value):
    return str(value).lower().startswith(('http://','https://'))


def reference_key(value):
    if not remote(value):
        return str(Path(value).resolve()).casefold()
    parts=m.check_url(value)
    found=re.fullmatch(r'/post/show/(\d{1,12})(?:/[^/]+)?/?',parts.path)
    if found:
        return 'post:'+str(int(found[1]))
    if Path(parts.path).suffix.lower() not in m.VIDEO_EXTENSIONS:
        raise ValueError('请使用单个帖子的 HTTPS 链接或直接视频地址。')
    return urlunsplit((parts.scheme,parts.netloc.lower(),parts.path,parts.query,''))


@lru_cache(maxsize=1024)
def digest(path,stamp):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while chunk:=f.read(1024*1024):
            m.checkpoint()
            h.update(chunk)
    if m.fingerprint(path)!=stamp:
        raise ValueError('参考文件在读取时发生变化。')
    return h.hexdigest()


def same_video(a,b):
    return (a.source==b.source and a.stamp==b.stamp and abs(a.start-b.start)<.002
            and abs(a.end-b.end)<.002)


def previous(cut,history):
    for old,path in reversed(history):
        if same_video(cut,old) and path.is_file():
            return path
    return None


@dataclass
class Reference:
    value: str
    local: Path | None = None
    duration: float = 0
    candidates: list = field(default_factory=list)
    state: str = '等待匹配'
    chosen: int | None = None
    manual: int = 0
    edits: dict = field(default_factory=dict)
    stamps: tuple = ()
    local_stamp: tuple | None = None
    artist: str = ''
    tags: list = field(default_factory=list)
    artists: list = field(default_factory=list)
    presumed: bool = False
    digest: str = ''

    @property
    def name(self):
        if remote(self.value):
            return reference_key(self.value).replace('post:', '帖子 #')
        return Path(self.value).name

    def reset(self):
        self.chosen=None
        self.manual=0
        self.edits.clear()
        self.state='等待匹配'
        self.candidates=[]
        self.stamps=()

    def reusable(self, stamps):
        return (bool(self.candidates) and self.stamps==stamps and None not in stamps and
                self.local and self.local.is_file() and self.local_stamp==m.fingerprint(self.local))

    def record(self):
        data=asdict(self)
        data.pop('local')
        data['edits']=[[k,*v] for k,v in self.edits.items()]
        return data


def localpath(text):
    if not isinstance(text,str) or '\x00' in text or not Path(text).is_absolute() or text.startswith(('\\\\','//')):
        raise ValueError('项目需要本机绝对路径，请检查文件。')
    return Path(text)


def string(value):
    if not isinstance(value,str) or len(value)>32768 or '\x00' in value:
        raise ValueError('项目文本无效。')
    return value


def valid_index(value,count):
    if type(value) is not int or not 0<=value<count:
        raise ValueError('项目中的选中项超出范围。')
    return value


def flag(value):
    if type(value) is not bool:
        raise ValueError('项目选项无效。')
    return value


def number(value):
    if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<1e9:
        raise ValueError('项目时间无效。')
    return value


def stamp(value):
    if len(value)!=2 or not all(type(x) is int and x>=0 for x in value):
        raise ValueError('项目文件标记无效。')
    return tuple(value)


def read_cut(data):
    start,end=number(data['start']),number(data['end'])
    if start>=end:
        raise ValueError('队列中的导出范围无效。')
    return m.Cut(localpath(data['source']),stamp(data['stamp']),start,end,
                 m.file_part(string(data['work'])),m.file_part(string(data['artist'])),
                 localpath(data['output']),flag(data['audio']),string(data.get('episode','')),string(data.get('mode','cpu')),
                 string(data.get('ref','')),string(data.get('tags','')))


def read_candidate(data,count,duration):
    c=m.Candidate(**data)
    valid_index(c.episode,count)
    if number(c.start)>=number(c.end) or not 0<number(c.speed)<10:
        raise ValueError('候选时间范围无效。')
    for score in (c.score,c.coverage,c.boundary_score):
        if type(score) not in (int,float) or not -2<=score<=2:
            raise ValueError('候选得分无效。')
    if c.ref_start is not None or c.ref_end is not None:
        if not number(c.ref_start)<number(c.ref_end)<=duration+.1:
            raise ValueError('参考分段无效。')
    return c


def read_reference(item,library,folder):
    value=string(item['value'])
    if remote(value):
        reference_key(value)
    else:
        localpath(value)
    job=Reference(value)
    job.manual=valid_index(item.get('manual',0),max(1,len(library)))
    job.artist=string(item['artist'])
    job.duration=number(item['duration'])
    job.stamps=tuple(stamp(s) if s is not None else None for s in item['stamps'])
    job.candidates=[read_candidate(c,len(library),job.duration) for c in item['candidates']]
    if job.candidates and len(job.stamps)!=len(library):
        raise ValueError('候选与正片库不对应。')
    if item['chosen'] is not None:
        job.chosen=valid_index(item['chosen'],len(job.candidates))
    for idx,start,end in item['edits']:
        if idx is not None: valid_index(idx,len(job.candidates))
        job.edits[idx]=string(start),string(end)
    job.tags=[string(t) for t in item['tags']]
    job.artists=[string(t) for t in item['artists']]
    job.presumed=flag(item['presumed'])
    job.digest=string(item['digest'])
    if job.digest and not re.fullmatch('[a-f0-9]{64}',job.digest):
        raise ValueError('参考摘要无效。')
    job.local_stamp=stamp(item['local_stamp']) if item['local_stamp'] else None
    job.state=string(item['state'])
    if remote(value):
        suffix=item.get('asset')
        if suffix:
            if suffix not in m.VIDEO_EXTENSIONS or not job.digest:
                raise ValueError('项目媒体索引无效。')
            asset=folder/(job.digest+suffix)
            if asset.is_file() and asset.resolve().parent==folder.resolve() and digest(asset,m.fingerprint(asset))==job.digest:
                job.local=asset
                job.local_stamp=m.fingerprint(asset)
    else:
        job.local=Path(value) if job.local_stamp else None
    if job.local_stamp and not (job.local and job.local.is_file() and job.local_stamp==m.fingerprint(job.local)):
        job.local=None
        job.state='参考缺失或已变更'
    if any(not p.is_file() or m.fingerprint(p)!=s for p,s in zip(library,job.stamps)):
        job.state='正片需复核'
    return job


def copy_asset(job,folder):
    if not job.local or not job.digest or not job.local.is_file():
        return None
    suffix=job.local.suffix.lower()
    if suffix not in m.VIDEO_EXTENSIONS:
        raise ValueError('在线参考类型不支持保存。')
    folder.mkdir(exist_ok=True)
    if folder.resolve().parent!=folder.parent.resolve():
        raise ValueError('项目媒体目录异常。')
    target=folder/(job.digest+suffix)
    if target.is_file() and digest(target,m.fingerprint(target))==job.digest:
        return suffix
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as fp:
        tmp=Path(fp.name)
    try:
        with job.local.open('rb') as inp, tmp.open('wb') as out:
            while chunk:=inp.read(1024*1024):
                m.checkpoint()
                out.write(chunk)
        if digest(tmp,m.fingerprint(tmp))!=job.digest:
            raise ValueError('在线参考已变更，无法写入项目。')
        os.replace(tmp,target)
        return suffix
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class Archive:
    sources: list[Path]
    current: str
    work: str
    artist: str
    output: str
    audio: bool
    jobs: list[Reference]
    selected: int | None
    queue: list
    history: list

    def save(self,path,media=True):
        path=Path(path)
        if path.suffix.lower()!='.json':
            raise ValueError('项目文件应以 .json 结尾。')
        data=dict(format=FORMAT,sources=self.sources,current=self.current,work=self.work,
                  artist=self.artist,output=self.output,audio=self.audio,selected=self.selected,
                  queue=[asdict(c) for c in self.queue],history=[(asdict(c),p) for c,p in self.history],jobs=[])
        for job in self.jobs:
            m.checkpoint()
            record=job.record()
            if media and remote(job.value):
                record['asset']=copy_asset(job,path.with_name(path.name+'.media'))
            data['jobs'].append(record)
        raw=json.dumps(data,default=str,ensure_ascii=False,allow_nan=False,indent=2).encode('utf8')
        if len(raw)>MAX_JSON:
            raise ValueError('项目超过 32 MB，请拆分项目。')
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as fp:
            tmp=Path(fp.name)
        try:
            tmp.write_bytes(raw)
            m.checkpoint()
            os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)

    @classmethod
    def load(cls,path):
        path=Path(path)
        if path.stat().st_size>MAX_JSON:
            raise ValueError('项目文件超过 32 MB。')
        try:
            data=json.loads(path.read_text(encoding='utf-8-sig'))
            if data['format']!=FORMAT:
                raise ValueError('需要 v8 的项目文件。')
            sources=[localpath(t) for t in data['sources']]
            current=string(data['current'])
            if current and localpath(current) not in sources:
                raise ValueError('当前正片不在项目中。')
            output=string(data['output'])
            if output:
                localpath(output)
            jobs=[]
            for item in data['jobs']:
                m.checkpoint()
                jobs.append(read_reference(item,sources,path.with_name(path.name+'.media')))
            selected=data['selected']
            if selected is not None: valid_index(selected,len(jobs))
            queue=list(dict.fromkeys(read_cut(c) for c in data['queue']))
            history=[(read_cut(c),localpath(p)) for c,p in data['history']]
            return cls(sources,current,string(data['work']),string(data['artist']),output,
                       flag(data['audio']),jobs,selected,queue,history)
        except (TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError, json.JSONDecodeError) as exc:
            raise ValueError('项目格式错误或内容不完整。') from exc
