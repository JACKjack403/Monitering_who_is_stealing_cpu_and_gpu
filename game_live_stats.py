"""Rolling HUD statistics. The only clock here is PresentMon's present-start QPC."""
from collections import deque
from heapq import nlargest
from math import isfinite
from operator import itemgetter


_EPS = .0002  # QPC milliseconds are rounded to four decimal places by Reader.
_MS = itemgetter(1)
LOW_WINDOW_MS = 5000
MIN_LOW_SAMPLES = 100


def _rate(window):
    # Intervals in these deques are contiguous, including the first one's duration.
    start = window[0][0] - window[0][1]
    return 1000. * len(window) / (window[-1][0] - start)


class _Chain:
    def __init__(self, fps_ms, low_ms):
        self.fps_ms, self.low_ms = fps_ms, low_ms
        self.clear()

    def clear(self):
        self.start = self.last = 0.
        self.low_window = deque()
        self.one = deque()
        self.average = self.one if self.fps_ms == 1000 else deque()
        self.recent = deque()
        self.baseline = deque()
        self.hold_until = 0.
        self.pending = False
        self.cached_low = None

    def add(self, t, duration, displayed, threshold):
        if t <= self.last:
            return
        start = t - duration
        if self.last and start < self.last - .05:
            return  # Overlapping, stale data, as in frame_summary.
        if duration >= 2000 or (self.last and start > self.last + .05):
            # Never turn an unobserved gap into a slow frame or compare across it.
            self.clear()
            if duration >= 2000:
                return
        if not self.last:
            self.start = start
        self.last = t
        row = (t, duration, displayed)
        self.cached_low = None
        self.low_window.append(row)
        self.one.append(row)
        if self.average is not self.one:
            self.average.append(row)
            while self.average[0][0] <= t - self.fps_ms + _EPS:
                self.average.popleft()
        self.recent.append(row)
        while self.low_window[0][0] <= t - self.low_ms + _EPS:
            self.low_window.popleft()
        while self.one[0][0] <= t - 1000 + _EPS:
            self.one.popleft()
        while self.recent[0][0] <= t - 500 + _EPS:
            self.baseline.append(self.recent.popleft())
        while self.baseline and self.baseline[0][0] <= t - 5500 + _EPS:
            self.baseline.popleft()
        if threshold and t - self.start >= 5500 - _EPS and self.baseline:
            self.check_drop(threshold)

    def check_drop(self, threshold):
        # Test every present, even when a single batch spans a whole dip and recovery.
        drop = 100 * (1 - _rate(self.recent) / _rate(self.baseline))
        if not self.hold_until and drop >= threshold - 1e-4:  # rounding at threshold
            self.hold_until = self.last + 2000
            self.pending = True
        elif self.last >= self.hold_until and drop < threshold - min(5, threshold / 2):
            self.hold_until = 0.

    def rank(self, newest):
        # Only needed for a multi-chain process. Prefer the busiest chain in this
        # second and use reported display changes to break a tie, as in v3.
        count = shown = 0
        for t, _, displayed in reversed(self.one):
            if t <= newest - 1000 + _EPS:
                break
            count += 1
            shown += displayed
        return count, shown

    def snapshot(self):
        age = self.last - self.start
        # Expand from a short, real foreground sample to the full rolling
        # window. The red warning continues to require its full baseline.
        ready = len(self.average) >= 3 or (self.fps_ms < 1000 and len(self.recent) + len(self.baseline) >= 3)
        fps = round(_rate(self.average)) if age >= 100 - _EPS and ready else None
        short_full = self.low_ms < LOW_WINDOW_MS and age >= self.low_ms - _EPS and len(self.low_window) >= 3
        if self.cached_low is None and (len(self.low_window) >= MIN_LOW_SAMPLES or short_full):
            count = (len(self.low_window) + 99) // 100
            slow = nlargest(count, map(_MS, self.low_window))
            self.cached_low = round(1000. * count / sum(slow))
        alert = self.pending or bool(self.hold_until)
        # A dip that started and finished inside a large batch is published once.
        # The display also holds red for two wall-clock seconds after publication.
        self.pending = False
        return self.last, fps, self.cached_low, alert


class LiveStats:
    """One foreground segment. Call reset() on focus loss or transport timeout."""
    def __init__(self, threshold=25, fps_ms=1000, low_ms=5000):
        self.fps_ms = fps_ms if fps_ms in (100, 250, 500) else 1000
        self.low_ms = low_ms if low_ms in (1000, 2000, 3000) else LOW_WINDOW_MS
        self.reset()
        self._threshold = 0
        self.threshold = threshold

    def reset(self):
        self._pid = self._main = None
        self._chains = {}

    @property
    def threshold(self):
        return self._threshold

    @threshold.setter
    def threshold(self, value):
        value = min(100, max(0, int(value)))
        if value != self._threshold:
            self._threshold = value
            for chain in self._chains.values():
                chain.pending = False
                chain.hold_until = 0.

    def feed(self, batch):
        for t, pid, key, duration, displayed, _ in batch:
            if not (isfinite(t) and t > 0 and isfinite(duration) and duration > 0):
                continue
            if pid != self._pid:
                self.reset()
                self._pid = pid
            chain = self._chains.get(key)
            if chain is None:
                # Bound retained candidates if an application churns swap chains.
                if len(self._chains) >= 8:
                    oldest = min(self._chains, key=lambda k: self._chains[k].last)
                    del self._chains[oldest]
                self._chains[key] = chain = _Chain(self.fps_ms, self.low_ms)
            chain.add(t, duration, displayed is not None, self._threshold)

    def snapshot(self):
        """Return QPC ms, FPS, 1% Low and red state. Consume any brief pending dip."""
        chains = self._chains
        if len(chains) > 1:
            newest = max(c.last for c in chains.values())
            for key, chain in list(chains.items()):
                if newest - chain.last >= 1000:
                    del chains[key]
            self._main = max(chains, key=lambda k: (chains[k].rank(newest), k == self._main))
            for key, chain in chains.items():
                if key != self._main:
                    chain.pending = False
        else:
            self._main = next(iter(chains), None)
        chain = chains.get(self._main)
        if chain is None or not chain.last:
            return 0., None, None, False
        return chain.snapshot()
