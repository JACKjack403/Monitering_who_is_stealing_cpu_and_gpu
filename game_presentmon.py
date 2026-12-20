"""Intel PresentMon API 2.5, in the isolated frame-reader process only.
ABI reference: GameTechDev/PresentMon v2.5.1 IntelPresentMon/PresentMonAPI2/PresentMonAPI.h.
Use the installed Intel service and a frame query only. No telemetry controls.
"""
import ctypes as c
import math
import struct
import hashlib
from pathlib import Path

P, U, Q = c.c_void_p, c.c_uint32, c.c_uint64
PIPE = br'\\.\pipe\pm2_igs'
CAPACITY = 256


class Element(c.Structure):
    _fields_ = [('metric', U), ('stat', U), ('device', U), ('index', U),
                ('offset', Q), ('size', Q)]


def library():
    name = Path(__file__).resolve().with_name('PresentMonAPI2-IGS.dll')
    digest = 'b63dbb9c6a6ba48bfe06fd0f65d6732b4ac3fe84f016384731f8c94b4a7c418c'
    if hashlib.sha256(name.read_bytes()).hexdigest() != digest:
        raise RuntimeError('Intel PresentMon 2.5.1 库校验失败')
    lib = c.WinDLL(str(name), winmode=0x900)
    for name, args in {
        'pmGetApiVersion': [P],
        'pmOpenSessionWithPipe': [c.POINTER(P), c.c_char_p],
        'pmStartTrackingProcess': [P, U], 'pmStopTrackingProcess': [P, U],
        'pmRegisterFrameQuery': [P, c.POINTER(P), c.POINTER(Element), Q, c.POINTER(U)],
        'pmConsumeFrames': [P, U, P, c.POINTER(U)],
        'pmFreeFrameQuery': [P], 'pmCloseSession': [P],
    }.items():
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, c.c_int
    version = (c.c_ushort * 32)()
    check(lib.pmGetApiVersion(version), 'version')
    if tuple(version[:2]) != (3, 3):
        raise RuntimeError('PresentMon API 版本不兼容')
    return lib


def check(code, op):
    if code:
        raise RuntimeError(f'Intel PresentMon {op} failed ({code})')


def optional(value):
    return round(value, 5) if math.isfinite(value) and value > 0 else None


class Reader:
    def __init__(self, pid):
        self.lib = library()
        self.pid = pid
        self.session, self.query = P(), P()
        self.tracked = False
        hz = Q()
        if not c.windll.kernel32.QueryPerformanceFrequency(c.byref(hz)) or not hz.value:
            raise OSError('QPC unavailable')
        self.scale = 1000. / hz.value

    def __enter__(self):
        lib = self.lib
        try:
            check(lib.pmOpenSessionWithPipe(c.byref(self.session), PIPE), 'connect')
            check(lib.pmStartTrackingProcess(self.session, self.pid), 'start')
            self.tracked = True
            # swap chain, present-start QPC, between presents, between display changes
            items = (Element * 4)(*(Element(i) for i in (1, 77, 78, 80)))
            size = U()
            check(lib.pmRegisterFrameQuery(self.session, c.byref(self.query), items,
                                           len(items), c.byref(size)), 'register')
            self.stride = size.value
            if not 32 <= self.stride <= 4096 or any(
                    e.size != 8 or e.offset + e.size > self.stride for e in items):
                raise RuntimeError('Unexpected PresentMon frame schema')
            self.offsets = tuple(e.offset for e in items)
            self.buf = c.create_string_buffer(CAPACITY * self.stride)
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        if self.query:
            self.lib.pmFreeFrameQuery(self.query)
            self.query = P()
        if self.tracked:
            self.lib.pmStopTrackingProcess(self.session, self.pid)
            self.tracked = False
        if self.session:
            self.lib.pmCloseSession(self.session)
            self.session = P()

    def consume(self):
        count = U(CAPACITY)
        check(self.lib.pmConsumeFrames(self.query, self.pid, self.buf, c.byref(count)), 'consume')
        if count.value > CAPACITY:
            raise RuntimeError('Invalid PresentMon frame count')
        a, b, d, e = self.offsets
        for off in range(0, count.value * self.stride, self.stride):
            chain = struct.unpack_from('<Q', self.buf, off+a)[0]
            ticks = struct.unpack_from('<Q', self.buf, off+b)[0]
            elapsed = struct.unpack_from('<d', self.buf, off+d)[0]
            displayed = struct.unpack_from('<d', self.buf, off+e)[0]
            if ticks and math.isfinite(elapsed) and elapsed > 0:
                yield (round(ticks * self.scale, 4), self.pid, hex(chain),
                       round(elapsed, 5), optional(displayed), None)

