"""Local synchronized preview. Only Tk's main thread touches the widgets."""
import math
import tkinter as tk
from tkinter import ttk
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from queue import Queue, Empty, Full
from time import monotonic

from . import match as m, season
import numpy as np

W,H=m.PREVIEW_WIDTH,m.PREVIEW_HEIGHT
SIZE=W*H*3
HEADER=f'P6\n{W} {H}\n255\n'.encode()


def chart(pair):
    left,right=[np.frombuffer(p,np.uint8).reshape(-1,H,W,3)[:,H//10:H*3//4:5,W//18:-W//18:5].mean(axis=3) for p in pair]
    distance=np.abs(left-right).mean(axis=(1,2))
    changes=np.abs(np.diff(right,axis=0)).mean(axis=(1,2))
    return np.clip(1-distance/115,0,1), np.flatnonzero(changes>=42)+1


def boundary(path,position):
    start=max(0.,position-1.3)
    data=season.native_window(path,start,2.65,(0,m.HEIGHT,0,m.WIDTH))
    if data is None:
        return None
    times,vectors,usable=data
    change=1-np.einsum('ij,ij->i',vectors[1:],vectors[:-1])
    valid=(change>.50)&(usable[1:]|usable[:-1])&(np.abs(times[1:]-position)<=1.)
    options=times[1:][valid]
    return float(min(options,key=lambda t:abs(t-position))) if len(options) else None


def stream(section,begin,q,tasks):
    def put(packet):
        while not tasks[0].stop.is_set():
            try:
                q.put(packet,timeout=.1)
                return True
            except Full:
                pass
        return False
    def decode(i,path,start,end,n):
        with m.running(tasks[i]):
            return m.preview_strip(path,start,end,n)
    try:
        length=section.end-section.start
        with ThreadPoolExecutor(max_workers=2) as pool:
            while begin<1-1e-7 and not tasks[0].stop.is_set():
                end=min(1.,begin+3/length)
                count=max(1,round((end-begin)*length*24))
                pair=[pool.submit(decode,i,p,a,b,count) for i,(p,a,b) in enumerate(zip(
                    (section.reference,section.source),section.positions(begin),section.positions(end)))]
                pixels=[f.result() for f in pair]
                for i in range(count):
                    if not put((begin+(end-begin)*i/count,tuple(HEADER+p[i*SIZE:(i+1)*SIZE] for p in pixels))):
                        return
                begin=end
        put(None)
    except m.Cancelled:
        pass
    except Exception as exc:
        put(exc)


class Player:
    def setup_player(self):
        self.playing=None
        self.in_tick=False
        self.seeking=False
        self.window=(0.,1.)
        self.cuts=[]
        self.actual=None
        self.thumbs=[]
        bar=ttk.Frame(self.parent,style='Panel.TFrame')
        bar.grid(row=0,column=0,columnspan=2,sticky='e')
        self.play_button=ttk.Button(bar,text='▶ 播放',command=self.toggle,style='Play.TButton')
        self.play_button.pack(side='left')
        self.speed=tk.StringVar(value='1×')
        ttk.Combobox(bar,width=5,state='readonly',values=('0.25×','0.5×','1×','2×'),
                     textvariable=self.speed).pack(side='left',padx=5)
        self.loop=tk.BooleanVar()
        ttk.Checkbutton(bar,text='循环',variable=self.loop).pack(side='left')
        self.graph=tk.Canvas(self.parent,height=62,width=436,bg='#0c0d0f',highlightthickness=0)
        self.graph.grid(row=5,column=0,columnspan=2,sticky='ew',padx=3,pady=3)
        self.graph.bind('<Button-1>',self.seek_graph)
        self.graph.bind('<Configure>',lambda _:self.draw())
        for canvas in self.canvases:
            canvas.bind('<MouseWheel>',lambda e:self.advance(-1 if e.delta>0 else 1))
            canvas.bind('<Double-Button-1>',lambda _:self.enlarge())
        self.zoom=None

    def enlarge(self):
        if not self.images: return
        if not self.zoom or not self.zoom.winfo_exists():
            self.zoom=tk.Toplevel(self.parent)
            self.zoom.title('参考  /  高清正片 · 双倍预览')
            self.labels=[ttk.Label(self.zoom) for _ in range(2)]
            for label in self.labels: label.pack(side='left')
            self.zoom.bind('<space>',lambda _: self.toggle())
        self.zoom_update()

    def zoom_update(self):
        if self.zoom and self.zoom.winfo_exists():
            for label,pic in zip(self.labels,self.images):
                label.pic=pic.zoom(2)
                label.configure(image=label.pic)

    def pause(self,exact=False):
        if self.playing:
            for task in self.tasks: task.cancel()
            self.playing=None
            self.play_button.configure(text='▶ 播放')
            if exact: self.move()

    def toggle(self):
        if self.playing:
            self.pause(True)
            return
        if not self.section or self.closed: return
        self.canvases[0].focus_set()
        f=self.scrub.get()/100
        if (1-f)*(self.section.end-self.section.start)<.05: f=0
        self.wanted=None
        self.play_button.configure(text='Ⅱ 暂停')
        self.note.set('正在缓冲双画面…')
        self.playing=q=Queue(maxsize=12)
        self.tasks=[m.Task(),m.Task()]
        Thread(target=stream,args=(self.section,f,q,self.tasks),daemon=True).start()
        self.tick(q,monotonic())

    def tick(self,q,due):
        if self.playing is not q or self.closed: return
        try: packet=q.get_nowait()
        except Empty:
            self.parent.after(10,self.tick,q,monotonic())
            return
        if packet is None or isinstance(packet,Exception):
            self.pause()
            if packet is not None:
                self.note.set('播放解码失败，请调整范围后重试。')
            elif self.loop.get():
                self.scrub.set(0)
                self.toggle()
            else: self.scrub.set(100)
            return
        f,pair=packet
        self.in_tick=True
        self.scrub.set(100*f)
        self.in_tick=False
        self.show(pair,self.section.positions(f),'PPM')
        self.note.set('同步预览 · 静音   |   空格暂停   |   双击放大')
        due=max(due+1/(24*float(self.speed.get()[:-1])),monotonic())
        self.parent.after(max(1,round((due-monotonic())*1000)),self.tick,q,due)

    def pointer(self):
        if not self.section: return
        a,b=self.window
        x=(self.scrub.get()/100-a)/(b-a)*self.graph.winfo_width()
        self.graph.delete('cursor')
        self.graph.create_line(x,0,x,62,width=2,fill='#bafa65',tags='cursor')

    def draw(self):
        self.graph.delete('all')
        self.thumbs=[]
        self.cuts=[]
        if not self.strip:
            width=self.graph.winfo_width()
            for x in range(0,width,10):
                self.graph.create_line(x,0,x,10 if x%50==0 else 5,fill='#444951')
            self.graph.create_line(0,49,width,49,fill='#30343a')
            self.graph.create_text(width//2,29,fill='#939aa5',text='选中候选后，在这里查看缩略图与相似度')
            return
        n,pair=self.strip
        width=max(1,self.graph.winfo_width())
        a,b=self.window
        scores,changes=chart(pair)
        factor=round(H/32)
        step=max(1,math.ceil(width/(W/factor)))
        for j in range(step):
            i=min(n-1,int((j+.5)*n/step))
            pic=tk.PhotoImage(master=self.parent,data=HEADER+pair[1][i*SIZE:(i+1)*SIZE],format='PPM').subsample(factor)
            self.thumbs.append(pic)
            self.graph.create_image((j+.5)*width/step,16,image=pic)
        points=[(i*width/(n-1),59-24*s) for i,s in enumerate(scores)]
        self.graph.create_line(*points,fill='#60d9cb',width=2)
        for i in changes:
            self.cuts.append(a+(b-a)*i/n)
            self.graph.create_line(i*width/n,0,i*width/n,62,fill='#ffab47',width=2)
        self.pointer()

    def seek_graph(self,event):
        a,b=self.window
        self.scrub.set(100*(a+(b-a)*min(1,max(0,event.x/self.graph.winfo_width()))))

    def jump(self,d):
        if not self.section: return
        f=self.scrub.get()/100
        choices=[t for t in self.cuts if (t-f)*d>.0001]
        self.scrub.set(100*(min(choices,key=lambda t:abs(t-f)) if choices else self.window[int(d>0)]))

    def advance(self,d):
        if not self.section or self.seeking: return
        self.pause()
        s=self.section
        pos=self.actual if self.actual is not None else s.positions(self.scrub.get()/100)[1]
        self.seeking=True
        def run():
            try: t=m.step_boundary(s.source,pos,d,False)
            except (ValueError,OSError): t=pos
            self.events.put(('seek',(s,t)))
        Thread(target=run,daemon=True).start()

    def seek_result(self,s,t):
        self.seeking=False
        if s is self.section and not self.closed:
            self.scrub.set(max(0,min(100,100*(t-s.start)/(s.end-s.start))))
