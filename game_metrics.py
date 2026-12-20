"""Windows x64 CPU-only counters. Caller schedules samples, normally every 200 ms.

Power is watts. p_mhz weights each performance CPU by its busy time. All
percentages, including named processes, use the entire logical machine as
denominator. p_parked counts parked performance CPUs, park0 is a 0/1 flag.
Rates without a baseline and unavailable readings are None.
"""
import ctypes as ct
import math
import os
import struct
import time


FIELDS = ('cpu_w', 'p_mhz', 'cpu_pct', 'system_pct', 'irq_pct', 'dpc_pct',
          'p_parked', 'pp0_w', 'kernel_pct', 'park0', 'game_pct',
          'defender_pct', 'dwm_pct', 'frameview_cycles', 'overlay_cycles',
          'fv_processes', 'p_busy_max_pct', 'p_limit_min_pct', 'p_limit_flags')


class _Value(ct.Structure):
    _fields_ = [('status', ct.c_uint32), ('value', ct.c_double)]


class _Cpu:
    """Only CPU counters. Do not initialize graphics or temperature providers."""

    def __init__(self):
        self.buf = ct.create_string_buffer(16384)
        self.size = ct.c_uint32()
        self.sets = ct.WinDLL('kernel32').GetSystemCpuSetInformation
        topology = self._topology()
        classes = {a for a, _ in topology.values()}
        self.cores = tuple(i for i, (a, _) in topology.items()
                           if len(classes) > 1 and a == max(classes))
        self.dll = ct.WinDLL('pdh.dll')
        self.q = ct.c_void_p()
        self.handles = {}
        if self.dll.PdhOpenQueryW(None, 0, ct.byref(self.q)):
            raise OSError('PDH unavailable')
        try:
            for key, name in (('cpu_pct', '% Processor Time'),
                              ('irq_pct', '% Interrupt Time'),
                              ('dpc_pct', '% DPC Time'),
                              ('kernel_pct', '% Privileged Time')):
                self.add(key, rf'\Processor Information(_Total)\{name}')
            for i in self.cores:
                prefix = rf'\Processor Information(0,{i})'
                self.add(('busy', i), prefix + r'\% Processor Time')
                self.add(('limit', i), prefix + r'\% Performance Limit')
                self.add(('flags', i), prefix + r'\Performance Limit Flags')
                self.add(('mhz', i), prefix + r'\Actual Frequency')
            self.add('cpu_w', r'\Energy Meter(RAPL_Package0_PKG)\Power', .001)
            self.add('pp0_w', r'\Energy Meter(RAPL_Package0_PP0)\Power', .001)
            self.ready = self.dll.PdhCollectQueryData(self.q) == 0
        except Exception:
            self.close()
            raise

    def _topology(self):
        sets = {}
        if self.sets(self.buf, len(self.buf), ct.byref(self.size), None, 0):
            pos = 0
            while pos + 8 <= self.size.value:
                size, kind = struct.unpack_from('<II', self.buf, pos)
                if size < 8 or pos + size > self.size.value:
                    return {}
                if kind == 0 and size >= 20:
                    group, i, cls, flags = struct.unpack_from('<HB3xBB', self.buf, pos+12)
                    if not group:
                        sets[i] = cls, flags & 1
                pos += size
        return sets

    def add(self, key, path, scale=1.0):
        h = ct.c_void_p()
        if self.dll.PdhAddEnglishCounterW(self.q, path, 0, ct.byref(h)) == 0:
            self.handles[key] = h, scale

    def poll(self, out):
        sets = self._topology()
        if 0 in sets:
            out['park0'] = sets[0][1]
        if self.cores and all(i in sets for i in self.cores):
            out['p_parked'] = sum(sets[i][1] for i in self.cores)
        prev = self.ready
        self.ready = self.dll.PdhCollectQueryData(self.q) == 0
        if not (prev and self.ready):
            return
        get = self.dll.PdhGetFormattedCounterValue
        v = _Value()
        for k, (h, scale) in self.handles.items():
            if get(h, 0x8200, None, ct.byref(v)) or v.status not in (0, 1):
                continue
            x = v.value * scale
            if math.isfinite(x) and x >= 0 and (x or k not in ('cpu_w', 'pp0_w')):
                out[k] = round(x, 3)
        for metric, key, method in (('busy', 'p_busy_max_pct', max),
                                    ('limit', 'p_limit_min_pct', min)):
            values = [out[metric, i] for i in self.cores if (metric, i) in out]
            if values:
                out[key] = method(values)
        flags = [int(out['flags', i]) for i in self.cores if ('flags', i) in out]
        if flags:
            out['p_limit_flags'] = 0
            for flag in flags:
                out['p_limit_flags'] |= flag
        busy = weighted = 0.
        for i in self.cores:
            b, m = out.get(('busy', i)), out.get(('mhz', i))
            if b and m:
                weighted += b*m
                busy += b
        if busy:
            out['p_mhz'] = round(weighted/busy, 1)

    def close(self):
        if self.q:
            self.dll.PdhCloseQuery(self.q)
            self.q = None


