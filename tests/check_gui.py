import tempfile, tkinter as tk, time
from pathlib import Path
from unittest.mock import patch
from anime_card_finder import gui, match
from contextlib import ExitStack
def wait():
    end=time.monotonic()+30
    while app.busy or app.comparison.frame_busy or app.comparison.strip_busy:
        root.update()
        time.sleep(.02)
        assert time.monotonic()<end
    root.update()

with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    app=gui.App(root)
    for fn in ['askokcancel','askyesno','showwarning','showerror','showinfo']:
        stack.enter_context(patch.object(gui.messagebox,fn,return_value=True))
    root.update()
    print('required',root.winfo_reqwidth(),root.winfo_reqheight(),flush=True)
    path=Path(folder)/'source.mp4'
    match.run('-v','error','-f','lavfi','-i','testsrc2=s=192x108:r=24:d=6','-c:v','libx264',path).check_returncode()
    ref=match.export(path,1,5,'test','ref',folder,False)
    app.source.set(str(path))
    app.artist.set('artist')
    app.work.set('work')
    app.output.set(folder)
    net=stack.enter_context(patch.object(match,'open_public',side_effect=match.SitePaused('busy')))
    for i in range(3):
        app.add_reference('https://www.sakugabooru.com/post/show/'+str(i+100))
    app.add_reference(str(ref))
    root.update()
    app.scan()
    wait()
    net.assert_not_called()
    keys=list(app.jobs)
    assert app.jobs[keys[-1]].candidates, app.status.get()
    app.start.set('1.250')
    app.refs.selection_set(keys[0])
    root.update()
    app.refs.selection_set(keys[-1])
    root.update()
    assert app.start.get()=='1.250', app.start.get()
    app.step(False,1)
    wait()
    assert app.start.get()=='00:00:01.292',app.start.get()
    app.online.set(True)
    app.scan()
    wait()
    assert net.call_count==1,net.call_count
    app.confirm()
    app.confirm()
    assert len(app.queue)==1
    app.start.set('1.5')
    app.confirm()
    app.review()
    root.update()
    for item in root.winfo_children():
        if isinstance(item,tk.Toplevel):
            item.destroy()
    app.batch()
    wait()
    assert not app.queue and len(list((Path(folder)/'work').rglob('*.mp4')))==2,app.status.get()
    assert net.call_count==1
    assert not errors,errors
    app.finish_close()
    print('GUI OK')
