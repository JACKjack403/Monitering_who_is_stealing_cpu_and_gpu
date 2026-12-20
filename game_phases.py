"""Game phase markers and foreground-only frame reports. No game process access."""
import csv
import datetime as dt
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path

from frame_summary import _frames, _Stats

APEX_WAIT_S = 60
GENSHIN_WAIT_S = 100
LOAD_TIMEOUT_S = 90

_MARKERS = (
    (b'Start Custom Log', 'start'),
    (b'Genshin Start Log: LoginMainPageContext SetupView', 'login'),
    (b'Genshin Loading Log: OnReceivePlayerEnterSceneNotify', 'loading'),
    (b'Genshin Loading Log: LoadingManager OnPlayerEnterSceneNotify', 'loading'),
    (b'Genshin Loading Log: LoadingManager OnBeginLoadScene', 'loading'),
    (b'Genshin Loading Log: LoadingManager EnterScenePostFinish', 'play'),
    (b'Call QuitApplication', 'quit'),
    (b'Application will quit.', 'quit'),
)
_STAMP = re.compile(rb'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\] ')


def _paths():
    root = Path.home() / 'AppData' / 'LocalLow'
    for maker, name in (('miHoYo', '原神'), ('miHoYo', 'Genshin Impact'),
                        ('HoYoverse', 'Genshin Impact'), ('Cognosphere', 'Genshin Impact')):
        yield root / maker / name / 'output_log.txt'


class _Tail:
    """Keep just timestamps and marker IDs. Never write or copy game log content."""
    def __init__(self, path):
        self.path = path
        self.key = None
        self.version = None
        self.pos = 0
        self.caught_up = False
        self.events = []

    def _parse(self, line):
        if len(line) < 27 or line[0] != 91:
            return
        for prefix, key in _MARKERS:
            if not line.startswith(prefix, 26):
                continue
            stamp = _STAMP.match(line)
            if not stamp:
                return
            try:
                when = dt.datetime.fromisoformat(stamp[1].decode('ascii')).timestamp()
            except (OSError, OverflowError, ValueError):
                return
            if key == 'start':
                self.events.clear()
            if not self.events or self.events[-1][1] != key:
                self.events.append((when, key))
            return

    def read(self, offline=False, since=None):
        self.caught_up = False
        try:
            with self.path.open('rb') as f:
                st = os.fstat(f.fileno())
                key = (st.st_dev, st.st_ino)
                version = st.st_size, st.st_mtime_ns
                if self.key != key or st.st_size < self.pos:
                    self.pos = 0
                    self.events.clear()
                self.key = key
                if (since and self.events and self.events[0][1] == 'start' and
                        not since - 10 <= self.events[0][0] <= since + 120):
                    if version == self.version:
                        return
                    self.pos = 0
                    self.events.clear()
                self.version = version
                # Limit live work even when first inspecting a very large file. Search
                # for timestamp prefixes without retaining any line or game content.
                while self.pos < st.st_size:
                    f.seek(self.pos)
                    data = f.read(min(1024 * 1024, st.st_size - self.pos))
                    if not data:
                        return
                    partial = self.pos + len(data) < st.st_size
                    # Revisit a marker split across two reads. No prefix needs >128 bytes.
                    consumed = len(data)
                    if partial or not offline:
                        last = data.rfind(b'\n') + 1
                        if len(data)-last <= 128:
                            consumed = last
                    for match in re.finditer(rb'(?m)^(?:\xef\xbb\xbf)?(\[\d{4}-)', data):
                        offset = match.start(1)
                        self._parse(data[offset:offset+128])
                    if not consumed and partial:
                        return  # file was truncated during the read
                    self.pos += consumed
                    if not offline or not partial:
                        self.caught_up = not partial
                        break
                else:
                    self.caught_up = True
        except OSError:
            return

    def matches(self, since, until):
        if not self.events or self.events[0][1] != 'start':
            return False
        # A watcher can first see the game's window a few seconds after its log begins.
        # A previous run ending before this process is never a valid match.
        start = self.events[0][0]
        return (since - 10 <= start <= since + 120 and start <= until
                and self.events[-1][0] >= since - .01)


