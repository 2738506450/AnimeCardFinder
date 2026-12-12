import tempfile, tkinter as tk
import time
from pathlib import Path
from unittest.mock import patch
from anime_card_finder import gui,studio,match,project
from test_season import drawings,make_video

with tempfile.TemporaryDirectory() as d,patch.object(studio,'HOME',Path(d)/'home'):
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args: errors.append(args)
    app=gui.App(root)
    p=make_video(Path(d)/'ep.mp4',drawings(1,4))
    app.set_sources([p])
    app.work.set('test')
    app.artist.set('artist')
    app.output.set(d)
    app.start.set('.25')
    app.end.set('2.25')
    app.profile.set('无损 FFV1')
    app.confirm()
    app.backup_project()
    assert project.Archive.load(app.backup).queue==app.queue
    assert app.queue[0].mode=='ffv1'
    app.queue.clear()
    with patch.object(gui.messagebox,'askyesnocancel',return_value=False),patch.object(gui.filedialog,'askopenfilename',return_value=str(app.backup)):
        app.recover()
        start=time.monotonic()
        while app.busy:
            root.update()
            time.sleep(.02)
            assert time.monotonic()-start<10,errors
    assert len(app.queue)==1
    cut=app.queue[0]
    app.save_record(cut,cut.save())
    assert studio.repeated(cut)
    app.browse()
    root.update()
    def walk(w):
        yield w
        for child in w.winfo_children(): yield from walk(child)
    w=next(w for w in root.winfo_children() if isinstance(w,tk.Toplevel))
    tree=next(t for t in walk(w) if t.winfo_class()=='Treeview')
    tree.selection_set('0')
    for _ in range(60):
        root.update()
        time.sleep(.025)
    assert any(hasattr(t,'pic') for t in walk(w)),errors
    w.destroy()
    app.cache_manager()
    root.update()
    assert not errors,errors
    app.finish_close()
    print('Studio UI OK')
