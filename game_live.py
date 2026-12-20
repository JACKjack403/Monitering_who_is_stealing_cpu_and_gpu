"""One local PresentMon reader per target, shared with the optional tray display.

The game has no part in this protocol. Only FrameLight and the capture process
map the 512-byte page. A foreground epoch prevents reuse after a quick Alt+Tab.
The original v3 writer has priority and never waits for the display to read.
"""
import ctypes as c
from ctypes import wintypes as w
import mmap
import os
from pathlib import Path
import struct
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from game_platform import foreground, ms

k = c.WinDLL("kernel32", use_last_error=True)
for name, args, result in (
    ('CreateMutexW', [c.c_void_p, w.BOOL, w.LPCWSTR], w.HANDLE),
    ('WaitForSingleObject', [w.HANDLE, w.DWORD], w.DWORD),
    ('ReleaseMutex', [w.HANDLE], w.BOOL),
    ('CloseHandle', [w.HANDLE], w.BOOL),
):
    fn = getattr(k, name)
    fn.argtypes, fn.restype = args, result

# Display -> worker: activation ID, drop percentage, start time, heartbeat.
REQUEST = struct.Struct('<Iidd')
# Worker -> display: odd/even sequence at 24, then this payload at 28.
RESULT = struct.Struct('<IIIddiiii')
BASE = 'Local\\FrameLight.v1.'
DELIVERY_MS = 80


class Relay:
    def __init__(self, pid, recording=True):
        self.pid, self.recording = pid, recording
        self.name = BASE + str(pid)
        self.page = mmap.mmap(-1, 512, tagname=self.name)
        self.stats = None
        self.epoch = self.last_input = self.last_publish = self.frame = 0
        self.fault = ''
        self.error_epoch = 0
        self.flush = None
        self.adjusted = False
        self.dirty = False

    def bind(self, reader):
        # PM API v2.5.1: an ETW delivery request scoped to this session.
        # Zero relinquishes it. Never change the hardware sampling period.
        try:
            fn = reader.lib.pmSetEtwFlushPeriod
            fn.argtypes, fn.restype = (c.c_void_p, c.c_uint32), c.c_int
            self.flush = lambda period: fn(reader.session, period)
        except AttributeError:
            pass

    def delivery(self, enabled):
        if self.flush and enabled != self.adjusted:
            try:
                if not self.flush(DELIVERY_MS if enabled else 0):
                    self.adjusted = enabled
                else:
                    self.flush = None
            except OSError:
                self.flush = None

    def __enter__(self):
        # Request priority before waiting. A display-only reader yields on its
        # next consume, and releases the lock after closing its native session.
        if self.recording:
            struct.pack_into('<I', self.page, 508, os.getpid())
        self.lock = k.CreateMutexW(None, False, self.name + '.reader')
        if not self.lock or k.WaitForSingleObject(self.lock, 2400) not in (0, 128):
            self._close(False)
            raise RuntimeError('已有采帧会话正在退出')
        return self

    def _close(self, owned):
        if self.recording and struct.unpack_from('<I', self.page, 508)[0] == os.getpid():
            struct.pack_into('<I', self.page, 508, 0)
        if self.lock:
            if owned:
                k.ReleaseMutex(self.lock)
            k.CloseHandle(self.lock)
        self.page.close()

    def __exit__(self, typ, exc, tb):
        try:
            if exc is not None:
                self.fail(exc)
            elif self.epoch and not self.fault:
                self.publish(ms(), 0)
        finally:
            self._close(True)

    def wanted(self, activation):
        epoch, _, _, beat = REQUEST.unpack_from(self.page)
        return (epoch == activation and 0 <= ms() - beat < 4000 and
                not struct.unpack_from('<I', self.page, 508)[0])

    def publish(self, now, state, fps=None, low=None, alert=False):
        seq = (struct.unpack_from('<I', self.page, 24)[0] + 2) & 0xfffffffe
        struct.pack_into('<I', self.page, 24, seq - 1 if seq else 0xffffffff)
        RESULT.pack_into(self.page, 28, self.epoch, os.getpid(), 2 if self.recording else 1,
                         now, self.frame, fps if fps is not None else -1,
                         low if low is not None else -1, int(alert), state)
        if state < 0:
            msg = self.fault.encode('utf-8', 'replace')[:430] + b'\0'
            self.page[72:72+len(msg)] = msg
        struct.pack_into('<I', self.page, 24, seq)
        self.last_publish = now

    def fail(self, exc):
        self.epoch = self.epoch or REQUEST.unpack_from(self.page)[0]
        self.fault = str(exc)[:160] or type(exc).__name__
        self.error_epoch = self.epoch
        self.publish(ms(), -1)

    def feed(self, batch, now):
        # Failures in the optional display must not truncate a diagnostic log.
        try:
            self._feed(batch, now)
        except Exception as exc:
            self.fail(exc)

    def _feed(self, batch, now):
        epoch, threshold, start, beat = REQUEST.unpack_from(self.page)
        if not epoch or now - beat > 4000:
            self.delivery(False)
            self.stats = None
            self.epoch = 0
            return
        if epoch == self.error_epoch:
            return
        self.delivery(True)
        if epoch != self.epoch:
            from game_live_stats import LiveStats
            fps_ms, low_ms = struct.unpack_from('<HH', self.page, 504)
            self.stats = LiveStats(threshold=threshold, fps_ms=fps_ms, low_ms=low_ms)
            self.fault = ''
            self.epoch, self.frame, self.last_input = epoch, 0, 0
            self.dirty = False
            self.publish(now, 1)
        self.stats.threshold = threshold
        if self.last_input and now - self.last_input > 3200:
            self.stats.reset()
            self.frame = self.last_input = 0
            self.dirty = False
            self.publish(now, 1)
        if batch:
            valid = [row for row in batch if row[1] == self.pid and
                     start <= row[0] - row[3] < row[0] <= now]
            if valid:
                self.last_input = now
                self.stats.feed(valid)
                self.dirty = True
        # Publish without waiting another poll. Coalesce backlogged full
        # batches until drained. A heartbeat is not a new frame.
        if (self.dirty and (not self.frame or now-self.last_publish>=55)) or now-self.last_publish>=1000:
            self.frame, fps, low, alert = self.stats.snapshot()
            self.publish(now, 1, fps, low, alert)
            self.dirty = False


def display_only(pid, activation):
    """A game outside the v3 recording policy only needs frame events."""
    from game_presentmon import Reader, CAPACITY
    with Relay(pid, recording=False) as relay:
        if foreground() != pid or not relay.wanted(activation):
            return
        relay.feed([], ms())
        with Reader(pid) as reader:
            relay.bind(reader)
            try:
                while foreground() == pid and relay.wanted(activation):
                    batch = list(reader.consume())
                    relay.feed(batch, ms())
                    if len(batch) < CAPACITY:
                        time.sleep(.080)
            finally:
                relay.delivery(False)


if __name__ == '__main__' and len(sys.argv) == 3:
    display_only(int(sys.argv[1]), int(sys.argv[2]))
