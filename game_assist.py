"""Per-user, opt-in companion for the GU605CM. The menu is read-only until a choice is made."""
import os, sys, time, datetime, ctypes as c, subprocess
from ctypes import wintypes as w
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from game_platform import foreground as FOCUS, games, plugged, GAMES
from game_metrics import process_start

STATUS = Path(os.environ["LOCALAPPDATA"]) / "GU605-GameAssist" / "status.txt"
RECORD = STATUS.with_name("recording.enabled")
# Avoid running two clients for the same GPU. The other scripts use this local name too.
TASK = r"Local\GU605CM_Apex_IgpuCheck_20261217"
WATCH = r"Local\GU605CM_GameAssist_20261217"
STOP = WATCH + "_stop"
binw = Path(sys.executable).with_name("pythonw.exe")
entry = Path(__file__).resolve()
k = c.WinDLL("kernel32", use_last_error=True)
for name,args,ret in [
    ('CreateMutexW',[c.c_void_p,w.BOOL,w.LPCWSTR],w.HANDLE),
    ('OpenMutexW',[w.DWORD,w.BOOL,w.LPCWSTR],w.HANDLE),
    ('CloseHandle',[w.HANDLE],w.BOOL),
    ('CreateEventW',[c.c_void_p,w.BOOL,w.BOOL,w.LPCWSTR],w.HANDLE),
    ('OpenEventW',[w.DWORD,w.BOOL,w.LPCWSTR],w.HANDLE),
    ('SetEvent',[w.HANDLE],w.BOOL),
    ('WaitForSingleObject',[w.HANDLE,w.DWORD],w.DWORD),
]:
    func = getattr(k,name)
    func.argtypes,func.restype = args,ret


def mutex(name):
    c.set_last_error(0)
    h = k.CreateMutexW(None,False,name)
    if not h:
        raise c.WinError(c.get_last_error())
    if c.get_last_error()==183:
        k.CloseHandle(h)
        return None
    return h


def running():
    h=k.OpenMutexW(0x100000,False,WATCH)
    if h:
        k.CloseHandle(h)
    return bool(h)


def stop_worker():
    h=k.OpenEventW(2,False,STOP)
    if h:
        try:
            if not k.SetEvent(h):
                raise c.WinError(c.get_last_error())
        finally:
            k.CloseHandle(h)
    for _ in range(70):
        if not running():
            return
        time.sleep(.1)
    raise RuntimeError("后台程序仍在清理资源，请稍后再看状态。")


def status(s):
    try:
        STATUS.parent.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime('%m-%d %H:%M:%S')
        STATUS.write_text(f'{stamp}  {s}',encoding='utf-8')
    except OSError:
        pass


class Session:
    def __init__(self, pid, label):
        self.pid, self.label = pid, label
        self.rec = None
        self.problem = '本地性能记录已关闭'
        if RECORD.is_file():
            try:
                from game_diagnostics import Run
                self.rec = Run(pid, label, game_started_epoch=process_start(pid))
            except Exception as exc:
                self.problem = '记录启动失败，' + str(exc)[:150]

    def show(self, message):
        status(f'FrameLog  {self.label}  {message}')


def manage(session, wait, reap):
    """Grant a foreground interval. No OpenCL tasks, regardless of wake or temperature."""
    rec, pid = session.rec, session.pid
    if rec:
        rec.enabled.set()
    last = None
    check = 0.
    try:
        while not wait(0) and FOCUS() == pid and plugged():
            now = time.monotonic()
            if now >= check:
                check = now + 2
                active = games()
                if active is not None:
                    reap(active, pid)
                    if pid not in active:
                        return
            message = rec.health() if rec else session.problem
            if message != last:
                session.show(message)
                last = message
            if wait(150):
                return
    finally:
        if rec:
            rec.enabled.clear()


def watch(wait):
    sessions = {}
    finishing = []
    idle = 'FrameLog  待机。等待插电并切到 Apex 或原神，核显微任务已关闭。'
    shown = None

    def reap(active, keep=None):
        finishing[:] = [r for r in finishing if r.thread.is_alive()]
        for p in list(sessions):
            if p != keep and p not in active:
                rec=sessions.pop(p).rec
                if rec:
                    rec.finish('游戏进程已退出')
                    finishing.append(rec)

    try:
        while not wait(0):
            active=games()
            if active is None:
                if wait(1000):
                    break
                continue
            reap(active)
            pid=FOCUS()
            if pid in active and plugged():
                shown=None
                if pid not in sessions:
                    sessions[pid]=Session(pid,GAMES[active[pid].lower()])
                session=sessions[pid]
                h=mutex(TASK)
                if not h:
                    session.show('手动工具占用，自动版等待手动对照结束')
                else:
                    try:
                        manage(session, wait, reap)
                        session.show('暂停，切出、断电、游戏退出或工具停止')
                    except Exception as exc:
                        session.show('采集异常，' + str(exc)[:120])
                    finally:
                        k.CloseHandle(h)
            elif shown!=idle:
                status(idle)
                shown=idle
            if wait(550 if sessions else 1400):
                break
    finally:
        for obj in sessions.values():
            if obj.rec:
                obj.rec.finish('FrameLog 退出')
                finishing.append(obj.rec)
        deadline=time.monotonic()+5
        for r in finishing:
            r.thread.join(max(0,deadline-time.monotonic()))


