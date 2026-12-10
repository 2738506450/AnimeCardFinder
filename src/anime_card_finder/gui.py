from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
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

from . import match


VIDEO_TYPES = [('视频文件', '*.mkv *.mp4 *.webm *.mov *.avi *.ts *.m2ts *.m4v *.gif'), ('所有文件', '*.*')]


@dataclass
class Reference:
    value: str
    local: Path | None = None
    duration: float = 0
    source: Path | None = None
    candidates: list = field(default_factory=list)
    state: str = '等待匹配'

    @property
    def name(self):
        return self.value if self.value.startswith(('http://', 'https://')) else Path(self.value).name


@dataclass(frozen=True)
class ComparisonRange:
    reference: Path
    source: Path
    ref_start: float
    ref_end: float
    start: float
    end: float

    def positions(self, fraction, exact=False):
        ref_span, source_span = self.ref_end - self.ref_start, self.end - self.start
        if exact:
            # Seek just inside the last displayed frame for the rightmost point.
            fraction = min(fraction, 1 - min(.5, .05 / min(ref_span, source_span)))
        return self.ref_start + ref_span * fraction, self.start + source_span * fraction


class SynchronizedPreview:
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
        ttk.Label(parent, text='画面对照', style='Heading.TLabel').grid(row=0, column=0, columnspan=2, sticky='w')
        for column, label in enumerate(('参考', '高清正片')):
            ttk.Label(parent, text=label).grid(row=1, column=column, sticky='w', padx=3, pady=(6, 3))
            canvas = tk.Canvas(parent, width=match.PREVIEW_WIDTH, height=match.PREVIEW_HEIGHT,
                               bg='#14243a', highlightthickness=0)
            canvas.grid(row=2, column=column, padx=3, sticky='w')
            self.canvases.append(canvas)
            timecode = tk.StringVar(master=parent)
            ttk.Label(parent, textvariable=timecode).grid(row=4, column=column, padx=3, sticky='w')
            self.times.append(timecode)
        self.slider = ttk.Scale(parent, from_=0, to=100, variable=self.scrub)
        self.slider.grid(row=3, column=0, columnspan=2, sticky='ew', padx=3, pady=(8, 5))
        self.slider.state(['disabled'])
        self.slider.bind('<ButtonPress-1>', self.begin_drag)
        self.slider.bind('<ButtonRelease-1>', self.end_drag)
        self.scrub.trace_add('write', self.move)
        ttk.Label(parent, textvariable=self.note).grid(row=5, column=0, columnspan=2, padx=3, pady=(6, 0), sticky='w')

    def set_range(self, section):
        if self.closed or self.section == section:
            return
        self.section = section
        self.strip = self.wanted = None
        self.images = []
        for canvas, timecode in zip(self.canvases, self.times):
            canvas.delete('all')
            timecode.set('')
        self.slider.state(['!disabled'] if section else ['disabled'])
        if section:
            self.move()
            self.start_strip()
        else:
            self.note.set('选中候选后，拖动滑块对照画面。')

    def begin_drag(self, _event):
        self.dragging = True

    def end_drag(self, _event):
        self.dragging = False
        self.parent.after_idle(self.move)

    def move(self, *_):
        if self.closed or self.section is None:
            return
        fraction = min(1.0, max(0.0, self.scrub.get() / 100))
        if self.dragging and self.strip is not None:
            self.wanted = None
            count, pixels = self.strip
            index = min(count - 1, round(count * fraction))
            size = match.PREVIEW_WIDTH * match.PREVIEW_HEIGHT * 3
            header = f'P6\n{match.PREVIEW_WIDTH} {match.PREVIEW_HEIGHT}\n255\n'.encode('ascii')
            pictures = tuple(header + strip[index * size:(index + 1) * size] for strip in pixels)
            self.show(pictures, self.section.positions(index / count), 'PPM')
            return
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
        ref_time, source_time = section.positions(fraction, exact=True)
        self.frame_busy = True
        self.load_pair('preview_frame', request, partial(match.still, section.reference, ref_time),
                       partial(match.still, section.source, source_time))

    def start_strip(self):
        section = self.section
        if self.closed or self.strip_busy or section is None or section is self.strip_requested:
            return
        span = max(section.ref_end - section.ref_start, section.end - section.start)
        if span > 36:
            return
        count = max(3, min(144, math.ceil(span * 12)))
        self.strip_busy = True
        self.strip_requested = section
        self.load_pair('preview_strip', (section, count),
                       partial(match.preview_strip, section.reference, section.ref_start, section.ref_end, count),
                       partial(match.preview_strip, section.source, section.start, section.end, count))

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
                if self.dragging:
                    self.move()
            self.start_strip()
            return
        self.frame_busy = False
        if active and (self.wanted is None or self.dragging) and not (self.dragging and self.strip is not None):
            if isinstance(data, Exception):
                self.note.set('这个位置无法预览，请移动滑块或调整范围。')
            else:
                self.show(data, section.positions(value, exact=True), 'PNG')
        if self.wanted is not None and self.timer is None:
            self.start_frame()

    def show(self, pictures, positions, image_format):
        self.images = [tk.PhotoImage(master=self.parent, data=base64.b64encode(pic) if image_format == 'PNG' else pic,
                                     format=image_format) for pic in pictures]
        for canvas, image, timecode, position in zip(self.canvases, self.images, self.times, positions):
            canvas.delete('all')
            canvas.create_image(0, 0, image=image, anchor='nw')
            timecode.set(match.seconds(position))
        self.note.set('拖动滑块同步对照，松手后定位当前帧。')


