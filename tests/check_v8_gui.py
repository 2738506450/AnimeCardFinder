"""Offline workflow test with a real Tk event loop, two episodes and a mocked post."""
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import json, tempfile, time, tkinter as tk, numpy as np
from anime_card_finder import gui, match, project
from test_season import make_video, drawings


def wait():
    end=time.monotonic()+50
    root.update()
    while app.busy or app.comparison.frame_busy or app.comparison.strip_busy or app.comparison.timer is not None:
        root.update()
        time.sleep(.015)
        assert time.monotonic()<end,app.status.get()
    root.update()
    assert not failures,failures
    assert not popups,popups


def response(raw):
    f=BytesIO(raw)
    f.headers={}
    return f


def dismiss():
    root.update()
    for child in root.winfo_children():
        if isinstance(child,tk.Toplevel): child.destroy()


with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
    folder=Path(folder)
    eps=folder/'新番'
    eps.mkdir()
    first,second=drawings(22,24),drawings(44,30)
    p1=make_video(eps/'第2集.mp4',first)
    p2=make_video(eps/'第10集.mp4',second)
    a=make_video(folder/'跨集.mp4',np.concatenate((second[4:24],first[36:68])))
    b=make_video(folder/'单集.mp4',second[20:60])
    root=tk.Tk()
    root.withdraw()
    failures=[]
    popups=[]
    root.report_callback_exception=lambda *args:failures.append(args)
    app=gui.App(root)
    for fn in ['askokcancel','askyesno','showinfo']:
        stack.enter_context(patch.object(gui.messagebox,fn,return_value=True))
    stack.enter_context(patch.object(gui.messagebox,'askyesnocancel',return_value=False))
    for fn in ['showerror','showwarning']:
        stack.enter_context(patch.object(gui.messagebox,fn,side_effect=lambda *a,**k:popups.append(a)))
    stack.enter_context(patch.object(gui.filedialog,'askdirectory',return_value=str(eps)))
    target=folder/'新番.acf.json'
    stack.enter_context(patch.object(gui.filedialog,'asksaveasfilename',return_value=str(target)))
    stack.enter_context(patch.object(gui.filedialog,'askopenfilename',return_value=str(target)))
    data=dict(posts=[dict(id=42,tags='alice animated',author='uploader',file_url='https://www.sakugabooru.com/data/b.mp4')],
               tags=dict(alice='artist',animated='general'))
    net=stack.enter_context(patch.object(match,'open_public',side_effect=[
        response(json.dumps(data).encode()),response(b.read_bytes())]))
    app.pick_folder()
    assert app.sources==[p1,p2],app.sources
    app.output.set(str(folder))
    app.add_reference(str(a))
    app.add_reference('https://www.sakugabooru.com/post/show/42')
    app.add_reference('https://sakugabooru.com/post/show/42/test#vid')
    wait()
    keys=list(app.jobs)
    assert len(keys)==2
    app.online.set(True)
    app.scan()
    wait()
    assert net.call_count==2,net.call_count
    assert app.artist.get()=='' and list(app.artist_box.cget('values'))==['alice']
    assert app.source_path()==p2, app.source.get()
    app.artist_box.current(0)
    app.start.set('5.250')
    app.confirm()
    app.refs.selection_set(keys[0])
    wait()
    assert app.artist.get()==''
    assert app.source_path()==p2
    app.matches.selection_set('1')
    wait()
    assert app.source_path()==p1 and app.comparison.section.source==p1
    app.artist.set('作者乙')
    app.confirm()
    assert [c.source for c in app.queue]==[p2,p1]
    assert [c.artist for c in app.queue]==['alice','作者乙']
    app.details()
    dismiss()
    app.pick_artist()
    dismiss()
    app.save_project()
    wait()
    assert target.is_file()
    assert project.Archive.load(target).queue==app.queue
    app.jobs[keys[-1]].local.unlink()
    app.work.set('changed')
    app.open_project()
    wait()
    assert app.work.get()=='新番' and not app.online.get()
    assert app.source_path()==p1 and app.artist.get()=='作者乙'
    assert len(app.queue)==2
    app.refs.selection_set(list(app.jobs)[1])
    wait()
    assert app.start.get()=='5.250' and app.artist.get()=='alice'
    assert app.comparison.section.source==p2
    assert app.comparison.section.reference.parent.name.endswith('.media')
    app.scan()
    wait()
    assert net.call_count==2
    app.batch()
    wait()
    assert not app.queue and len(app.history)==2
    for cut,path in app.history:
        assert cut.episode in path.name and path.is_file()
    app.review(True)
    dismiss()
    app.save_project()
    wait()
    app.open_project()
    wait()
    assert len(app.history)==2 and not app.queue
    with patch.object(gui.messagebox,'askyesno',return_value=False):
        app.confirm()
        assert not app.queue
    assert net.call_count==2
    assert not failures and not popups
    print('V8 GUI OK',root.winfo_reqwidth(),root.winfo_reqheight(),[p.name for _,p in app.history])
    app.new_project()
    wait()
    assert not app.sources and not app.jobs and not app.history and not app.queue
    assert not app.source.get() and not app.artist.get()
    app.close()
