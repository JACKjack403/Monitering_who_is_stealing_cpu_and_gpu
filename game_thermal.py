"""Read the discrete GPU via NVML. No CPU temperature SDK or adapter enumeration."""
import math
import time
from dataclasses import dataclass
from sensors_game import _NV


@dataclass(frozen=True)
class Snapshot:
    at: float
    cpu: None
    gpu: float | None
    extra: dict
    cpu_at: None = None
    issue: str = ''
    source: str = 'NVML'


class Monitor:
    """One foreground segment, GPU only. Never use another provider on failure."""
    PERIOD = .40

    def __init__(self):
        self._nv = self._last = None
        self._next = self._retry = 0.
        self._closed = False
        self._misses = 0

    def _release(self):
        obj, self._nv = self._nv, None
        if obj is not None:
            try:
                obj.close()
            except Exception:
                pass

    def close(self):
        self._closed = True
        self._release()

    def poll(self):
        if self._closed:
            raise RuntimeError('独显采样已结束')
        now = time.perf_counter()
        if self._last is not None and now < self._next:
            return self._last
        self._next = now + self.PERIOD
        data = dict.fromkeys(_NV.keys)
        problem = ''
        try:
            if self._nv is None and now >= self._retry:
                self._nv = _NV()
            if self._nv is not None:
                data.update(self._nv.sample())
        except Exception as exc:
            problem = 'NVML ' + type(exc).__name__
        value = data['gpu_c']
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value < 180:
            value = data['gpu_c'] = None
            problem = problem or '独显温度缺测'
        now = time.perf_counter()
        if now >= self._retry:
            self._misses = self._misses+1 if value is None else 0
            if self._nv is None or self._misses >= 10:
                self._release()
                self._retry = now + 5.
                self._misses = 0
        self._last = Snapshot(now, None, value, data, issue=problem)
        return self._last

