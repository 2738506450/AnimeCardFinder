"""Desktop actions for the catalogue, edit bundles and recovery."""
from pathlib import Path
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from threading import Thread
import sqlite3
import time
import uuid
import base64
from . import studio, match, project as pr


class Workspace:
    def setup_studio(self):
        self.backup=studio.HOME/'recovery'/(time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]+'.json')
        self.last_snapshot=None
        self.profile=tk.StringVar(value='标准 H.264')
        self.cuda=tk.BooleanVar(value=False)
        self.autosave=tk.BooleanVar(value=True)
        self.root.after(30000,self.backup_project)
        self.bind_studio_shortcuts()

    def bind_studio_shortcuts(self):
        self.root.bind('<Control-l>',lambda _:self.browse() if not self.busy else None)

    def backup_project(self):
        if self.destroyed: return
        self.root.after(30000,self.backup_project)
        if not self.autosave.get() or not (self.jobs or self.queue or self.history): return
        snap=self.snapshot()
        if snap==self.last_snapshot: return
        try:
            self.backup.parent.mkdir(exist_ok=True,parents=True)
            snap.save(self.backup,media=False)
            self.last_snapshot=snap
        except (OSError,ValueError) as exc:
            self.status.set(f'自动快照失败 · {exc}')

    def recover(self):
        directory=self.backup.parent
        if not directory.is_dir() or not list(directory.glob('*.json')):
            self.status.set('没有可恢复的快照。')
            return
        selected=filedialog.askopenfilename(parent=self.root,initialdir=directory,
                    title='选择按启动时间命名的快照',filetypes=[('快照','*.json')])
        if not selected: return
        def done(data):
            self.apply_project(None,data)
            self.baseline=None
            self.status.set('已恢复快照。请另存项目，在线参考视频需重新获取。')
        def load(): self.background(lambda:pr.Archive.load(Path(selected)),done)
        if self.can_leave(load): load()

    def cache_manager(self):
        folder=match.DEFAULT_CACHE
        folder.mkdir(parents=True,exist_ok=True)
        files=list(folder.glob('*.npz'))
        old=[p for p in files if p.stat().st_mtime<time.time()-90*86400 and len(p.stem)==64]
        window=tk.Toplevel(self.root)
        window.title('索引管理')
        window.transient(self.root)
        window.grab_set()
        ttk.Label(window,text=f'正片与长参考索引  ·  {len(files)} 个  ·  {sum(p.stat().st_size for p in files)/1048576:.1f} MB\n'
                  f'超过 90 天未写入的索引有 {len(old)} 个。移出后会按需重建。\n{folder}',padding=16).pack()
        def archive():
            to=filedialog.askdirectory(parent=window,title='选择其他位置存放旧索引')
            if not to: return
            import shutil
            dest=Path(to)/('旧索引-'+uuid.uuid4().hex[:8])
            try:
                dest.mkdir()
                for path in old: shutil.move(str(path),str(dest/path.name))
                self.status.set(f'已移出 {len(old)} 个旧索引至 {dest}')
                window.destroy()
            except OSError as exc: self.error(exc)
        ttk.Button(window,text='打开索引目录',command=lambda:os.startfile(folder)).pack(side='left',padx=12,pady=8)
        if old: ttk.Button(window,text='移出旧索引…',command=archive).pack(side='right',padx=12)

    def make_bundle(self):
        cuts=tuple(self.queue)
        if not cuts:
            self.status.set('请按组接顺序将各段确认加入队列。')
            return
        if not messagebox.askokcancel('制作 MAD',f'按队列顺序制作 {len(cuts)} 段静音 1080p / 24 fps SDR 素材、合集和 XML、EDL、CSV。队列会保留。请选择有足够空间的目录。',parent=self.root):
            return
        folder=filedialog.askdirectory(parent=self.root)
        if not folder:return
        def done(dest):
            self.status.set(f'已生成剪辑工程 · {dest}')
            os.startfile(dest)
        self.background(lambda:studio.bundle(cuts,Path(folder),lambda msg:self.events.put(('status',msg))),done)

    def save_record(self,cut,path):
        self.history.append((cut,path))
        try: studio.remember(cut,path)
        except (sqlite3.Error,OSError) as exc:
            self.status.set(f'文件已导出，但素材库未写入 · {exc}')

    def browse(self):
        w=tk.Toplevel(self.root)
        w.title('原画素材库 · 本地跨项目检索')
        w.geometry('970x555')
        w.transient(self.root)
        w.columnconfigure(0,weight=1)
        w.rowconfigure(1,weight=1)
        top=ttk.Frame(w,padding=10)
        top.grid(row=0,column=0,sticky='ew')
        query=tk.StringVar()
        ttk.Label(top,text='作品 / 署名 / 别名 / 标签 / 帖子编号').pack(side='left')
        entry=ttk.Entry(top,textvariable=query,width=36)
        entry.pack(side='left',padx=10)
        tree=self.tree(w,1,[('work','作品',160),('artist','原画师',140),('ref','正片',235),
                            ('start','起点',125),('len','时长',85),('note','别名与标签',175)],9)
        panel=ttk.Frame(w,padding=10)
        panel.grid(row=2,column=0,sticky='ew')
        photo=ttk.Label(panel)
        photo.grid(row=0,column=0,rowspan=3,padx=8)
        details=tk.StringVar(value='仅记录 v12 导出的文件。也可以打开旧项目后导入其导出记录。')
        ttk.Label(panel,textvariable=details,wraplength=660).grid(row=0,column=1,columnspan=3,sticky='w')
        note=tk.StringVar()
        ttk.Entry(panel,textvariable=note,width=40).grid(row=1,column=1,sticky='w')
        items=[]
        def refresh(*_):
            tree.delete(*tree.get_children())
            items[:]=list(studio.records(query.get()))
            for i,(c,path,label) in enumerate(items):
                tree.insert('','end',iid=str(i),values=(c.work,c.artist,c.source.name,match.seconds(c.start),
                              f'{c.end-c.start:.2f}s',label))
        def selected():
            if tree.selection(): return items[int(tree.selection()[0])]
        def show(_):
            if not selected(): return
            c,path,label=selected()
            note.set(label)
            photo.configure(image='')
            details.set(f'{path}\n{c.ref}   {c.tags[:170]}')
            if not path.is_file():
                details.set('原文件已移动 · '+str(path))
                return
            def ready(data):
                if w.winfo_exists() and selected() and selected()[1]==path:
                    photo.pic=tk.PhotoImage(master=w,data=base64.b64encode(data),format='PNG')
                    photo.configure(image=photo.pic)
            def worker():
                try:
                    raw=match.still(path,(c.end-c.start)/2)
                    self.events.put(('thumb',(ready,raw)))
                except (OSError,ValueError): pass
            Thread(target=worker,daemon=True).start()
        def save():
            if selected():
                studio.annotate(selected()[1],note.get())
                refresh()
        def reveal():
            if selected() and selected()[1].parent.is_dir(): os.startfile(selected()[1].parent)
        def import_history():
            for c,path in self.history: studio.remember(c,path)
            refresh()
        tree.bind('<<TreeviewSelect>>',show)
        ttk.Button(top,text='导入当前项目导出记录',command=import_history).pack(side='right')
        ttk.Button(panel,text='保存别名与标签',command=save).grid(row=1,column=2,padx=5)
        ttk.Button(panel,text='打开所在目录',command=reveal).grid(row=1,column=3)
        query.trace_add('write',refresh)
        refresh()
        entry.focus_set()
