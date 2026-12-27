import sys,os,runpy,json,queue,tempfile,tkinter as tk, time
from pathlib import Path
from unittest.mock import patch, Mock
base=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(base))
temp = tempfile.TemporaryDirectory()
os.environ['LOCALAPPDATA']=temp.name
os.environ['APPDATA']=temp.name
from autofish import config,engine,winutil,gui
from autofish.memclient import MemClient,Snapshot
from autofish.config import Config
from autofish.engine import Engine
from autofish.gui import App as FishUI
from autofish.hotkey import Hotkey
def check(cond,desc):
    assert cond,desc
    print('PASS',desc)
def texts(t):
    out=[]
    for c in t.winfo_children():
        if 'text' in c.keys():out.append(c.cget('text'))
        out.extend(texts(c))
    return out
with tempfile.TemporaryDirectory(dir=temp.name) as folder:
    tmp=Path(folder)
    realtk=tk.Tk
    def hidden():
        root=realtk()
        root.withdraw()
        return root
    config.CONFIG_PATH=tmp/'fish.json'
    config.CONFIG_PATH.write_text('{"strength":7,"allow_vision":true,"use_memory":false,"hotkey":"ctrl+k"}')
    with patch.object(tk,'Tk',hidden):
        a=FishUI(offline=True)
        a.root.update_idletasks()
        a.engine.stats.bites=13
        a.engine.enabled=True
        a.engine.loop_mode=True
        a.lang_button.invoke()
        a.root.update_idletasks()
        check(a.root.title()=='Stardew Auto Fish' and a.cfg.language=='en' and '13' in a.stats_var.get(),'fish panel and live stats translated')
        check(a.engine.enabled and a.engine.loop_mode and a.strength_var.get()==7 and a.cfg.hotkey=='ctrl+k','language switch preserves fishing state, shortcut and strength')
        check(Config.load().language=='en' and 'vision' not in config.CONFIG_PATH.read_text(),'saved language and obsolete config ignored')
        check(a.engine.journal_path==tmp/'session.log','diagnostic path reflects actual writable folder')
        a._open_advanced()
        a.root.update_idletasks()
        modal=next(w for w in a.root.winfo_children() if isinstance(w,tk.Toplevel))
        check('Save and close' in texts(modal),'advanced settings localized')
        modal.destroy()
        a.lang_button.invoke()
        check('开关快捷键' in texts(a.root) and a.root.title()=='星露谷自动钓鱼','language switch back to Chinese')
        a.root.destroy()
    cfg=Config(require_foreground=False,journal=False)
    check(not cfg.trace,'per-frame logging opt-in')
    e=Engine(cfg,queue.Queue(),queue.Queue())
    e.enabled=True
    e.input=Mock()
    e._mem=Mock(healthy=False,last_error='reader missing')
    with patch.object(engine,'find_game_window_cached',return_value=winutil.WindowInfo(1,'stardew',0,0,1024,768)):
        e._tick(time.perf_counter())
        check(e.input.release_all.called and not e.input.press.called and e.state=='read-failed','memory failure releases input')
        e.input.reset_mock()
        e._mem.healthy=True
        e._mem.snapshot=Snapshot(game_pid=17)
        with patch.object(winutil,'window_pid',return_value=22):
            e._tick(time.perf_counter())
            check(e.input.release_all.called and not e.input.press.called,'different process never receives input')
    mem=MemClient()
    mem._proc=Mock()
    mem._proc.poll.return_value=None
    mem._snapshot=Snapshot(received_at=time.perf_counter())
    check(mem.healthy,'fresh snapshot uses matching clock')
    mem._snapshot=Snapshot(received_at=time.perf_counter()-1)
    check(not mem.healthy,'stale snapshots rejected')
print('All regression checks passed')

temp.cleanup()
