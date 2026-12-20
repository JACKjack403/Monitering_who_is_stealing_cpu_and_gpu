"""Read-only Win32 helpers used by the v3 watcher. No sensor SDKs or GPU jobs."""
import ctypes as c
from ctypes import wintypes as w
import struct
import time
import uuid
import winreg

GAMES = {'yuanshen.exe':'原神', 'genshinimpact.exe':'原神',
         'r5apex.exe':'Apex', 'r5apex_dx12.exe':'Apex', 'r5apex_dx11.exe':'Apex'}
NAMES = frozenset(GAMES)
k=c.WinDLL("kernel32",use_last_error=True)
u=c.WinDLL("user32",use_last_error=True)
u.GetForegroundWindow.restype=w.HWND
u.GetWindowThreadProcessId.argtypes=(w.HWND,c.POINTER(w.DWORD))
def foreground():
    p=w.DWORD()
    u.GetWindowThreadProcessId(u.GetForegroundWindow(),c.byref(p))
    return p.value

def ms():
    return round(time.perf_counter_ns()/1e6,4)


def plugged():
    status = c.create_string_buffer(12)
    return bool(k.GetSystemPowerStatus(status)) and status.raw[0] == 1


class PE(c.Structure):
    _fields_=[('size',w.DWORD),('usage',w.DWORD),('pid',w.DWORD),('heap',c.c_size_t),
        ('module',w.DWORD),('threads',w.DWORD),('parent',w.DWORD),('priority',w.LONG),
        ('flags',w.DWORD),('name',w.WCHAR*260)]
k.CreateToolhelp32Snapshot.restype=w.HANDLE
k.CloseHandle.argtypes=[w.HANDLE]
k.Process32FirstW.argtypes=k.Process32NextW.argtypes=[w.HANDLE,c.POINTER(PE)]
def games():
    snap=k.CreateToolhelp32Snapshot(2,0)
    if snap in (None,c.c_void_p(-1).value):return None
    found={}
    try:
        item=PE();item.size=c.sizeof(item)
        more=k.Process32FirstW(snap,c.byref(item))
        if not more:return None
        while more:
            if item.name.lower() in NAMES:found[item.pid]=item.name
            more=k.Process32NextW(snap,c.byref(item))
    finally:k.CloseHandle(snap)
    return found


# This machine has one Intel display adapter. D0 = on; D3 = low power.
class IntelState:
    def __init__(self):
        matches = []
        root = r"SYSTEM\CurrentControlSet\Enum\PCI"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as pci:
            for i in range(winreg.QueryInfoKey(pci)[0]):
                a = winreg.EnumKey(pci, i)
                if not a.startswith("VEN_8086&"):
                    continue
                with winreg.OpenKey(pci, a) as sub:
                    for j in range(winreg.QueryInfoKey(sub)[0]):
                        b = winreg.EnumKey(sub, j)
                        with winreg.OpenKey(sub, b) as entry:
                            try:
                                kind = winreg.QueryValueEx(entry, "ClassGUID")[0]
                            except FileNotFoundError:
                                continue
                        if kind.lower() == "{4d36e968-e325-11ce-bfc1-08002be10318}":
                            matches.append("PCI\\" + a + "\\" + b)
        self.cm = c.WinDLL('cfgmgr32')
        self.dev = w.DWORD()
        self.key = c.create_string_buffer(uuid.UUID('A45C254E-DF1C-4EFD-8020-67D146A850E0').bytes_le + struct.pack('<I',32))
        self.buf = c.create_string_buffer(56)
        for name in matches:
            if not self.cm.CM_Locate_DevNodeW(c.byref(self.dev), name, 0):
                self.read()
                return
        raise RuntimeError("找不到当前连接的 Intel 显示设备。")

    def read(self):
        kind, n = w.DWORD(), w.DWORD(56)
        rc = self.cm.CM_Get_DevNode_PropertyW(self.dev, self.key, c.byref(kind), self.buf, c.byref(n), 0)
        value = self.buf.raw[4] - 1
        if rc or n.value < 8 or value not in range(4):
            raise OSError("读取核显电源状态失败，返回码 %s" % rc)
        return value


