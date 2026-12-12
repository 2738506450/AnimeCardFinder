import time, tkinter as tk, tempfile
from pathlib import Path
from anime_card_finder import gui,match as m
from test_season import make_video,drawings
from unittest.mock import patch
import numpy as np

with tempfile.TemporaryDirectory() as d,patch.object(gui.messagebox,'showerror',side_effect=AssertionError('popup')):
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    app=gui.App(root)
    c=app.comparison
    raw=np.repeat(drawings(111,1),8,axis=0)
    src=make_video(Path(d)/'ep.mp4',raw)
    app.set_sources([src])
    app.add_reference(str(src))
    root.update()
    j=app.jobs[app.selected]
    j.local=src
    j.duration=8
    app.start.set('1.85')
    app.end.set('6.11')
    def wait(condition):
        stop=time.monotonic()+20
        while not condition():
            root.update()
            assert not errors,errors
            assert time.monotonic()<stop,(app.status.get(),c.note.get())
            time.sleep(.01)
        root.update()
    wait(lambda:c.strip and c.actual is not None)
    assert c.thumbs
    app.snap_scene()
    wait(lambda:not app.busy)
    assert m.parse_time(app.start.get())==2 and m.parse_time(app.end.get())==6,(app.start.get(),app.end.get())
    app.undo()
    root.update()
    assert app.start.get()=='1.85'
    c.scrub.set(0)
    c.speed.set('2×')
    c.toggle()
    wait(lambda:c.scrub.get()>76)
    assert c.playing
    c.pause(True)
    wait(lambda:c.actual is not None)
    c.enlarge()
    c.advance(-1)
    wait(lambda:not c.seeking and c.actual is not None)
    c.scrub.set(50)
    wait(lambda:c.actual is not None)
    app.mark(False)
    wait(lambda:not app.busy)
    assert abs(m.parse_time(app.start.get())-4)<.1
    app.undo()
    wait(lambda:not c.strip_busy and not c.frame_busy)
    assert not errors,errors
    print('V9 player OK',root.winfo_reqwidth(),root.winfo_reqheight())
    app.finish_close()