class _Processes:
    # SYSTEM_PROCESS_INFORMATION (x64), only accounting times and identity.
    # No game handles, thread traversal, file paths or command lines.
    head = struct.Struct('<I28xQqqH6xQ8xQ')
    names = {s.lower().encode('utf-16-le'): key for s, key in
             [('MsMpEng.exe', 'defender_pct'), ('dwm.exe', 'dwm_pct'),
              ('FvContainer.exe','frameview_cycles'),('NVIDIA Overlay.exe','overlay_cycles')]}
    lengths = frozenset(map(len, names))

    def __init__(self, pid):
        self.pid = pid
        self.n = os.cpu_count() or 1
        self.query = ct.WinDLL('ntdll').NtQuerySystemInformation
        self.query.restype = ct.c_uint32
        self.buf = ct.create_string_buffer(4 << 20)
        self.prev = {}
        self.started = None
        self.ts = None

    def poll(self, out):
        size = ct.c_uint32()
        start = time.perf_counter_ns()
        status = self.query(5, self.buf, len(self.buf), ct.byref(size))
        now = (start + time.perf_counter_ns()) // 2
        if status or size.value > len(self.buf):
            if status in (0xc0000004, 0xc0000023) and len(self.buf) < size.value <= 16 << 20:
                self.buf = ct.create_string_buffer(size.value + 65536)
            self.prev, self.ts = {}, None
            return
        buf, base, pos = self.buf, ct.addressof(self.buf), 0
        current = {}
        while pos + self.head.size <= size.value:
            step, born, user, kernel, length, ptr, pid = self.head.unpack_from(buf, pos)
            key = None
            if pid == 4:
                key = 'system_pct'
            elif pid and pid == self.pid:
                key = 'game_pct'
                self.started = born / 1e7 - 11644473600
            elif length in self.lengths and ptr and base <= ptr <= base+size.value-length:
                key = self.names.get(buf[ptr-base:ptr-base+length].lower())
            if key:
                current[key, pid, born] = (struct.unpack_from('<Q',buf,pos+24)[0]
                    if key.endswith('_cycles') else user + kernel)
            if not step:
                break
            if step < self.head.size:
                return
            pos += step
        # Passive process accounting only. A zero delta differs from an absent process.
        out['fv_processes'] = sum(k[0]=='frameview_cycles' for k in current)
        if self.ts and now > self.ts:
            # Native CPU time is counted in 100 ns units.
            scale = 10000. / ((now-self.ts)*self.n)
            for ident, val in current.items():
                last = self.prev.get(ident)
                if last is not None and val >= last:
                    k = ident[0]
                    if k.endswith('_cycles'):
                        out[k] = out.get(k, 0) + val-last
                    else:
                        out[k] = round(out.get(k, 0) + (val-last)*scale, 3)
        self.prev, self.ts = current, now


def process_start(pid):
    """Use process accounting only. Do not acquire a game handle."""
    try:
        proc = _Processes(pid)
        proc.poll({})
        if proc.started and 0 < proc.started <= time.time():
            return proc.started
    except (OSError, AttributeError, ValueError, struct.error):
        pass
    return time.time()


class Counters:
    def __init__(self, pid=None):
        self._cpu = self._proc = None
        if os.name != 'nt' or ct.sizeof(ct.c_void_p) != 8:
            return
        try:
            self._cpu = _Cpu()
        except (OSError, AttributeError, ValueError, struct.error):
            pass
        try:
            self._proc = _Processes(pid)
            self._proc.poll({})
        except (OSError, AttributeError, ValueError, struct.error):
            self._proc = None

    def sample(self):
        out = {}
        for source in (self._cpu, self._proc):
            if source is not None:
                try:
                    source.poll(out)
                except (OSError, AttributeError, ValueError, struct.error):
                    pass
        return tuple(out.get(k) for k in FIELDS)

    def close(self):
        if self._cpu is not None:
            self._cpu.close()
        self._cpu = self._proc = None
