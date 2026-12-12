"""Local catalogue, recovery and portable edit bundles."""
from pathlib import Path
import csv
import sqlite3
import os
import uuid
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict
import json
from contextlib import closing
from . import match as m, project as pr

HOME=m.DEFAULT_CACHE.parent/'Studio12'
MODES={'标准 H.264':'cpu','NVIDIA 快速':'nvenc','无损 FFV1':'ffv1'}


def catalog():
    HOME.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(HOME/'library.sqlite')
    db.execute('CREATE TABLE IF NOT EXISTS cards(path TEXT PRIMARY KEY, data TEXT, note TEXT DEFAULT "")')
    return db


def remember(cut,path):
    with closing(catalog()) as db:
        db.execute('INSERT INTO cards(path,data) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET data=excluded.data',
                   (str(path),json.dumps(asdict(cut),default=str,ensure_ascii=False)))
        db.commit()


def annotate(path,note):
    with closing(catalog()) as db:
        db.execute('UPDATE cards SET note=? WHERE path=?',(note,str(path)))
        db.commit()


def records(query=''):
    with closing(catalog()) as db:
        for path,data,note in db.execute('SELECT path,data,note FROM cards ORDER BY rowid DESC'):
            if all(k in (path+' '+data+' '+note).casefold() for k in query.casefold().split()):
                yield pr.read_cut(json.loads(data)),Path(path),note


def repeated(cut):
    return next((p for c,p,_ in records() if pr.same_video(c,cut) and p.is_file()),None)


def timecode(n):
    return f'{n//86400:02d}:{n//1440%60:02d}:{n//24%60:02d}:{n%24:02d}'


def node(parent,key,value=None,**attrs):
    item=ET.SubElement(parent,key,attrs)
    if value is not None: item.text=str(value)
    return item


def rate(parent):
    r=node(parent,'rate')
    node(r,'timebase',24)
    node(r,'ntsc','FALSE')


def bundle(cuts,folder,say):
    if not cuts: raise ValueError('请先确认要按顺序组接的片段。')
    dest=folder/('MAD_'+time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:5])
    dest.mkdir(parents=True)
    xml=ET.Element('xmeml',version='5')
    seq=node(xml,'sequence',id='sequence-1')
    node(seq,'name','AnimeCardFinder MAD')
    rate(seq)
    total=node(seq,'duration')
    video=node(node(seq,'media'),'video')
    fmt=node(node(video,'format'),'samplecharacteristics')
    rate(fmt)
    node(fmt,'width',1920)
    node(fmt,'height',1080)
    node(fmt,'pixelaspectratio','square')
    track=node(video,'track')
    offset=0
    edl=['TITLE: AnimeCardFinder','FCM: NON-DROP FRAME','']
    lines=[]
    rows=[['序号','作品','原画师','正片','起点秒','终点秒','时间线入点','时间线出点','参考','文件']]
    for i,c in enumerate(cuts,1):
        m.checkpoint()
        say(f'生成高清剪辑素材 {i}/{len(cuts)} · {c.work}')
        if m.fingerprint(c.source)!=c.stamp: raise ValueError('正片已更换，请核对队列。')
        info=m.media_info(c.source)
        if info.hdr: raise ValueError('此组接配置只支持 SDR，请单独导出 HDR 素材。')
        if c.end>info.duration+.005: raise ValueError('范围超过正片时长。')
        start,end=m.cut_bounds(c.source,c.start,c.end,info.duration)
        n=max(1,round((end-start)*24))
        name=f'AC{i:06d}'
        clip=dest/(name+'.mp4')
        result=m.run('-v','error','-n','-ss',str(max(0,start-.000005)),'-t',str(end-start),
            '-i',c.source,'-map','0:V:0','-an','-sn','-vf',
            'fps=24:start_time=0:round=up,scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,tpad=stop_mode=clone:stop=3',
            '-frames:v',n,'-c:v','libx264','-crf',15,'-preset','veryfast','-bf',0,'-pix_fmt','yuv420p','-video_track_timescale',24000,clip)
        if result.returncode: m.fail(result,'生成组接素材失败。')
        if round(m.media_info(clip).duration*24)!=n: raise ValueError('片段帧数异常，请检查范围。')
        lines.append(f"file '{clip.name}'")
        item=node(track,'clipitem',id='clip-'+str(i))
        node(item,'name',clip.name)
        rate(item)
        for k,v in [('duration',n),('start',offset),('end',offset+n),('in',0),('out',n)]:
            node(item,k,v)
        asset=node(item,'file',id='file-'+str(i))
        node(asset,'name',clip.name)
        node(asset,'pathurl',clip.resolve().as_uri())
        rate(asset)
        node(asset,'duration',n)
        tc=node(asset,'timecode')
        rate(tc)
        node(tc,'frame',0)
        node(tc,'string',timecode(0))
        node(tc,'displayformat','NDF')
        node(node(asset,'media'),'video')
        edl.extend([f'{i:03d}  {name} V     C        {timecode(0)} {timecode(n)} {timecode(offset)} {timecode(offset+n)}',
                    f'* FROM CLIP NAME: {clip.name}',''])
        rows.append([i,c.work,c.artist,str(c.source),round(start,6),round(end,6),timecode(offset),timecode(offset+n),c.ref,clip.name])
        offset+=n
    total.text=str(offset)
    ET.indent(xml)
    ET.ElementTree(xml).write(dest/'MAD.xml',encoding='utf-8',xml_declaration=True)
    (dest/'MAD.edl').write_text('\n'.join(edl),encoding='ascii')
    with (dest/'MAD.csv').open('w',encoding='utf-8-sig',newline='') as f:
        csv.writer(f).writerows([["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in row] for row in rows])
    (dest/'clips.txt').write_text('\n'.join(lines),encoding='ascii')
    result=m.run('-v','error','-n','-f','concat','-safe','1','-i',dest/'clips.txt','-c','copy',dest/'MAD.mp4')
    if result.returncode: m.fail(result,'组接失败。')
    if round(m.media_info(dest/'MAD.mp4').duration*24)!=offset: raise ValueError('合并时长与时间线不一致。')
    return dest
