"""One sequential reader per batch. Matching and exporting use only local media."""
from __future__ import annotations
from copy import deepcopy
from pathlib import Path

from . import match as m, project as pr, season


def run(paths, jobs, temporary, online, split, emit, cache=m.DEFAULT_CACHE):
    def say(message):
        emit('status', message)
    library=season.Library(paths,cache)
    stamps=tuple(m.fingerprint(p) if p.is_file() else None for p in paths)
    if not any(stamps):
        raise ValueError('正片库中的文件均不可用，请重新选择。')
    failures=[]
    paused=False
    seen={}
    for number,(key,job) in enumerate(jobs,1):
        m.checkpoint()
        say(f'参考 {number}/{len(jobs)} · {job.name[:56]}')
        try:
            if not split and job.reusable(stamps):
                if job.digest:
                    seen[job.digest]=job
                emit('skipped',(key,job.state))
                continue
            remote=pr.remote(job.value)
            local=job.local
            if remote:
                if local and (not local.is_file() or m.fingerprint(local)!=job.local_stamp):
                    local=None
                if not local and (paused or not online):
                    emit('skipped',(key,'联网已暂停' if paused else '未开启联网'))
                    continue
            metadata={}
            if not remote or not local:
                local=m.reference_file(job.value,temporary,metadata)
            identity=m.fingerprint(local)
            digest=pr.digest(local,identity)
            active=deepcopy(job)
            active.local,active.local_stamp,active.digest=local,identity,digest
            if metadata:
                active.tags,active.artists=metadata['tags'],metadata['artists']
                active.presumed=metadata['presumed']
            # Cache the download even if the following index build is cancelled.
            emit('media',(key,local,identity,digest,metadata))
            if digest in seen:
                twin=seen[digest]
                active.duration=twin.duration
                results=list(twin.candidates)
                state=twin.state
            else:
                clip=m.media_info(local)
                active.duration=clip.duration
                results=library.locate(local,clip,say,split)
                state=m.confidence(results) if results else ('未找到分段' if split else '未找到')
            if m.fingerprint(local)!=identity:
                raise ValueError('参考文件已变化，请重新匹配。')
            if split and not results and job.candidates and job.stamps==stamps and job.digest==digest:
                emit('skipped',(key,'未拆出 · 保留原结果'))
                continue
            if job.candidates!=results or job.stamps!=stamps or job.digest!=digest:
                active.chosen=None
                active.edits.clear()
                active.manual=0
            active.stamps=stamps
            active.candidates=results
            active.state=state
            if digest in seen:
                emit('match',(key,active,'重复 · '+state))
            else:
                seen[digest]=active
                emit('match',(key,active,state))
        except (OSError,ValueError) as exc:
            m.checkpoint()
            if isinstance(exc,m.SitePaused):
                paused=True
            failures.append(f'{job.name}\n{exc}')
            emit('skipped',(key,'读取失败'))
    return failures+library.unreadable