class GenshinLog:
    """Look for this launch's scene markers, using local wall time in epoch seconds."""
    def __init__(self):
        self._tails = [_Tail(path) for path in _paths()]
        self._since = self._last = None
        self._current = []
        self._caught_up = False

    def _refresh(self, since):
        now = time.monotonic()
        if since == self._since and self._last is not None and now - self._last < .25:
            return
        if since != self._since and self._since is not None:
            self._tails = [_Tail(tail.path) for tail in self._tails]
        self._last, self._since = now, since
        self._current = []
        self._caught_up = False
        if not since:
            return
        wall = time.time()
        for tail in self._tails:
            tail.read(since=since)
            if tail.matches(since, wall + .5) and tail.events[-1][0] <= wall + .5:
                self._current = tail.events
                self._caught_up = tail.caught_up
                break

    def has_log(self, since):
        self._refresh(since)
        return bool(self._current)

    def ready(self, since):
        self._refresh(since)
        if not self._caught_up:
            return False
        for stamp, key in reversed(self._current):
            if key in ('play', 'start', 'login', 'quit'):
                return key == 'play' and stamp >= since - .01
        return False

    def loading(self, since):
        self._refresh(since)
        if not self._current:
            return False
        stamp, key = self._current[-1]
        return key == 'loading' and -.5 <= time.time() - stamp < LOAD_TIMEOUT_S


def _scene_events(since, until):
    # The game may already have rotated the file when the previous report runs.
    for path in _paths():
        for p in (path, path.with_name(path.name + '.last')):
            tail = _Tail(p)
            tail.read(offline=True)
            if not tail.matches(since, until + .5):
                continue
            return [(t, key) for t, key in tail.events if since - .01 <= t <= until + .5]
    return []


def _read(folder, filename):
    try:
        with (folder / filename).open(encoding='utf-8-sig', newline='') as f:
            yield from csv.DictReader(f)
    except (OSError, csv.Error):
        return


def _spans(folder):
    result = []
    for row in _read(folder, 'segments.csv'):
        a, b = float(row['start_qpc_ms']), float(row['end_qpc_ms'])
        if result:
            a = max(a, result[-1][1])
        if math.isfinite(a) and math.isfinite(b) and b > a:
            result.append((a, b))
    return result


def _phases(meta, finish):
    base = float(meta['qpc_ms'])
    wall = dt.datetime.fromisoformat(meta['local_start']).timestamp()
    since = float(meta.get('game_started_epoch') or wall)
    if not math.isfinite(since) or since > wall + .5 or since <= 0:
        since = wall
    genshin = meta.get('game') == '原神'
    markers = _scene_events(since, wall + (finish-base)/1000) if genshin else []
    if markers:
        labels = {'start': '启动或登录', 'login': '启动或登录', 'loading': '场景加载',
                  'play': '进场后', 'quit': '退出'}
        changes = [(base + (t-wall)*1000, labels[key], key == 'play') for t, key in markers]
        hint = '根据本次原神日志中的场景标记分段。进场后可能包含菜单和未标记的加载。'
        if not any(key == 'play' for _, key in markers):
            hint = '已找到原神日志，缺少本次场景完成标记，无法确认进场。'
        return changes, hint
    wait = GENSHIN_WAIT_S if genshin else APEX_WAIT_S
    origin = '首次检测' if not meta.get('game_started_epoch') else '进程启动'
    reason = '原神缺少匹配的场景日志' if genshin else 'Apex 无可靠入局标记'
    return [(base + (since - wall)*1000, '启动等待（估计）', False),
            (base + (since + wait - wall)*1000, '游玩候选', True)], (
        f'{reason}。按{origin}后 {wait} 秒估计，候选时段可能包含大厅、菜单和加载。')


def _ranges(folder, spans, changes, *, baseline=False):
    # Only "辅助中" denotes task execution. Ignore recording-only notifications.
    marks = [(t, (name, candidate), None) for t, name, candidate in changes]
    if not baseline:
        for e in _read(folder, 'events.csv'):
            mode = e['mode']
            if mode != '前台开始' and '缺测' not in mode and '计数器' not in mode:
                marks.append((float(e['qpc_ms']), None, mode == '辅助中'))
    marks.sort(key=lambda rec: rec[0])
    i = 0
    phase, on = ('启动或登录', False), False
    for j, (lo, hi) in enumerate(spans, 1):
        cursor = lo
        while i < len(marks) and marks[i][0] <= hi:
            t, stage, toggle = marks[i]
            i += 1
            nxt = stage if stage is not None else phase
            active = toggle if toggle is not None else on
            if (nxt, active) == (phase, on):
                continue
            if t > cursor:
                yield j, cursor, t, *phase, on
                cursor = t
            phase, on = nxt, active
        if cursor < hi:
            yield j, cursor, hi, *phase, on
        on = False


def _line(title, stats):
    if not stats.n:
        return title + '无有效帧记录。'
    n, fps, low, _, _, _, n33, n50 = stats.values()
    low_text = f'1% Low {low:.1f} FPS' if n >= 100 else '少于 100 帧，低帧样本不足'
    return (f'{title}{stats.total/1000:.1f} 秒，平均 {fps:.1f} FPS，{low_text}，'
            f'超过 33.33 ms 共 {n33} 帧，其中 {n50} 帧超过 50 ms。')


