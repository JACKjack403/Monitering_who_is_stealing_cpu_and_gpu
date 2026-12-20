"""FrameLog NVIDIA-only sampling. No adapter enumeration or hardware fallback."""
import ctypes as c
import os

class _Memory(c.Structure):
    _fields_ = [('total', c.c_uint64), ('free', c.c_uint64), ('used', c.c_uint64)]


class _Util(c.Structure):
    _fields_ = [('gpu', c.c_uint), ('mem', c.c_uint)]


class _NV:
    keys = ('gpu_pct', 'gpu_w', 'gpu_c', 'gpu_mhz', 'vram_mhz',
            'vram_busy_pct', 'vram_mib', 'vram_total_mib', 'gpu_pstate',
            'gpu_reason', 'gpu_power_cap', 'gpu_thermal_cap', 'gpu_hw_slowdown',
            'gpu_power_brake', 'gpu_encoder_pct', 'gpu_decoder_pct')

    def __init__(self):
        self.lib = None
        self.dev = c.c_void_p()
        try:
            nv = c.CDLL(os.path.join(os.environ['SystemRoot'], 'System32', 'nvml.dll'))
            if nv.nvmlInit_v2():
                return
            self.lib = nv
            if nv.nvmlDeviceGetHandleByIndex_v2(0, c.byref(self.dev)):
                self.close()
                return
        except (OSError, AttributeError, KeyError):
            self.close()

    def _read(self, name, *args):
        fn = getattr(self.lib, 'nvmlDeviceGet' + name, None)
        return fn is not None and fn(self.dev, *args) == 0

    def _uint(self, name, *args):
        val = c.c_uint()
        if self._read(name, *args, c.byref(val)) and val.value != 0xffffffff:
            return val.value

    def sample(self):
        out = dict.fromkeys(self.keys)
        if not self.lib or not self.dev:
            return out
        util = _Util()
        if self._read('UtilizationRates', c.byref(util)):
            if util.gpu <= 100:
                out['gpu_pct'] = util.gpu
            if util.mem <= 100:
                out['vram_busy_pct'] = util.mem
        mem = _Memory()
        if self._read('MemoryInfo', c.byref(mem)) and 0 <= mem.used <= mem.total < (1 << 60) and mem.total:
            out['vram_mib'] = round(mem.used / 1048576, 1)
            out['vram_total_mib'] = round(mem.total / 1048576, 1)
        mw = self._uint('PowerUsage')
        if mw:
            out['gpu_w'] = mw / 1000
        temp = self._uint('Temperature', 0)
        if temp and temp < 180:
            out['gpu_c'] = temp
        out['gpu_mhz'] = self._uint('ClockInfo', 0) or None
        out['vram_mhz'] = self._uint('ClockInfo', 2) or None
        p = self._uint('PerformanceState')
        if p is not None and 0 <= p < 16:
            out['gpu_pstate'] = p
        for field, func in [('gpu_encoder_pct', 'EncoderUtilization'),
                            ('gpu_decoder_pct', 'DecoderUtilization')]:
            pct, period = c.c_uint(), c.c_uint()
            if self._read(func, c.byref(pct), c.byref(period)) and pct.value <= 100:
                out[field] = pct.value
        flags = c.c_uint64()
        if (self._read('CurrentClocksEventReasons', c.byref(flags)) or
                self._read('CurrentClocksThrottleReasons', c.byref(flags))):
            out.update(gpu_reason=hex(flags.value),
                       gpu_power_cap=int(bool(flags.value & 0x04)),
                       gpu_thermal_cap=int(bool(flags.value & 0x60)),
                       gpu_hw_slowdown=int(bool(flags.value & 0x08)),
                       gpu_power_brake=int(bool(flags.value & 0x80)))
        return out

    def close(self):
        if self.lib:
            self.lib.nvmlShutdown()
            self.lib = None