class App:
    def __init__(self, root):
        self.root = root
        root.title('动画原画卡提取器')
        root.geometry('1090x760')
        root.minsize(1010, 725)
        root.configure(bg='#edf2f7')
        self.style()
        self.events = Queue()
        self.jobs = {}
        self.busy = False
        self.temporary = tempfile.TemporaryDirectory(prefix='AnimeCardFinder-')
        self.actions = []
        self.source = tk.StringVar()
        self.source_duration = tk.StringVar()
        self.source.trace_add('write', lambda *_: self.source_duration.set(''))
        self.work = tk.StringVar()
        self.artist = tk.StringVar()
        self.output = tk.StringVar(value=str(match.DEFAULT_OUTPUT))
        self.audio = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='选择高清正片后，添加至少一条参考。')
        self.start = tk.StringVar()
        self.end = tk.StringVar()
        self.selected = None
        self.range_update = None
        self.build()
        for variable in (self.source, self.start, self.end):
            variable.trace_add('write', self.schedule_comparison)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(30, self.poll)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10), foreground='#243449')
        style.configure('Shell.TFrame', background='#edf2f7')
        style.configure('Panel.TFrame', background='#ffffff')
        style.configure('TLabel', background='#ffffff')
        style.configure('TCheckbutton', background='#ffffff')
        style.configure('Title.TLabel', background='#edf2f7', foreground='#12263d',
                        font=('Microsoft YaHei UI', 23, 'bold'))
        style.configure('Heading.TLabel', foreground='#12263d', font=('Microsoft YaHei UI', 12, 'bold'))
        style.configure('Status.TLabel', background='#edf2f7', foreground='#294663')
        style.configure('TButton', padding=(9, 5), background='#edf2f7', bordercolor='#c9d5e2')
        style.configure('Primary.TButton', background='#165d91', foreground='#ffffff', bordercolor='#165d91')
        style.map('Primary.TButton', background=[('disabled', '#d3dce6'), ('active', '#0d4977')],
                  foreground=[('disabled', '#45576a')])
        style.configure('Treeview', rowheight=27, background='#f9fbfd', fieldbackground='#f9fbfd')
        style.configure('Treeview.Heading', background='#e6edf5', padding=4)
        style.map('Treeview', background=[('selected', '#235f91')], foreground=[('selected', '#ffffff')])

    def button(self, parent, title, command, primary=False):
        widget = ttk.Button(parent, text=title, command=command, style='Primary.TButton' if primary else 'TButton')
        self.actions.append(widget)
        return widget

    def build(self):
        main = ttk.Frame(self.root, padding=(21, 13, 21, 13), style='Shell.TFrame')
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1, uniform='panels')
        main.columnconfigure(1, weight=1, uniform='panels')
        main.rowconfigure(2, weight=1)
        ttk.Label(main, text='动画原画卡提取器', style='Title.TLabel').grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 9))

        project = ttk.Frame(main, padding=13, style='Panel.TFrame')
        project.grid(row=1, column=0, sticky='nsew', padx=(0, 6), pady=(0, 9))
        project.columnconfigure(1, weight=1)
        ttk.Label(project, text='正片与导出设置', style='Heading.TLabel').grid(row=0, column=0, columnspan=3, sticky='w')
        self.entry(project, 1, '高清正片', self.source, '选择文件', self.pick_source)
        self.entry(project, 2, '作品名', self.work)
        self.entry(project, 3, '原画师', self.artist)
        self.entry(project, 4, '导出到', self.output, '选择文件夹', self.pick_output)
        ttk.Checkbutton(project, variable=self.audio, text='保留第一条音轨').grid(row=5, column=1, sticky='w', pady=(3, 0))
        ttk.Label(project, textvariable=self.source_duration).grid(row=5, column=2, sticky='e', pady=(3, 0))

        refs = ttk.Frame(main, padding=13, style='Panel.TFrame')
        refs.grid(row=1, column=1, sticky='nsew', padx=(6, 0), pady=(0, 9))
        refs.columnconfigure(0, weight=1)
        refs.rowconfigure(2, weight=1)
        ttk.Label(refs, text=f'参考片段（每条最长 {match.REFERENCE_MAX_SECONDS // 60} 分钟）',
                  style='Heading.TLabel').grid(row=0, column=0, sticky='w')
        tools = ttk.Frame(refs, style='Panel.TFrame')
        tools.grid(row=1, column=0, sticky='ew', pady=(6, 5))
        self.button(tools, '添加本地视频', self.pick_references).pack(side='left', padx=(0, 5))
        self.button(tools, '添加帖子链接', self.add_url).pack(side='left', padx=(0, 5))
        self.button(tools, '移除', self.remove).pack(side='left')
        self.button(tools, '匹配全部', self.scan, True).pack(side='right')
        self.refs = self.tree(refs, 2, [('ref', '文件或链接', 290), ('state', '状态', 108)], 4)
        self.refs.bind('<<TreeviewSelect>>', self.show_job)

        results = ttk.Frame(main, padding=13, style='Panel.TFrame')
        results.grid(row=2, column=0, sticky='nsew', padx=(0, 6))
        results.columnconfigure(0, weight=1)
        ttk.Label(results, text='正片候选与截取范围', style='Heading.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 7))
        self.matches = self.tree(results, 1, [('start', '开始', 130), ('end', '结束', 130),
                                             ('ref', '参考内范围', 115), ('score', '相似度', 62)], 4)
        self.matches.bind('<<TreeviewSelect>>', self.choose_candidate)
        ranges = ttk.Frame(results, style='Panel.TFrame')
        ranges.grid(row=2, column=0, sticky='ew', pady=(9, 5))
        ranges.columnconfigure((1, 3), weight=1)
        ttk.Label(ranges, text='开始').grid(row=0, column=0, padx=(0, 5))
        ttk.Entry(ranges, textvariable=self.start, width=13).grid(row=0, column=1, sticky='ew')
        ttk.Label(ranges, text='结束').grid(row=0, column=2, padx=(10, 5))
        ttk.Entry(ranges, textvariable=self.end, width=13).grid(row=0, column=3, sticky='ew')
        controls = ttk.Frame(results, style='Panel.TFrame')
        controls.grid(row=3, column=0, sticky='ew', pady=(7, 0))
        self.button(controls, '打开导出文件夹', self.open_output).pack(side='left')
        self.button(controls, '导出当前范围', self.export, True).pack(side='right')

        preview = ttk.Frame(main, padding=13, style='Panel.TFrame')
        preview.grid(row=2, column=1, sticky='nsew', padx=(6, 0))
        self.comparison = SynchronizedPreview(preview, self.events)
        ttk.Label(main, textvariable=self.status, style='Status.TLabel', wraplength=890).grid(
            row=3, column=0, columnspan=2, sticky='w', pady=(8, 0))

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
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        return tree

    def pick_source(self):
        if path := filedialog.askopenfilename(filetypes=VIDEO_TYPES):
            self.source.set(path)
            if not self.work.get().strip():
                self.work.set(Path(path).stem)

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
                match.check_url(url.strip())
            except ValueError as exc:
                messagebox.showerror('链接无效', str(exc), parent=self.root)
                return
            self.add_reference(url.strip())

    def add_reference(self, value):
        for key, job in self.jobs.items():
            if job.value == value:
                self.refs.selection_set(key)
                return
        job = Reference(value)
        key = self.refs.insert('', 'end', values=(job.name, job.state))
        self.jobs[key] = job
        self.refs.selection_set(key)

    def remove(self):
        if selected := self.refs.selection():
            key = selected[0]
            self.refs.delete(key)
            self.jobs.pop(key)
            self.show_job()

    def show_job(self, _event=None):
        selected = self.refs.selection()
        self.selected = selected[0] if selected else None
        job = self.jobs.get(self.selected)
        self.matches.delete(*self.matches.get_children())
        self.start.set('')
        self.end.set('')
        if job is None:
            return
        for idx, result in enumerate(job.candidates):
            section = '' if result.ref_start is None else (
                f'{match.seconds(result.ref_start)[3:-2]}–{match.seconds(result.ref_end)[3:-2]}')
            self.matches.insert('', 'end', iid=str(idx), values=(match.seconds(result.start), match.seconds(result.end),
                                                                 section, f'{max(0, result.score):.0%}'))
        if job.candidates and (job.state == '相似度高' or job.state.startswith('分段匹配')):
            self.matches.selection_set('0')
            self.choose_candidate()

    def choose_candidate(self, _event=None):
        job = self.jobs.get(self.selected)
        if job and (selected := self.matches.selection()):
            result = job.candidates[int(selected[0])]
            for field, position in ((self.start, result.start), (self.end, result.end)):
                timecode = match.seconds(position)
                if field.get() != timecode:
                    field.set(timecode)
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
        if bound and bound.source and self.source_path() != bound.source:
            raise ValueError('正片文件已更换，请重新匹配。')
        return start, end

    def scan(self):
        try:
            source = self.source_path()
            if not self.jobs:
                raise ValueError('请添加至少一条参考视频。')
        except ValueError as exc:
            self.error(exc)
            return

        def work():
            search = match.SourceSearch(source)
            self.events.put(('source_duration', (source, search.info.duration)))
            failures = []
            for key, job in self.jobs.items():
                self.events.put(('status', f'正在处理 {job.name}'))
                try:
                    local = job.local or match.reference_file(job.value, self.temporary.name)
                    duration = match.media_info(local).duration
                    candidates = search.locate(local, say=lambda msg: self.events.put(('status', msg)))
                    state = match.confidence(candidates) if candidates else '未找到'
                    self.events.put(('match', (key, local, duration, source, candidates, state)))
                except (ValueError, OSError) as exc:
                    self.events.put(('match', (key, None, 0, source, [], '读取失败')))
                    failures.append(f'{job.name}\n{exc}')
            return failures

        def finished(failures):
            if failures:
                self.status.set(f'匹配结束，{len(failures)} 条参考处理失败。')
                details = '\n\n'.join(failures[:3])
                if len(failures) > 3:
                    details += f'\n\n另有 {len(failures) - 3} 条失败。'
                messagebox.showwarning('部分参考处理失败', details, parent=self.root)
            else:
                self.status.set('匹配结束。选择参考与候选，核对画面或调整范围后导出。')

        self.background(work, finished)

    def export(self):
        try:
            source = self.source_path()
            start, end = self.selected_range()
            work = match.file_part(self.work.get())
            artist = match.file_part(self.artist.get())
            output = self.output.get().strip().strip('"')
            if not output or not Path(output).is_absolute():
                raise ValueError('请填写导出文件夹的完整路径。')
            audio = self.audio.get()
        except (OSError, ValueError) as exc:
            self.error(exc)
            return

        def saved(path):
            self.status.set(f'已导出 · {path}')
            messagebox.showinfo('已导出', str(path), parent=self.root)

        self.status.set('正在从高清正片导出 MP4…')
        self.background(lambda: match.export(source, start, end, work, artist, output, audio), saved)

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
        self.set_busy(True)

        def run():
            try:
                self.events.put(('done', (done, task())))
            except Exception as exc:
                self.events.put(('error', exc))

        Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'status':
                    self.status.set(value)
                elif kind == 'source_duration':
                    path, duration = value
                    try:
                        if self.source_path() == path:
                            self.source_duration.set(f'正片 {match.seconds(duration).split(".")[0]}')
                    except (OSError, ValueError):
                        pass
                elif kind == 'match':
                    key, local, duration, source, candidates, state = value
                    job = self.jobs[key]
                    job.local, job.duration, job.source = local, duration, source
                    job.candidates, job.state = candidates, state
                    self.refs.item(key, values=(job.name, state))
                    if self.selected == key:
                        self.show_job()
                elif kind in {'preview_frame', 'preview_strip'}:
                    self.comparison.receive(kind, value)
                else:
                    self.set_busy(False)
                    if kind == 'done':
                        callback, result = value
                        callback(result)
                    else:
                        self.error(value)
        except Empty:
            pass
        self.root.after(30, self.poll)

    def set_busy(self, busy):
        self.busy = busy
        for action in self.actions:
            action.state(['disabled'] if busy else ['!disabled'])

    def error(self, exc):
        self.status.set('操作未完成。')
        messagebox.showerror('操作未完成', str(exc), parent=self.root)

    def close(self):
        if self.busy:
            self.status.set('当前正在处理视频，完成后可关闭窗口。')
            return
        self.comparison.closed = True
        if self.comparison.frame_busy or self.comparison.strip_busy:
            self.root.after(50, self.close)
            return
        self.temporary.cleanup()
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