def report(folder):
    """Write the phase breakdown without touching the original logs or frame files."""
    folder = Path(folder)
    meta = json.loads((folder / 'session.json').read_text(encoding='utf-8-sig'))
    baseline = meta.get('version') in (3, '3')
    spans = _spans(folder)
    changes, hint = _phases(meta, spans[-1][1] if spans else meta['qpc_ms'])
    ranges = list(_ranges(folder, spans, changes, baseline=baseline))
    total, playable, on, off = _Stats(), _Stats(), _Stats(), _Stats()
    audit, border, mixed = Counter(), 0, 0
    frames = _frames(folder / 'frames.csv.gz', spans, audit)
    row = next(frames, None)
    cursor = 0
    previous = None
    breakdown = []
    with (folder / 'phases.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(('segment', 'start_qpc_ms', 'end_qpc_ms', 'elapsed_s', 'duration_s',
                         'phase', 'candidate', 'assisting', 'covered_s', 'coverage_pct',
                         'frames', 'fps', 'low_1pct_fps', 'p99_ms', 'max_ms', 'over20',
                         'over33', 'over50'))
        for j, a, b, label, candidate, active in ranges:
            if previous != (j, label):
                stage_begin = a
                previous = j, label
            part = _Stats()
            while row is not None and row[1] <= b:
                _, t, ms, *_ = row
                row = next(frames, None)
                if t <= cursor or t - ms < cursor - .05:
                    continue
                cursor = t
                total.add(ms)
                if t - ms < a - .05:
                    border += 1
                    # Preserve a stutter that spans an assist transition entirely
                    # within gameplay. Do not credit either side with that frame.
                    if candidate and t - ms >= stage_begin - .05:
                        playable.add(ms)
                        mixed += 1
                    continue
                part.add(ms)
                if candidate:
                    playable.add(ms)
                    if not baseline:
                        (on if active else off).add(ms)
            elapsed = (a - spans[0][0]) / 1000
            width = (b-a) / 1000
            coverage = min(100, part.total/(b-a)*100)
            writer.writerow((j, round(a, 4), round(b, 4), round(elapsed, 4), round(width, 4),
                             label, int(candidate), int(active), round(part.total/1000, 4),
                             round(coverage, 3), *part.values()))
            state = f'覆盖 {coverage:.1f}%' if baseline else ('辅助中' if active else '未辅助')
            breakdown.append(_line(f'第 {elapsed:.1f}～{elapsed+width:.1f} 秒  {label}  {state}  ', part))
    headline = [_line('游玩候选　', playable), hint]
    duration = sum(b-a for a, b in spans)
    possible = sum(b-a for _,a,b,_,included,_ in ranges if included)
    if baseline:
        headline.append('基线测量模式。工具使用 PresentMon 采帧，不向核显提交任务。')
        if possible:
            headline.append(f'候选时段覆盖 {min(1, playable.total/possible):.1%}，'
                            f'共 {possible/1000:.1f} 秒，未覆盖的时段不计入帧率。')
        else:
            headline.append('本次没有可识别的游玩候选时段。')
    elif playable.n:
        headline.append(f'候选时段覆盖 {min(1, playable.total/possible):.1%}，'
                        f'辅助中 {on.total/1000:.1f} 秒，未辅助 {off.total/1000:.1f} 秒。')
    coverage = min(1, total.total/duration) if duration else 0
    headline.append(_line(f'全部前台（含启动和加载，覆盖 {coverage:.1%}）　', total))
    if audit['unreadable'] or audit['header']:
        headline.append('逐帧文件缺失或读取不完整，以上仅统计可读部分。')
    note = '\n'.join(headline)
    text = [note, '']
    boundary = f'跨分段边界的 {border} 个间隔不分配到单段。'
    if not baseline:
        text.extend([_line('候选时段 · 辅助中　', on), _line('候选时段 · 未辅助　', off),
                     '两组场景与负载可能不同，不能单据此判断辅助效果。', ''])
        boundary += f'其中仅跨辅助状态的 {mixed} 个游玩间隔仍计入候选汇总。'
    text.extend([*breakdown, '',
                 '分段时间以第一次前台为零点，包含切出时长。统计秒数仅累计已覆盖的帧间隔。',
                 boundary, '1% Low 按最慢 1% 呈现间隔的平均耗时折算。phases.csv 中 1 表示属于该组。'])
    (folder / '游玩分段.txt').write_text('\n'.join(text)+'\n', encoding='utf-8-sig')
    return note
