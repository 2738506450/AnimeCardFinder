from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from copy import deepcopy
from functools import partial
import math
import os
from pathlib import Path
from queue import Empty, Queue
import sys
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import theme, workspace, studio, editor, match, season, project as pr, scan as scanner


VIDEO_TYPES = [('视频文件', '*.mkv *.mp4 *.webm *.mov *.avi *.ts *.m2ts *.m4v *.gif'), ('所有文件', '*.*')]


PROJECT_TYPES = [('提取项目', '*.acf.json'), ('JSON 文件', '*.json')]
EXTENSIONS = {s[1:] for s in VIDEO_TYPES[0][1].split()}


@dataclass(frozen=True)
class ComparisonRange:
    reference: Path
    source: Path
    ref_start: float
    ref_end: float
    start: float
    end: float

    def positions(self, fraction):
        ref_span, source_span = self.ref_end - self.ref_start, self.end - self.start
        return self.ref_start + ref_span * fraction, self.start + source_span * fraction


class SynchronizedPreview(editor.Player):
    def __init__(self, parent, events):
        self.parent, self.events = parent, events
        self.section = self.wanted = self.timer = None
        self.frame_busy = self.strip_busy = self.dragging = self.closed = False
        self.strip = self.strip_requested = None
        self.images = []
        self.canvases = []
        self.times = []
        self.scrub = tk.DoubleVar(master=parent, value=50)
        self.note = tk.StringVar(master=parent, value='选中候选后，拖动滑块对照画面。')
        parent.columnconfigure((0, 1), weight=1)
        ttk.Label(parent, text='双画面对照', style='Heading.TLabel').grid(row=0, column=0, columnspan=2, sticky='w')
        for column, label in enumerate(('参考', '高清正片')):
            ttk.Label(parent, text=label).grid(row=1, column=column, sticky='w', padx=3, pady=(6, 3))
            canvas = tk.Canvas(parent, width=match.PREVIEW_WIDTH, height=match.PREVIEW_HEIGHT,
                               bg='#0c0d0f', highlightthickness=0)
            canvas.grid(row=2,column=column,padx=3,sticky='ew')
            canvas.bind('<Button-1>',lambda e:e.widget.focus_set())
            canvas.bind('<Configure>',self.recenter)
            self.canvases.append(canvas)
            theme.placeholder(canvas,column)
            timecode = tk.StringVar(master=parent,value='--:--:--.---')
            ttk.Label(parent, textvariable=timecode,style='Time.TLabel').grid(row=4, column=column, padx=3, sticky='w')
            self.times.append(timecode)
        self.slider = ttk.Scale(parent, from_=0, to=100, variable=self.scrub)
        self.slider.grid(row=3, column=0, columnspan=2, sticky='ew', padx=3, pady=(8, 5))
        self.slider.state(['disabled'])
        self.slider.bind('<ButtonPress-1>', self.begin_drag)
        self.slider.bind('<ButtonRelease-1>', self.end_drag)
        self.scrub.trace_add('write', self.move)
        self.setup_player()
        self.draw()
        ttk.Label(parent, textvariable=self.note,style='Hint.TLabel').grid(row=6, column=0, columnspan=2, padx=3, pady=(6, 0), sticky='w')

    def recenter(self,event):
        c=event.widget
        if self.images:
            c.coords('shot',event.width//2,match.PREVIEW_HEIGHT//2)
        elif c in self.canvases:
            theme.placeholder(c,self.canvases.index(c))

    def set_range(self, section):
        if self.closed or self.section == section:
            return
        self.pause()
        self.actual=None
        self.section = section
        self.strip = self.wanted = None
        self.window=(0.,1.)
        self.draw()
        self.images = []
        self.zoom_update()
        if self.zoom and self.zoom.winfo_exists(): self.zoom.destroy()
        for canvas, timecode in zip(self.canvases, self.times):
            canvas.delete('all')
            timecode.set('--:--:--.---')
            theme.placeholder(canvas,self.canvases.index(canvas))
        self.slider.state(['!disabled'] if section else ['disabled'])
        if section:
            self.move()
            self.start_strip()
        else:
            self.note.set('选中候选后，拖动滑块对照画面。')

    def begin_drag(self, _event):
        self.pause()
        self.dragging = True

    def end_drag(self, _event):
        self.dragging = False
        self.parent.after_idle(self.move)

    def move(self, *_):
        if self.closed or self.section is None:
            return
        self.pointer()
        self.actual=None
        if self.in_tick:
            a,b=self.window
            if not self.strip_busy and (self.scrub.get()/100<a or self.scrub.get()/100>b):
                self.strip=self.strip_requested=None
                self.start_strip()
                self.draw()
            return
        self.pause()
        fraction = min(1.0, max(0.0, self.scrub.get() / 100))
        a,b=self.window
        if self.dragging and self.strip is not None and a<=fraction<=b:
            fraction=(fraction-a)/(b-a)
            self.wanted = None
            count, pixels = self.strip
            index = min(count - 1, round(count * fraction))
            size = match.PREVIEW_WIDTH * match.PREVIEW_HEIGHT * 3
            header = f'P6\n{match.PREVIEW_WIDTH} {match.PREVIEW_HEIGHT}\n255\n'.encode('ascii')
            pictures = tuple(header + strip[index * size:(index + 1) * size] for strip in pixels)
            self.show(pictures, self.section.positions(a+(b-a)*index/count), 'PPM')
            return
        if not self.dragging and self.strip and (fraction<a or fraction>b or
                (fraction>=b and b<1) or (fraction<=a and a>0)):
            self.strip=self.strip_requested=None
            self.start_strip()
            self.draw()
        self.wanted = self.section, fraction
        self.note.set('正在定位两边画面…')
        if self.timer is None:
            self.timer = self.parent.after(35, self.start_frame)

    def start_frame(self):
        self.timer = None
        if self.closed or self.frame_busy or self.wanted is None:
            return
        request, self.wanted = self.wanted, None
        section, fraction = request
        self.frame_busy = True
        self.load_pair('preview_frame', request,
                       partial(match.exact_preview, section.reference, section.ref_start, section.ref_end, fraction),
                       partial(match.exact_preview, section.source, section.start, section.end, fraction))

    def start_strip(self):
        section = self.section
        if self.closed or self.strip_busy or section is None or section is self.strip_requested:
            return
        span = max(section.ref_end - section.ref_start, section.end - section.start)
        w=min(1.,36/span)
        a=min(1-w,max(0,self.scrub.get()/100-w/2))
        self.window=(a,a+w)
        first,last=section.positions(a),section.positions(a+w)
        span*=w
        count = max(3, min(144, math.ceil(span * 12)))
        self.strip_busy = True
        self.strip_requested = section
        self.load_pair('preview_strip', (section, count),
                       partial(match.preview_strip, section.reference, first[0], last[0], count),
                       partial(match.preview_strip, section.source, first[1], last[1], count))

    def load_pair(self, event, request, left, right):
        def work():
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    pair = pool.submit(left), pool.submit(right)
                    data = tuple(future.result() for future in pair)
            except Exception as exc:
                data = exc
            self.events.put((event, (request, data)))

        Thread(target=work, daemon=True).start()

    def receive(self, event, payload):
        (section, value), data = payload
        active = not self.closed and self.section is section
        if event == 'preview_strip':
            self.strip_busy = False
            if active and not isinstance(data, Exception):
                self.strip = value, data
                self.draw()
                if self.dragging:
                    self.move()
            self.start_strip()
            return
        self.frame_busy = False
        if active and not self.playing and (self.wanted is None or self.dragging) and not (self.dragging and self.strip is not None):
            if isinstance(data, Exception):
                self.note.set('这个位置无法预览，请移动滑块或调整范围。')
            else:
                pictures, times = zip(*data)
                self.actual=times[1]
                self.show(pictures, times, 'PNG')
        if self.wanted is not None and self.timer is None:
            self.start_frame()

    def show(self, pictures, positions, image_format):
        self.images = [tk.PhotoImage(master=self.parent, data=base64.b64encode(pic) if image_format == 'PNG' else pic,
                                     format=image_format) for pic in pictures]
        for canvas, image, timecode, position in zip(self.canvases, self.images, self.times, positions):
            canvas.delete('all')
            canvas.create_image(max(match.PREVIEW_WIDTH,canvas.winfo_width())//2,match.PREVIEW_HEIGHT//2,image=image,anchor='center',tags='shot')
            timecode.set(match.seconds(position))
        self.zoom_update()
        self.note.set('拖动中 · 缩略预览' if image_format == 'PPM' else '青线  相似度      橙线  疑似切镜      绿线  当前帧')


class App(workspace.Workspace):
    def __init__(self, root):
        self.root = root
        root.title('动画原画卡提取器 12.1')
        root.geometry('1140x760')
        root.minsize(1040, 690)
        root.configure(bg=theme.BG)
        self.style()
        icon=Path(__file__).with_name('desk.ico')
        if icon.is_file():
            self.root.iconbitmap(default=str(icon))
        self.events = Queue()
        self.jobs = {}
        self.sources = []
        self.history = []
        self.project_path = None
        self.default_artist = ''
        self.artist_hint = tk.StringVar(value='可手填，也可从帖子标签选择')
        self.detail_label = tk.StringVar(value='匹配结果')
        self.library_label = tk.StringVar(value='尚未添加正片')
        self.loading = False
        self.destroyed = False
        self.queue = []
        self.queue_label = tk.StringVar(value='已确认  0')
        self.online = tk.BooleanVar(value=False)
        self.task = None
        self.restore = False
        self.busy = False
        self.temporary = tempfile.TemporaryDirectory(prefix='AnimeCardFinder-')
        self.actions = []
        self.source = tk.StringVar()

        self.work = tk.StringVar()
        self.artist = tk.StringVar()
        self.output = tk.StringVar(value=str(match.DEFAULT_OUTPUT))
        self.audio = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='选择正片或整季目录，添加参考后点击「匹配全部参考」。')
        self.start = tk.StringVar()
        self.end = tk.StringVar()
        self.selected = None
        self.range_update = None
        self.undos={}
        self.setup_studio()
        self.build()
        for key in ('space','Left','Right','i','o','a','d','Return','Control-e','Control-z'):
            root.bind('<'+key+'>',lambda e,k=key:self.shortcut(e,k))
        self.baseline = self.snapshot()
        self.title()
        root.bind('<Control-n>', lambda _: self.new_project())
        self.artist.trace_add('write', self.remember_artist)
        root.bind('<Control-s>', lambda _: self.save_project())
        root.bind('<Control-o>', lambda _: self.open_project())
        root.bind('<Control-Shift-S>', lambda _: self.save_project(save_as=True))
        for variable in (self.start, self.end):
            variable.trace_add('write', self.remember)
        for variable in (self.source, self.start, self.end):
            variable.trace_add('write', self.schedule_comparison)
        root.update_idletasks()
        width=min(root.winfo_screenwidth()-20,max(root.winfo_reqwidth()+36,1280))
        height=min(root.winfo_screenheight()-78,max(root.winfo_reqheight()+62,810))
        root.minsize(min(width, root.winfo_reqwidth()), min(height, root.winfo_reqheight()))
        root.geometry(f'{width}x{height}+{max(0,(root.winfo_screenwidth()-width)//2)}+{max(0,(root.winfo_screenheight()-height-45)//2)}')
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(30, self.poll)

    def style(self):
        theme.setup(self.root)

    def project_menu(self):
        if hasattr(self,"project_popup"): self.project_popup.destroy()
        menu=self.project_popup=tk.Menu(self.root,tearoff=False,bg=theme.PANEL,fg=theme.WHITE,activebackground='#344530',activeforeground=theme.LIME)
        for title,fn,key in [('新建项目',self.new_project,'Ctrl+N'),('打开项目',self.open_project,'Ctrl+O'),
                            ('保存项目',self.save_project,'Ctrl+S'),('另存为',lambda:self.save_project(save_as=True),'Ctrl+Shift+S'),
                            ('恢复快照',self.recover,''),('索引管理',self.cache_manager,''),('导出记录',lambda:self.review(True),'')]:
            menu.add_command(label=title,command=fn,accelerator=key)
        menu.add_separator()
        menu.add_checkbutton(label='自动快照',variable=self.autosave)
        widget=self.project_button
        try: menu.tk_popup(widget.winfo_rootx(),widget.winfo_rooty()+widget.winfo_height())
        finally:
            menu.grab_release()

    def button(self, parent, title, command, primary=False):
        widget = ttk.Button(parent, text=title, command=command, style='Primary.TButton' if primary else 'TButton')
        self.actions.append(widget)
        return widget

    def build(self):
        tight=self.root.winfo_screenheight()<850
        pad=9 if tight else 15
        main=ttk.Frame(self.root,padding=(14,8,14,7),style='Shell.TFrame')
        main.pack(fill='both',expand=True)
        main.columnconfigure(0,weight=1)
        main.columnconfigure(1,weight=3)
        main.rowconfigure(1,weight=1)
        header=ttk.Frame(main,style='Shell.TFrame')
        header.grid(row=0,column=0,columnspan=2,sticky='ew',pady=(0,8))
        theme.mark(header)
        ttk.Label(header,text='动画原画卡提取器',style='Title.TLabel').pack(side='left')
        ttk.Label(header,text='12.1',style='Version.TLabel').pack(side='left',padx=(7,16))
        self.project_button=self.button(header,'项目  ▾',self.project_menu)
        self.project_button.pack(side='left')
        for name,fn in [('打开',self.open_project),('保存',self.save_project),('素材库',self.browse),('制作 MAD',self.make_bundle)]:
            btn=self.button(header,name,fn)
            btn.configure(style='Nav.TButton')
            btn.pack(side='left',padx=3)
        self.button(header,'批量导出',self.batch,True).pack(side='right')
        self.button(header,'',self.review).pack(side='right',padx=7)
        self.actions[-1].configure(textvariable=self.queue_label)
        self.stop=ttk.Button(header,text='取消任务',command=self.cancel,state='disabled',style='Nav.TButton')
        self.stop.pack(side='right')
        left=ttk.Frame(main,style='Shell.TFrame')
        left.grid(row=1,column=0,sticky='nsew',padx=(0,5))
        right=ttk.Frame(main,style='Shell.TFrame')
        right.grid(row=1,column=1,sticky='nsew',padx=(5,0))
        for side in (left,right):
            side.columnconfigure(0,weight=1)
            side.rowconfigure(1,weight=1)
        project=ttk.Frame(left,padding=pad,style='Panel.TFrame')
        project.grid(row=0,column=0,sticky='ew',pady=(0,10))
        project.columnconfigure(1, weight=1)
        library = ttk.Frame(project, style='Panel.TFrame')
        library.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0,4))
        ttk.Label(library, text='正片与导出', style='Heading.TLabel').pack(side='left')
        ttk.Label(library, textvariable=self.library_label, style='Hint.TLabel').pack(side='left', padx=8)
        self.button(library, '整季目录', self.pick_folder).pack(side='right')
        self.button(library, '选择正片', self.pick_source).pack(side='right', padx=5)
        ttk.Label(project, text='当前正片').grid(row=1, column=0, sticky='w', padx=(0,7))
        self.source_box = ttk.Combobox(project, textvariable=self.source, state='readonly', width=26)
        self.source_box.grid(row=1, column=1, columnspan=2, sticky='ew', pady=2)
        self.source_box.bind('<<ComboboxSelected>>', self.switch_episode)
        self.entry(project, 2, '作品名', self.work)
        self.button(project, '打开目录', self.open_output).grid(row=2, column=2, padx=(5,0))
        ttk.Label(project, text='原画师').grid(row=3, column=0, sticky='w', padx=(0,7))
        self.artist_box = ttk.Combobox(project, textvariable=self.artist, width=18)
        self.artist_box.grid(row=3, column=1, sticky='ew')
        self.button(project, '标签署名', self.pick_artist).grid(row=3, column=2, padx=(5,0))
        self.entry(project, 4, '导出到', self.output, '选择目录', self.pick_output)
        codecbar=ttk.Frame(project,style='Panel.TFrame')
        codecbar.grid(row=5,column=0,columnspan=2,sticky='ew')
        ttk.Combobox(codecbar,textvariable=self.profile,values=list(studio.MODES),width=15,state='readonly').pack(side='left')
        self.actions.append(ttk.Checkbutton(codecbar,text='CUDA 建索引',variable=self.cuda))
        self.actions[-1].pack(side='left',padx=5)
        ttk.Checkbutton(project, variable=self.audio, text='保留音轨').grid(row=5, column=2, sticky='e')

        refs=ttk.Frame(left,padding=pad,style='Panel.TFrame')
        refs.grid(row=1,column=0,sticky='nsew')
        refs.columnconfigure(0, weight=1)
        refs.rowconfigure(2, weight=1)
        ttk.Label(refs, text='参考片段',
                  style='Heading.TLabel').grid(row=0, column=0, sticky='w')
        online = ttk.Checkbutton(refs, text='允许联网获取参考', variable=self.online)
        online.grid(row=0, column=0, sticky='e')
        self.actions.append(online)
        tools = ttk.Frame(refs, style='Panel.TFrame')
        tools.grid(row=1, column=0, sticky='ew', pady=(6, 5))
        self.button(tools, '本地参考', self.pick_references).pack(side='left', padx=(0, 5))
        self.button(tools, '帖子链接', self.add_url).pack(side='left', padx=(0, 5))
        self.button(tools, '移除', self.remove).pack(side='left')
        foot=ttk.Frame(refs,style='Panel.TFrame')
        foot.grid(row=3,column=0,sticky='ew',pady=(10,0))
        self.network=tk.StringVar()
        def network(*_):
            self.network.set('●  允许联网获取参考' if self.online.get() else '●  本地处理')
        self.online.trace_add('write',network)
        network()
        ttk.Label(foot,textvariable=self.network,style='Hint.TLabel').pack(side='left')
        self.button(foot,'匹配全部参考',self.scan,True).pack(side='right')
        self.button(tools, '拆分当前', lambda: self.scan(True)).pack(side='right', padx=5)
        self.refs = self.tree(refs, 2, [('ref', '文件 / 帖子', 172), ('credit','原画师',88), ('state', '状态', 138)], 3)
        self.refs.bind('<<TreeviewSelect>>', self.show_job)

        results=ttk.Frame(right,padding=pad,style='Panel.TFrame')
        results.grid(row=1,column=0,sticky='nsew')
        results.columnconfigure(0, weight=1)
        result_title = ttk.Frame(results,style='Panel.TFrame')
        result_title.grid(row=0,column=0,sticky='ew',pady=(0,5))
        ttk.Label(result_title, textvariable=self.detail_label, style='Heading.TLabel').pack(side='left')
        self.button(result_title, '查看详情', self.details).pack(side='right')
        results.rowconfigure(1,weight=1)
        self.matches = self.tree(results, 1, [('episode','正片',95),('start', '开始', 108), ('end', '结束', 108),
                                             ('ref', '参考范围', 112), ('score', '相似度', 72)], 1 if tight else 2)
        self.matches.tag_configure('review',foreground='#ffb66a')
        self.matches.bind('<<TreeviewSelect>>', self.choose_candidate)
        ranges = ttk.Frame(results, style='Panel.TFrame')
        ranges.grid(row=2, column=0, sticky='ew', pady=(9, 5))
        ranges.columnconfigure((1, 3), weight=1)
        ttk.Label(ranges, text='入点').grid(row=0, column=0, padx=(0, 5))
        ttk.Entry(ranges, textvariable=self.start, width=13,font=("Consolas",11),justify="center").grid(row=0, column=1, sticky='ew')
        ttk.Label(ranges, text='出点').grid(row=0, column=2, padx=(10, 5))
        ttk.Entry(ranges, textvariable=self.end, width=13,font=("Consolas",11),justify="center").grid(row=0, column=3, sticky='ew')
        controls = ttk.Frame(results, style='Panel.TFrame')
        controls.grid(row=3, column=0, sticky='ew', pady=(7, 0))
        for label, ending in [('起点', False), ('终点', True)]:
            for sign, direction in [('−', -1), ('+', 1)]:
                button = self.button(controls, label+sign+'1', partial(self.step, ending, direction))
                button.configure(width=5,padding=(3,4))
                button.pack(side='left', padx=(0, 5))
        bottom = ttk.Frame(results, style='Panel.TFrame')
        bottom.grid(row=4, column=0, sticky='ew', pady=(9, 0))
        ttk.Label(bottom, text='入点帧包含在内，出点帧不导出', style='Hint.TLabel').pack(side='left')
        self.button(bottom, '确认加入队列', self.confirm, True).pack(side='right')
        self.button(bottom, '单条导出', self.export).pack(side='right', padx=6)

        preview=ttk.Frame(right,padding=pad,style='Panel.TFrame')
        preview.grid(row=0,column=0,sticky='ew',pady=(0,10))
        tools9=ttk.Frame(controls,style='Panel.TFrame')
        tools9.pack(side='right')
        for name,fn in [('起点 I',lambda:self.mark(False)),('终点 O',lambda:self.mark(True)),
                        ('吸附切镜',self.snap_scene),('撤销',self.undo),('快捷键',self.help_keys)]:
            btn=self.button(tools9,name,fn)
            btn.configure(padding=(5,4))
            btn.pack(side='left',padx=(0,3))
        self.empty_refs=tk.Label(self.refs,text='还没有参考片段\n添加本地视频或粘贴帖子链接',bg=theme.FIELD,
                                 fg=theme.SUB,font=(theme.FONT,10),justify='center',pady=4)
        self.empty_hits=tk.Label(self.matches,text='完成匹配后，在这里选择候选和调整切点',bg=theme.FIELD,
                                 fg=theme.SUB,font=(theme.FONT,9))
        self.empty_refs.bind('<Button-1>',lambda _: self.pick_references() if not self.busy else None)
        self.empty_refs.configure(cursor='hand2')
        self.refresh_empty()
        self.comparison = SynchronizedPreview(preview, self.events)
        for i,canvas in enumerate(self.comparison.canvases):
            def click(event,index=i):
                event.widget.focus_set()
                if not self.busy and not self.comparison.section:
                    (self.pick_references if index==0 else self.pick_source)()
            canvas.bind('<Button-1>',click)
        if tight:
            for hint in preview.grid_slaves(row=6): hint.grid_remove()
        self.comparison.graph.bind('<Button-1>',lambda e:e.widget.focus_set(),add='+')
        ttk.Label(main, textvariable=self.status, style='Status.TLabel', width=96,anchor='w').grid(
            row=2,column=0,columnspan=2,sticky='w',pady=(6,0))
        ttk.Label(main,text='Space  播放     ← →  逐帧     I / O  设点',style='Status.TLabel').grid(
            row=2,column=1,sticky='e',pady=(6,0))

    def entry(self, parent, row, label, variable, action=None, callback=None):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', padx=(0, 7), pady=3)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky='ew', pady=3)
        if action:
            self.button(parent, action, callback).grid(row=row, column=2, padx=(5, 0), pady=2)

    @staticmethod
    def tree(parent, row, columns, height):
        holder = ttk.Frame(parent, style='Panel.TFrame')
        holder.grid(row=row, column=0, sticky='nsew')
        tree = ttk.Treeview(holder, height=height, columns=[name for name, _, _ in columns],
                            show='headings', selectmode='browse')
        for name, text, width in columns:
            tree.heading(name, text=text, anchor='w')
            tree.column(name, width=width, minwidth=60, stretch=name in {'ref', 'start', 'end'})
        scrollbar = ttk.Scrollbar(holder, orient='vertical', command=tree.yview)
        def scroll(a,b):
            scrollbar.set(a,b)
            if float(a)<=0 and float(b)>=1:
                scrollbar.pack_forget()
            elif not scrollbar.winfo_manager():
                scrollbar.pack(side='right',fill='y',before=tree)
        tree.configure(yscrollcommand=scroll)
        tree.pack(fill='both', expand=True)
        return tree

    def refresh_empty(self):
        for tree,label in ((self.refs,self.empty_refs),(self.matches,self.empty_hits)):
            if tree.get_children(): label.place_forget()
            else: label.place(relx=.5,rely=.5,y=14,anchor='center')

    def update_row(self,key,state=None):
        job=self.jobs[key]
        self.refs.item(key,values=(job.name,job.artist or ('有标签' if job.artists else '—'),state or job.state))

    def remember_artist(self,*_):
        if self.loading:
            return
        if job:=self.jobs.get(self.selected):
            job.artist=self.artist.get()
            self.update_row(self.selected)
        else:
            self.default_artist=self.artist.get()

    def credit_display(self,job):
        self.loading=True
        self.artist.set(job.artist if job else self.default_artist)
        self.artist_box.configure(values=job.artists if job else ())
        if job and job.artists:
            note=f'{len(job.artists)} 个作者标签 · '+('含推测或未知，请核对' if job.presumed else '下拉选择，需核对')
        elif job and job.tags:
            note='仅有未确认标签 · 点击「标签署名」'
        else:
            note='署名按参考保存，可手填或从标签选择'
        self.artist_hint.set(note)
        self.loading=False

    def pick_artist(self):
        job=self.jobs.get(self.selected)
        window=tk.Toplevel(self.root)
        window.transient(self.root)
        window.title('核对原画师署名')
        window.geometry('510x435')
        window.configure(bg=theme.PANEL)
        panel=ttk.Frame(window,padding=16,style='Panel.TFrame')
        panel.pack(fill='both',expand=True)
        text='仅将明确标为 artist 的标签列为候选。请根据镜头核对，上传者不计入署名。'
        if job and job.presumed:
            text='此帖含推测或未知作者标记。请先核对原画师及其负责的镜头。'
        ttk.Label(panel,text=text,wraplength=455).pack(anchor='w',pady=(0,8))
        box=tk.Listbox(panel,selectmode='extended',exportselection=False,relief='flat',bg=theme.FIELD,fg=theme.WHITE,
                       font=('Microsoft YaHei UI',10),selectbackground='#235f91',height=8)
        box.pack(fill='both',expand=True)
        names=[]
        if job:
            names=job.artists+[t for t in job.tags if t not in job.artists]
            for name in names:
                box.insert('end',('作者候选   ' if name in job.artists else '其他标签   ')+name)
        value=tk.StringVar(value=self.artist.get())
        def picked(_):
            chosen=[names[i] for i in box.curselection()]
            if chosen:
                value.set('、'.join(chosen))
        box.bind('<<ListboxSelect>>',picked)
        ttk.Label(panel,text='可多选或手动输入。确认后再加入导出队列。').pack(anchor='w',pady=6)
        ttk.Entry(panel,textvariable=value).pack(fill='x')
        also=tk.BooleanVar(value=False)
        ttk.Checkbutton(panel,text='同时填入所有空白署名，并作为新增参考的默认值',variable=also).pack(anchor='w',pady=8)
        def apply():
            self.artist.set(value.get().strip())
            if also.get():
                self.default_artist=self.artist.get()
                for k,j in self.jobs.items():
                    if not j.artist.strip():
                        j.artist=self.default_artist
                        self.update_row(k)
            window.destroy()
        ttk.Button(panel,text='应用署名',command=apply,style='Primary.TButton').pack(side='right')
        ttk.Button(panel,text='取消',command=window.destroy).pack(side='right',padx=6)
        window.grab_set()

    @staticmethod
    def short_time(value):
        t=match.seconds(value)
        return t[3:8] if t.startswith('00:') else t[:8]

    def details(self):
        job=self.jobs.get(self.selected)
        if not job:
            self.status.set('请先选择参考。')
            return
        window=tk.Toplevel(self.root)
        window.title('参考与匹配详情')
        window.transient(self.root)
        window.geometry('820x470')
        text=tk.Text(window,bg=theme.FIELD,fg=theme.WHITE,relief='flat',font=('Microsoft YaHei UI',10),
                     padx=15,pady=12,wrap='word')
        scroll=ttk.Scrollbar(window,command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        text.pack(fill='both',expand=True)
        lines=[job.value, f'{job.state}  ·  参考时长 {match.seconds(job.duration)}  ·  署名 {job.artist or "未填"}','']
        if job.artists:
            lines+=['作者标签  '+'、'.join(job.artists)+('（含推测或未知）' if job.presumed else ''),'']
        gaps=season.gaps(job.candidates,job.duration)
        if gaps:
            lines+=['未匹配区间（至少 0.30 秒）']+[f'{match.seconds(a)} — {match.seconds(b)}' for a,b in gaps]+['']
        for i,c in enumerate(job.candidates):
            lines.append(f'{i+1:02d}   {self.sources[c.episode]}')
            if c.ref_start is not None:
                lines.append(f'参考   {match.seconds(c.ref_start)} — {match.seconds(c.ref_end)}')
            lines.append(f'正片   {match.seconds(c.start)} — {match.seconds(c.end)}')
            if i in job.edits:
                lines.append('手调   '+' — '.join(job.edits[i]))
            lines.append(f'相似度 {c.score:.1%}   覆盖 {c.coverage:.1%}   边界 {c.boundary_score:.1%}   速度 {c.speed:.4f}×\n')
        text.insert('end','\n'.join(lines))
        text.configure(state='disabled')

    def snapshot(self):
        selected=list(self.jobs).index(self.selected) if self.selected in self.jobs else None
        return pr.Archive(list(self.sources),self.source.get(),self.work.get(),self.default_artist,
                          self.output.get().strip().strip('"'),self.audio.get(),deepcopy(list(self.jobs.values())),
                          selected,list(self.queue),list(self.history))

    def title(self):
        name=self.project_path.name if self.project_path else '未命名项目'
        self.root.title(f'{name}  ·  动画原画卡提取器 12.1')

    def can_leave(self,after):
        if self.baseline==self.snapshot():
            return True
        answer=messagebox.askyesnocancel('保存项目','项目中有未保存的更改。要保存后再继续吗？\n选择“否”会放弃上次保存之后的修改。',parent=self.root)
        if answer is True:
            self.save_project(after=after)
        return answer is False

    def save_project(self,save_as=False,after=None):
        if self.busy:
            return
        path=None if save_as else self.project_path
        if not path:
            filename=filedialog.asksaveasfilename(parent=self.root,title='保存提取项目',filetypes=PROJECT_TYPES,
                defaultextension='.acf.json',initialfile=match.file_part(self.work.get().strip(' .') or '原画卡')+'.acf.json')
            if not filename:
                return
            path=Path(filename)
        snapshot=self.snapshot()
        try:
            if snapshot.output:
                pr.localpath(snapshot.output)
            for source in snapshot.sources:
                pr.localpath(str(source))
            for job in snapshot.jobs:
                if not pr.remote(job.value):
                    pr.localpath(job.value)
            for cut in snapshot.queue+[c for c,_ in snapshot.history]:
                pr.localpath(str(cut.source))
                pr.localpath(str(cut.output))
        except ValueError as exc:
            self.error(exc)
            return
        def saved(_):
            self.project_path=path
            self.baseline=snapshot
            self.title()
            self.status.set(f'项目已保存 · {path.name} · {len(snapshot.queue)} 条待导出')
            if after and snapshot==self.snapshot():
                after()
        self.status.set('正在保存项目和已下载的参考…')
        self.background(lambda:snapshot.save(path),saved)

    def new_project(self):
        if self.busy:
            return
        def reset():
            self.apply_project(None,pr.Archive([], '', '', '', str(match.DEFAULT_OUTPUT),True,[],None,[],[]))
            self.status.set('新项目 · 选择正片或整季目录，再添加参考。')
        if self.can_leave(reset):
            reset()

    def open_project(self):
        if self.busy:
            return
        name=filedialog.askopenfilename(parent=self.root,title='打开提取项目',filetypes=PROJECT_TYPES)
        if not name:
            return
        path=Path(name)
        def load():
            self.status.set('正在读取项目 · 不联网')
            self.background(lambda:pr.Archive.load(path),lambda data:self.apply_project(path,data))
        if self.can_leave(load):
            load()

    def apply_project(self,path,data):
        self.comparison.set_range(None)
        self.refs.delete(*self.refs.get_children())
        self.undos.clear()
        self.jobs.clear()
        self.selected=None
        self.project_path=path
        self.sources=list(data.sources)
        self.refresh_library(data.current)
        self.work.set(data.work)
        self.default_artist=data.artist
        self.output.set(data.output)
        self.audio.set(data.audio)
        self.online.set(False)
        self.profile.set('标准 H.264')
        self.cuda.set(False)
        self.queue,self.history=list(data.queue),list(data.history)
        self.refresh_queue()
        for job in data.jobs:
            key=self.refs.insert('','end')
            self.jobs[key]=job
            self.update_row(key)
        if data.selected is not None:
            key=list(self.jobs)[data.selected]
            self.refs.selection_set(key)
            self.refs.see(key)
        self.show_job()
        self.title()
        self.baseline=self.snapshot()
        missing=sum(1 for p in self.sources if not p.is_file())
        self.status.set(f'项目已打开 · {len(self.sources)} 部正片，{len(self.jobs)} 条参考，{len(self.queue)} 条待导出 · 联网关闭'
                        + (f' · {missing} 部正片缺失' if missing else ''))

    def refresh_library(self,current):
        self.source_box.configure(values=[str(p) for p in self.sources])
        self.source.set(str(current) if current else '')
        self.source_box.xview_moveto(1)
        self.library_label.set(f'{len(self.sources)} 个文件' if self.sources else '尚未添加正片')

    def set_sources(self,paths,title=None):
        paths=season.unique_sources(paths)
        if not paths:
            self.status.set('目录中没有支持的视频，请选择包含正片的目录。')
            return
        if paths==self.sources:
            return
        if self.sources and any(j.candidates or j.edits for j in self.jobs.values()):
            if not messagebox.askokcancel('替换正片库','将清除原有候选和手调范围。确认队列与导出记录仍指向原文件，是否继续？',parent=self.root):
                return
        self.undos.clear()
        self.sources=paths
        self.refresh_library(paths[0])
        for key,job in self.jobs.items():
            job.reset()
            self.update_row(key)
        self.show_job()
        if not self.work.get().strip():
            self.work.set(title or (paths[0].stem if len(paths)==1 else paths[0].parent.name))
        self.status.set(f'已选择 {len(paths)} 个正片文件，匹配时将搜索整个列表。')

    def switch_episode(self,_=None):
        job=self.jobs.get(self.selected)
        if not job or self.source_box.current()<0:
            return
        ep=self.source_box.current()
        choices=[i for i,c in enumerate(job.candidates) if c.episode==ep]
        if choices:
            self.matches.selection_set(str(choices[0]))
            self.matches.see(str(choices[0]))
        else:
            self.matches.selection_remove(*self.matches.selection())
            if job.manual!=ep:
                job.edits.pop(None,None)
            job.manual=ep
            job.chosen=None
            self.status.set('该正片没有候选，可以手动输入范围。')
        self.choose_candidate()

    def pick_source(self):
        paths=filedialog.askopenfilenames(parent=self.root,title='选择一部或多部正片',filetypes=VIDEO_TYPES)
        if paths:
            self.set_sources(paths)

    def pick_folder(self):
        name=filedialog.askdirectory(parent=self.root,title='选择整季目录（只读取当前层）')
        if not name:
            return
        try:
            folder=Path(name)
            self.set_sources([p for p in folder.iterdir() if p.suffix.lower() in EXTENSIONS and p.is_file()],folder.name)
        except OSError as exc:
            self.error(exc)



    def pick_output(self):
        folder = Path(self.output.get())
        if path := filedialog.askdirectory(initialdir=folder if folder.is_dir() else folder.anchor or None):
            self.output.set(path)

    def pick_references(self):
        for path in filedialog.askopenfilenames(filetypes=VIDEO_TYPES):
            self.add_reference(path)

    def add_url(self):
        url = simpledialog.askstring('添加帖子链接', '粘贴 Sakugabooru 单个帖子或视频的 HTTPS 链接。', parent=self.root)
        if url and url.strip():
            try:
                pr.reference_key(url.strip())
            except ValueError as exc:
                messagebox.showerror('链接无效', str(exc), parent=self.root)
                return
            self.add_reference(url.strip())

    def add_reference(self, value):
        for key, job in self.jobs.items():
            if pr.reference_key(job.value) == pr.reference_key(value):
                self.status.set('已在列表中，已定位到原参考。')
                self.refs.selection_set(key)
                return
        job = pr.Reference(value,artist=self.default_artist)
        key = self.refs.insert('', 'end', values=(job.name, job.artist, job.state))
        self.jobs[key] = job
        self.refresh_empty()
        self.refs.selection_set(key)

    def remove(self):
        if selected := self.refs.selection():
            key = selected[0]
            self.refs.delete(key)
            self.jobs.pop(key)
            self.show_job()

    def remember(self, *_):
        job = self.jobs.get(self.selected)
        if job and not self.restore:
            job.edits[job.chosen] = self.start.get(), self.end.get()

    def show_job(self, _event=None):
        selected = self.refs.selection()
        self.selected = selected[0] if selected else None
        job = self.jobs.get(self.selected)
        self.matches.delete(*self.matches.get_children())
        self.root.after_idle(self.refresh_empty)
        self.restore = True
        self.start.set('')
        self.end.set('')
        self.restore = False
        self.credit_display(job)
        self.detail_label.set('匹配结果')
        if job is None:
            return
        if job.candidates:
            gaps = season.gaps(job.candidates, job.duration)
            note = f'  ·  {len(gaps)} 处空档' if gaps else ''
            self.detail_label.set(f'{job.state}  ·  {len(job.candidates)} 项{note}' if not job.state.startswith('分段匹配')
                                  else job.state + note)
        for idx, result in enumerate(job.candidates):
            section = '' if result.ref_start is None else (
                f'{self.short_time(result.ref_start)}–{self.short_time(result.ref_end)}')
            source=self.sources[result.episode]
            uncertain=result.boundary_score<.78 or result.coverage<.86 or result.score<.78
            self.matches.insert('', 'end', iid=str(idx), values=(
                f'{result.episode+1:02d} · {source.stem}', match.seconds(result.start), match.seconds(result.end),
                section, f'{max(0,result.score):.0%}'),tags=('review',) if uncertain else ())
        if job.chosen is None and None not in job.edits and job.candidates and (job.state == '相似度高' or job.state.startswith('分段匹配')):
            job.chosen = 0
        if job.chosen is not None:
            self.matches.selection_set(str(job.chosen))
            self.matches.see(str(job.chosen))
        self.choose_candidate()

    def choose_candidate(self, _event=None):
        job = self.jobs.get(self.selected)
        if not job:
            return
        selection = self.matches.selection()
        if selection:
            job.chosen = int(selection[0])
        if self.sources:
            ep=job.candidates[job.chosen].episode if job.chosen is not None else job.manual
            self.source.set(str(self.sources[ep]))
            self.source_box.xview_moveto(1)
        values = job.edits.get(job.chosen)
        if values is None and job.chosen is not None:
            candidate = job.candidates[job.chosen]
            values = match.seconds(candidate.start), match.seconds(candidate.end)
        self.restore = True
        for field, value in zip((self.start, self.end), values or ('', '')):
            if field.get() != value:
                field.set(value)
        self.restore = False
        self.schedule_comparison()

    def schedule_comparison(self, *_):
        if self.range_update is None:
            self.range_update = self.root.after_idle(self.update_comparison)

    def update_comparison(self):
        self.range_update = None
        job = self.jobs.get(self.selected)
        section = None
        if job and job.local:
            try:
                start, end = self.selected_range()
                selected = self.matches.selection()
                candidate = job.candidates[int(selected[0])] if selected else None
                ref_start, ref_end = 0, job.duration
                if candidate and candidate.ref_start is not None:
                    ref_start, ref_end = candidate.ref_start, candidate.ref_end
                section = ComparisonRange(job.local, self.source_path(), ref_start, ref_end, start, end)
            except (OSError, ValueError):
                pass
        self.comparison.set_range(section)

    def source_path(self):
        path = Path(self.source.get().strip().strip('"')).expanduser()
        if not path.is_file():
            raise ValueError('请先选择已下载的高清正片文件。')
        return path.resolve()

    def selected_range(self):
        start, end = match.parse_time(self.start.get()), match.parse_time(self.end.get())
        if end <= start:
            raise ValueError('结束时间必须晚于开始时间。')
        bound = self.jobs.get(self.selected)
        if bound and bound.stamps:
            ep=bound.candidates[bound.chosen].episode if bound.chosen is not None else bound.manual
            if ep>=len(self.sources) or self.source_path()!=self.sources[ep] or match.fingerprint(self.sources[ep])!=bound.stamps[ep]:
                raise ValueError('正片文件已更换，请重新匹配。')
        return start, end

    def scan(self, split=False):
        if self.busy:
            return
        try:
            if not self.sources:
                self.set_sources([self.source_path()])
            if not self.jobs:
                raise ValueError('请添加至少一条参考视频。')
            if split and not self.selected:
                raise ValueError('请在参考列表中选一项进行分段。')
            if split and self.jobs[self.selected].edits and not messagebox.askokcancel(
                '拆分当前', '新的分段结果会替换该参考的手调范围。已确认队列不变，继续吗？',parent=self.root):
                return
            pending=[(k,deepcopy(j)) for k,j in self.jobs.items() if not split or self.selected==k]
            stamps=tuple(match.fingerprint(p) if p.is_file() else None for p in self.sources)
            if not split and any(j.edits and not j.reusable(stamps) for _,j in pending):
                if not messagebox.askokcancel('重新匹配','部分媒体或结果已变更，重新匹配可能覆盖手调范围。继续吗？',parent=self.root):
                    return
        except (ValueError,OSError) as exc:
            self.error(exc)
            return
        match.GPU_SCAN=self.cuda.get()
        online = self.online.get()
        paths = tuple(self.sources)
        def emit(kind, value):
            self.events.put((kind, value))
        def work():
            return scanner.run(paths,pending,self.temporary.name,online,split,emit)
        def finished(failures):
            if failures:
                self.status.set(f'匹配结束 · 有 {len(failures)} 条读取异常，已保留其他结果。')
                messagebox.showwarning('部分素材处理失败','\n\n'.join(failures[:4]),parent=self.root)
            else:
                self.status.set('匹配结束 · 点击候选切换正片。橙色行请核对边界，查看详情可查空档。'
                                if online else '离线匹配结束 · 橙色行请核对边界。新帖子需勾选允许联网。')
        self.background(work,finished)

    def help_keys(self):
        messagebox.showinfo('剪辑与对照','空格   静音播放 / 暂停    ·    双击画面放大\n← / → 或画面滚轮   逐帧查看\nA / D   跳到前后疑似切镜或窗口边缘\nI / O   设起点 / 终点（终点帧不导出）\nCtrl+Z   撤销当前候选的按钮调整\nEnter   确认加入队列    ·    Ctrl+E   批量导出\n\n先点预览画面离开输入框。长片段曲线显示滑块附近的 36 秒。',parent=self.root)

    def shortcut(self,e,k):
        if self.busy or e.widget.winfo_toplevel()!=self.root: return
        if e.widget.winfo_class() in ('TEntry','TCombobox') and k!='Control-e': return
        if k=='space' and e.widget.winfo_class() in ('TButton','TCheckbutton'): return
        c=self.comparison
        {'space':c.toggle,'Left':lambda:c.advance(-1),'Right':lambda:c.advance(1),
         'a':lambda:c.jump(-1),'d':lambda:c.jump(1),'i':lambda:self.mark(False),
         'o':lambda:self.mark(True),'Return':self.confirm,'Control-e':self.batch,'Control-z':self.undo}[k]()
        return 'break'

    def edit_key(self):
        return self.selected,self.matches.selection(),self.source.get()

    def push(self):
        self.undos.setdefault(self.edit_key(),[]).append((self.start.get(),self.end.get()))

    def undo(self):
        stack=self.undos.get(self.edit_key())
        if stack:
            self.comparison.pause()
            a,b=stack.pop()
            self.start.set(a)
            self.end.set(b)
            self.status.set('已撤销本次调整。')
        else: self.status.set('当前候选暂无可撤销的按钮调整。')

    def mark(self,ending):
        c=self.comparison
        if not c.section: return
        c.pause()
        s=c.section
        t=c.actual if c.actual is not None else s.positions(c.scrub.get()/100)[1]
        def apply(value):
            if c.section is not s: return
            self.push()
            (self.end if ending else self.start).set(match.seconds(value))
            c.scrub.set(100 if ending else 0)
        def work():
            duration=match.duration_of(s.source)
            value=match.snap(s.source,t,duration)
            match.cut_bounds(s.source,s.start if ending else value,value if ending else s.end,duration)
            return value
        self.background(work,apply)

    def snap_scene(self):
        try:
            path=self.source_path()
            a,b=self.selected_range()
        except (OSError,ValueError) as exc:
            self.error(exc)
            return
        self.comparison.pause()
        key=self.edit_key(),self.start.get(),self.end.get()
        def work():
            left,right=editor.boundary(path,a),editor.boundary(path,b)
            return a if left is None else left,b if right is None else right
        def apply(pair):
            if key!=(self.edit_key(),self.start.get(),self.end.get()): return
            x,y=pair
            if y<=x or (abs(a-x)<.001 and abs(b-y)<.001):
                self.status.set('起止点附近 1 秒内未找到可调整的切镜。')
                return
            self.push()
            self.start.set(match.seconds(x))
            self.end.set(match.seconds(y))
            self.status.set(f'已吸附到附近切镜 · 起点 {x-a:+.3f} 秒，终点 {y-b:+.3f} 秒 · Ctrl+Z 撤销')
        self.background(work,apply)

    def step(self, ending, direction):
        try:
            source = self.source_path()
            start, end = self.selected_range()
        except (OSError, ValueError) as exc:
            self.error(exc)
            return
        key = self.selected, self.matches.selection(), self.source.get(), self.start.get(), self.end.get()

        def apply(value):
            if key != (self.selected, self.matches.selection(), self.source.get(), self.start.get(), self.end.get()):
                return
            self.push()
            (self.end if ending else self.start).set(match.seconds(value))
            self.comparison.scrub.set(100 if ending else 0)
            self.status.set('已移动一帧 · 预览显示截取范围内的画面。')

        def move():
            value = match.step_boundary(source, end if ending else start, direction, ending)
            match.cut_bounds(source, start if ending else value, value if ending else end, match.duration_of(source))
            return value
        self.background(move, apply)

    def current_cut(self):
        source = self.source_path()
        start, end = self.selected_range()
        work = match.file_part(self.work.get())
        artist = match.file_part(self.artist.get())
        output = Path(self.output.get().strip().strip('"'))
        if not output.is_absolute():
            raise ValueError('请填写导出文件夹的完整路径。')
        episode = source.stem if len(self.sources)>1 else ''
        if len(episode)>40:
            episode=f'{self.sources.index(source)+1:02d} · {episode[:13]}…{episode[-19:]}'
        job=self.jobs.get(self.selected)
        return match.Cut(source, match.fingerprint(source), start, end, work, artist, output, self.audio.get(),episode,
                         studio.MODES[self.profile.get()],job.value if job else '', ' '.join(job.tags) if job else '')

    def export(self):
        try:
            cut = self.current_cut()
        except (OSError, ValueError) as exc:
            self.error(exc)
            return
        if not self.check_repeat(cut):
            return
        def saved(path):
            self.save_record(cut,path)
            if cut in self.queue:
                self.queue.remove(cut)
                self.refresh_queue()
            self.status.set(f'已导出 · {path}')
            messagebox.showinfo('已导出', str(path), parent=self.root)
        self.status.set('正在从本地正片导出…')
        self.background(cut.save, saved)

    def refresh_queue(self):
        self.queue_label.set(f'已确认  {len(self.queue)}')

    def confirm(self):
        try:
            cut = self.current_cut()
            if cut in self.queue:
                self.status.set('该范围已在队列中。点击「已确认」可检查或移除。')
                return
            if not self.check_repeat(cut):
                return
            self.queue.append(cut)
            self.refresh_queue()
            self.status.set(f'已加入第 {len(self.queue)} 条 · 时间与署名已锁定，修改后请移除旧项再加入。')
        except (OSError, ValueError) as exc:
            self.error(exc)

    def check_repeat(self,cut):
        if existing:=pr.previous(cut,self.history) or studio.repeated(cut):
            return messagebox.askyesno('已导出相同范围',f'本地素材库或项目中已导出过这个范围，仍要继续吗？\n{existing}',parent=self.root)
        if any(pr.same_video(cut,old) and cut!=old for old in self.queue):
            return messagebox.askyesno('范围重复','队列里已有相同正片和时间范围，但署名或导出设置不同。继续吗？',parent=self.root)
        return True

    def review(self, history=False):
        window = tk.Toplevel(self.root)
        window.title('项目导出记录' if history else '已确认的本地片段 · 保存项目后可恢复')
        records=[c for c,_ in self.history] if history else self.queue
        window.transient(self.root)
        window.geometry('925x415')
        window.rowconfigure(0, weight=1)
        window.columnconfigure(0, weight=1)
        listing = self.tree(window, 0, [('ref', '正片', 220), ('work', '作品', 155), ('artist', '原画师', 135),
                                        ('start', '开始', 150), ('end', '结束', 150), ('audio', '音轨', 65)], 10)
        listing.configure(selectmode='extended')
        info = tk.StringVar(value='选择记录查看文件路径。' if history else '选中查看路径，多选可移除。')
        def draw():
            listing.delete(*listing.get_children())
            for i, cut in enumerate(records):
                listing.insert('', 'end', iid=str(i), values=(cut.source.name, cut.work, cut.artist,
                    match.seconds(cut.start), match.seconds(cut.end), '保留' if cut.audio else '无'))
        def detail(_):
            if listing.selection():
                idx=int(listing.selection()[0])
                if history:
                    path=self.history[idx][1]
                    info.set(('文件已移动 · ' if not path.is_file() else '')+str(path))
                    return
                c = self.queue[idx]
                info.set(f'{c.mode}  ·  {c.source}  →  {c.output / c.work / c.artist}')
        def remove():
            for i in sorted(map(int, listing.selection()), reverse=True):
                self.queue.pop(i)
            draw()
            self.refresh_queue()
            info.set(f'剩余 {len(self.queue)} 条')
        draw()
        listing.bind('<<TreeviewSelect>>', detail)
        ttk.Label(window, textvariable=info, wraplength=880).grid(row=1, column=0, sticky='ew', pady=5)
        if not history:
            ttk.Button(window, text='移除选中项', command=remove).grid(row=2, column=0, sticky='w', padx=8, pady=7)
        ttk.Button(window, text='返回', command=window.destroy).grid(row=2, column=0, sticky='e', padx=8)
        window.grab_set()

    def batch(self):
        cuts = tuple(self.queue)
        if not cuts:
            self.status.set('请先核对每条范围并点击「确认加入队列」。')
            return
        if all(not c.source.is_file() for c in cuts):
            self.error(ValueError('队列中的正片文件均缺失，请检查原来的路径。'))
            return
        if not messagebox.askokcancel('批量导出', f'从本地正片导出 {len(cuts)} 条？不会访问网站。\n成功项自动移出，失败和未完成项保留。', parent=self.root):
            return
        def work():
            failed = []
            for number, cut in enumerate(cuts, 1):
                match.checkpoint()
                self.events.put(('status', f'本地导出 {number}/{len(cuts)} · {cut.work} · {match.seconds(cut.start)}'))
                try:
                    path = cut.save()
                    self.events.put(('saved', (cut, path)))
                except (ValueError, OSError) as exc:
                    failed.append(f'第 {number} 条 · {exc}')
            return failed
        def done(failed):
            self.status.set(f'本地导出结束 · 成功 {len(cuts)-len(failed)} 条，剩余 {len(failed)} 条。')
            if failed:
                messagebox.showwarning('未完成项保留在队列中', '\n'.join(failed[:5]), parent=self.root)
        self.background(work, done)

    def cancel(self):
        if self.busy and self.task:
            self.task.cancel()
            self.stop.state(['disabled'])
            self.status.set('正在取消 · 网络读取可能需等待超时，已完成的结果保留。')

    def open_output(self):
        folder = Path(self.output.get().strip().strip('"'))
        if not folder.is_absolute() or not folder.is_dir():
            self.error(ValueError('导出文件夹尚不存在。首次导出时会自动创建。'))
            return
        try:
            os.startfile(folder)
        except OSError as exc:
            self.error(exc)

    def background(self, task, done):
        if self.busy:
            return
        self.task = match.Task()
        self.set_busy(True)

        def run():
            try:
                with match.running(self.task):
                    result = task()
                self.events.put(('done', (done, result)))
            except match.Cancelled:
                self.events.put(('cancelled', None))
            except Exception as exc:
                self.events.put(('error', exc))

        Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'status':
                    self.status.set(value)
                elif kind=='thumb':
                    fn,raw=value
                    fn(raw)
                elif kind=='seek':
                    self.comparison.seek_result(*value)
                elif kind == 'skipped':
                    key,reason=value
                    self.update_row(key,reason)
                elif kind == 'media':
                    key,local,identity,digest,metadata=value
                    job=self.jobs[key]
                    invalidated=job.digest and job.digest!=digest
                    if invalidated:
                        job.reset()
                    job.local,job.local_stamp,job.digest=local,identity,digest
                    if metadata:
                        job.tags,job.artists,job.presumed=metadata['tags'],metadata['artists'],metadata['presumed']
                    if key==self.selected:
                        if invalidated:
                            self.show_job()
                        else:
                            self.credit_display(job)
                elif kind == 'saved':
                    cut, path = value
                    self.save_record(cut,path)
                    self.queue.remove(cut)
                    self.refresh_queue()
                elif kind == 'match':
                    key,job,state=value
                    self.undos={k:v for k,v in self.undos.items() if k[0]!=key}
                    job.artist=self.jobs[key].artist
                    self.jobs[key]=job
                    self.update_row(key,state)
                    if self.selected == key:
                        self.show_job()
                elif kind in {'preview_frame', 'preview_strip'}:
                    self.comparison.receive(kind, value)
                else:
                    self.set_busy(False)
                    if kind == 'cancelled':
                        self.status.set('任务已取消 · 已完成的结果保留，可继续匹配或导出剩余项。')
                    elif kind == 'done':
                        callback, result = value
                        callback(result)
                        if self.destroyed:
                            return
                    else:
                        self.error(value)
        except Empty:
            pass
        self.root.after(30, self.poll)

    def set_busy(self, busy):
        self.busy = busy
        self.stop.state(['!disabled'] if busy else ['disabled'])
        self.source_box.state(['disabled'] if busy else ['!disabled','readonly'])
        for action in self.actions:
            action.state(['disabled'] if busy else ['!disabled'])

    def error(self, exc):
        self.status.set('操作未完成。')
        messagebox.showerror('操作未完成', str(exc), parent=self.root)

    def close(self):
        if self.busy:
            self.cancel()
            return
        if not self.comparison.closed and not self.can_leave(self.finish_close):
            return
        self.finish_close()

    def finish_close(self):
        self.comparison.pause()
        self.comparison.closed = True
        if self.comparison.frame_busy or self.comparison.strip_busy or self.comparison.seeking:
            self.root.after(50, self.finish_close)
            return
        try: self.backup.unlink(missing_ok=True)
        except OSError: pass
        self.temporary.cleanup()
        self.destroyed=True
        self.root.destroy()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--check-runtime':
        root = tk.Tk()
        root.withdraw()
        App(root).close()
        result = match.run('-version', '-v', 'quiet')
        if result.returncode:
            match.fail(result, '无法启动 FFmpeg。')
        Path(sys.argv[2]).write_bytes(result.stdout)
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