def worker():
    h=mutex(WATCH)
    if not h:
        return
    event=k.CreateEventW(None,True,False,STOP)
    try:
        if not event:
            raise c.WinError(c.get_last_error())
        watch(lambda ms:k.WaitForSingleObject(event,ms)!=258)
        status("已停用。")
    except Exception as exc:
        status(f"已停止。{exc}")
    finally:
        if event:
            k.CloseHandle(event)
        k.CloseHandle(h)

# This is run only by the visible menu, never by the login watcher.
LINK_CODE = r"""
$ErrorActionPreference = 'Stop'
$folder = [Environment]::GetFolderPath('Startup')
$file = Join-Path $folder 'FrameLog.lnk'
$argLine = '-I -S -B -X utf8 "' + $env:GU605_ASSIST_FILE + '" --watch'
$wsh = New-Object -ComObject WScript.Shell
$exists = Test-Path -LiteralPath $file
if ($exists) {
    $s = $wsh.CreateShortcut($file)
    if ($s.TargetPath -ne $env:GU605_ASSIST_PYW -or $s.Arguments -ne $argLine) {
        throw 'A different shortcut has that name. Nothing has been overwritten.'
    }
}
if ($env:GU605_ASSIST_ACTION -eq 'enable' -and !$exists) {
    $s = $wsh.CreateShortcut($file)
    $s.TargetPath = $env:GU605_ASSIST_PYW
    $s.Arguments = $argLine
    $s.WorkingDirectory = Split-Path -Parent $env:GU605_ASSIST_FILE
    $s.Description = 'FrameLog - Apex and Genshin'
    $s.Save()
}
if ($env:GU605_ASSIST_ACTION -eq 'disable' -and $exists) {
    Remove-Item -LiteralPath $file
}
if (Test-Path -LiteralPath $file) { 'enabled' } else { 'off' }
"""


def shortcut(action):
    env=dict(os.environ, GU605_ASSIST_FILE=str(entry),GU605_ASSIST_PYW=str(binw),GU605_ASSIST_ACTION=action)
    shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    result=subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',LINK_CODE],
                          env=env,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=12)
    if result.returncode:
        raise RuntimeError('无法安全操作当前用户的启动快捷方式，请检查是否有同名快捷方式或权限限制。')
    return result.stdout.strip()==b'enabled'


def menu():
    print('FrameLog  |  游戏性能记录\n')
    print('原神 / Apex Legends    合计保留最近 5 次游戏')
    print('插电并进入游戏前台时采集，切出或拔电暂停，退出游戏后生成本地报告。')
    print('使用 Intel PresentMon 和 NVIDIA NVML，不调用 FrameView，不更改即时回放。')
    print('记录目录', STATUS.parent/'records')
    print('记录开关', '已开启' if RECORD.is_file() else '已关闭')
    print('\n登录启动', '已配置' if shortcut('check') else '未配置')
    print('后台程序', '运行中' if running() else '未运行')
    if STATUS.is_file():
        print('上次状态', STATUS.read_text(encoding='utf-8',errors='replace'))
    print('\n1   开启记录并登录自启\n2   停止后台并取消登录自启\n3   关闭记录开关（下次游戏生效）\n4   开启记录开关（下次游戏生效）\n5   打开本地记录目录\n回车直接退出，不做更改')
    answer=input('请选择  ').strip()
    if answer=='1':
        if not binw.is_file():
            raise FileNotFoundError('未找到本机 pythonw.exe。')
        was=shortcut('check')
        recorded=RECORD.is_file()
        if not shortcut('enable'):
            raise RuntimeError('未创建启动快捷方式。')
        try:
            STATUS.parent.mkdir(parents=True,exist_ok=True)
            if not recorded:
                RECORD.touch()
            if not running():
                subprocess.Popen([str(binw),'-I','-S','-B','-X','utf8',str(entry),'--watch'],
                                 cwd=str(HERE),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(50):
                if running():
                    print('已启用。以后直接开游戏即可，不必重复打开本窗口。')
                    return
                time.sleep(.1)
            raise RuntimeError('暂时未能启动后台程序。')
        except Exception:
            if not recorded:
                RECORD.unlink(missing_ok=True)
            if not was:
                shortcut('disable')
            raise
    elif answer in ('3','4'):
        STATUS.parent.mkdir(parents=True,exist_ok=True)
        if answer=='3':
            RECORD.unlink(missing_ok=True)
        else:
            RECORD.touch()
        print('记录偏好已保存，从下次启动游戏起生效。')
    elif answer=='5':
        p=STATUS.parent/'records'
        if p.is_dir():
            os.startfile(p)
        else:
            print('暂无记录。')
    elif answer=='2':
        if shortcut('disable'):
            raise RuntimeError('未移除启动快捷方式。')
        stop_worker()
        print('已停用，启动快捷方式已移除。')
    else:
        print('未做更改。')


if __name__=='__main__':
    if sys.argv[1:]==['--watch']:
        worker()
    elif not sys.argv[1:]:
        try:
            menu()
        except (KeyboardInterrupt,EOFError):
            print('已取消。')
        except Exception as exc:
            print('操作未完成。',exc)
            sys.exit(1)
