"""Independent of the Windows APIs. One safety budget per game process."""
from collections import deque
import math

CPU_STOP, GPU_STOP = 92, 82
CPU_COOL, GPU_COOL = 86, 76
STABLE_S, REST_S, MAX_RETRIES = 10., 30., 2


class WakeDetector:
    def __init__(self):
        self.prev = None
        self.edges = deque(maxlen=5)

    def update(self, now, state):
        if self.prev == 3 and state == 0:
            self.edges.append(now)
        self.prev = state
        e = list(self.edges)[-4:]
        return (len(e) == 4 and now-e[-1] < 1.0 and
                all(.40 <= b-a <= .75 for a,b in zip(e,e[1:])))


class Gate:
    """A high reading stops work immediately. Only an actual interruption costs a retry."""
    def __init__(self):
        self.trips = 0
        self.until = 0.
        self.locked = ''
        self.pause()

    def pause(self):
        # Rebuild evidence of cool temperatures after any unobserved interval.
        self.cool = self.previous = self.last_cpu = None
        self.distinct = 0

    def fault(self, why):
        self.locked = why
        self.pause()

    def protect(self, now, active, why):
        self.pause()
        if active:
            self.trips += 1
        if self.trips > MAX_RETRIES:
            self.locked = why + '。已用完两次恢复机会，本次仅监测。'
            return '保护锁定', self.locked
        self.until = now + REST_S
        return '保护暂停', why + '。继续监测，等待降温。'

    def decide(self, now, sample, active, stage, wake):
        if self.locked:
            return '保护锁定', self.locked
        cpu, gpu = sample.cpu, sample.gpu
        hot = ((cpu is not None and cpu >= CPU_STOP) or
               (gpu is not None and gpu >= GPU_STOP))
        if hot:
            return self.protect(now, active, f'触发温度保护，CPU {cpu}℃，独显 {gpu}℃')
        if (cpu is None or gpu is None or sample.cpu_at is None or
                not (math.isfinite(cpu) and math.isfinite(gpu) and cpu > 0 and gpu > 0) or
                not (0 <= now-sample.cpu_at <= 1.5 and 0 <= now-sample.at <= .9)):
            msg = sample.issue or '温度数据缺失或未及时更新'
            if active:
                return self.protect(now, True, msg)
            self.pause()
            return '等待读数', msg
        if self.previous is not None and now-self.previous > 1.5:
            self.pause()
            if active:
                return self.protect(now, True, '监测中断')
        self.previous = now
        if stage:
            self.pause()
            return '等待加载', stage
        if active:
            return '辅助中', ''
        if cpu > CPU_COOL or gpu > GPU_COOL:
            self.pause()
            return '等待降温', f'等待 CPU 不高于 {CPU_COOL}℃ 且独显不高于 {GPU_COOL}℃'
        if self.cool is None:
            self.cool = now
        if self.last_cpu != sample.cpu_at:
            self.last_cpu = sample.cpu_at
            self.distinct += 1
        if now < self.until or now-self.cool < STABLE_S or self.distinct < 5:
            return '温度观察', '连续观察低温至少 10 秒，触发保护后至少暂停 30 秒'
        if not wake:
            return '仅观察', '等待核显反复唤醒的证据'
        return '可启动', '已通过加载、温度和核显唤醒检查'
