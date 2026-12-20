"""Offline foreground frame statistics. Only Python's standard library is needed."""
import csv
import gzip
import heapq
import math
import zlib
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path


def _positive(s):
    try:
        n = float(s)
        if math.isfinite(n) and n > 0:
            return n
    except (TypeError, ValueError):
        pass
    return None


class _Stats:
    def __init__(self):
        self.n = self.over20 = self.over33 = self.over50 = 0
        self.total = self.peak = 0.0
        self.hist = Counter()

    def add(self, ms):
        self.n += 1
        self.over20 += ms > 20
        self.over33 += ms > 100 / 3
        self.over50 += ms > 50
        self.total += ms
        self.peak = max(self.peak, ms)
        # FrameView exports microsecond precision. Bin exceptional stalls more coarsely.
        self.hist[round(ms, 3 if ms < 1000 else 0) or ms] += 1

    def values(self):
        if not self.n:
            return (0,) + (None,) * 7
        tail = (self.n + 99) // 100
        rank = self.n // 100 + 1  # ascending nearest-rank P99, counted from the top
        seen = 0
        slow_ms = 0.0
        for ms, count in sorted(self.hist.items(), reverse=True):
            slow_ms += ms * min(count, tail - seen)
            seen += count
            if seen >= rank:
                break
        return (self.n, round(1000 * self.n / self.total, 3),
                round(1000 * tail / slow_ms, 3) if slow_ms else None, ms,
                self.peak, self.over20, self.over33, self.over50)


def _frames(path, spans, audit):
    """Only keep one second of candidate streams in memory, in QPC file order."""
    starts = [a for a, _ in spans]
    active = None
    streams = defaultdict(list)

    def select():
        if len(streams) > 1:
            audit['multi'] += 1
        best = max(streams.values(), key=lambda rows:
                   (len(rows), sum(r[5] is not None for r in rows)))
        return sorted(best, key=lambda row: row[1])

    try:
        with gzip.open(path, 'rt', encoding='utf-8-sig', errors='replace', newline='') as f:
            reader = csv.DictReader(f)
            if not {'qpc_ms', 'pid', 'chain', 'ms_between_presents'} <= set(reader.fieldnames or ()):
                audit['header'] += 1
                return
            for row in reader:
                t = _positive(row['qpc_ms'])
                ms = _positive(row['ms_between_presents'])
                pid = row['pid'] or ''
                chain = (row['chain'] or '?').strip()
                if not (t and ms and pid.isdecimal() and t > t - ms and None not in row):
                    audit['invalid'] += 1
                    continue
                j = bisect_right(starts, t) - 1
                if j < 0 or t > spans[j][1] or t - ms < starts[j]:
                    continue
                key = (j, math.ceil((t - starts[j]) / 1000))
                if active is not None and key != active:
                    if key < active:
                        audit['late'] += 1
                        continue
                    yield from select()
                    streams.clear()
                active = key
                streams[pid, chain].append((j, t, ms, pid, chain,
                    _positive(row.get('ms_between_displays')), _positive(row.get('pc_latency_ms'))))
    except (OSError, EOFError, zlib.error, csv.Error):
        audit['unreadable'] += 1
    if streams:
        yield from select()


def summarize(folder, game, frame_csv, segments):
    """Write CSV timelines and a Chinese report. Timestamps are absolute QPC ms."""
    folder = Path(folder)
    spans = []
    for a, b in sorted(segments):
        if math.isfinite(a) and math.isfinite(b) and b > a:
            if spans and a < spans[-1][1]:
                a = spans[-1][1]
            if b > a:
                spans.append((a, b))
    audit = Counter()
    frames = _frames(frame_csv, spans, audit)
    row = next(frames, None)
    total = _Stats()
    top = []
    origin = spans[0][0] if spans else 0
    length = sum(b - a for a, b in spans)
    covered = longest_gap = 0.0
    worst = None
    with (folder / 'windows.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(('qpc_ms', 'start_qpc_ms', 'segment', 'elapsed_s', 'duration_s',
                         'covered_s', 'coverage_pct', 'frames', 'fps', 'low_1pct_fps',
                         'p99_ms', 'max_ms', 'over20', 'over33', 'over50'))
        for j, (start, end) in enumerate(spans):
            left = cursor = start
            right = min(left + 10000, end)
            part = _Stats()
            measured = 0.0
            previous = None

            def finish():
                nonlocal left, right, part, measured, worst
                width = right - left
                percent = 100 * measured / width
                vals = part.values()
                writer.writerow((round(right, 4), round(left, 4), j + 1,
                    round((left - origin) / 1000, 4), round(width / 1000, 4),
                    round(measured / 1000, 4), round(percent, 3), *vals))
                if (width >= 9999.99 and percent >= 95 and part.n >= 100
                        and vals[2] is not None and (worst is None or vals[2] < worst[0])):
                    worst = (vals[2], left, vals[1], vals[3])
                left, right = right, min(end, right + 10000)
                part, measured = _Stats(), 0.0

            def advance(to, observed):
                nonlocal measured, cursor, covered, longest_gap
                if not observed:
                    gap = to - cursor
                    longest_gap = max(longest_gap, gap)
                    if gap >= 100:
                        audit['gaps'] += 1
                while to > right:
                    if observed:
                        measured += right - cursor
                        covered += right - cursor
                    cursor = right
                    finish()
                if observed:
                    measured += to - cursor
                    covered += to - cursor
                cursor = to

            while row and row[0] == j:
                _, t, ms, pid, chain, display, latency = row
                row = next(frames, None)
                if t <= cursor or t - ms < cursor - 0.05:
                    audit['overlap'] += 1
                    continue
                if previous and previous != (pid, chain):
                    audit['switch'] += 1
                previous = pid, chain
                advance(max(cursor, t - ms), False)
                advance(t, True)
                total.add(ms)
                part.add(ms)
                item = (ms, t, j, pid, chain, display, latency)
                if len(top) < 120:
                    heapq.heappush(top, item)
                else:
                    heapq.heappushpop(top, item)
            advance(end, False)
            finish()

    top.sort(reverse=True)
    with (folder / 'slow_frames.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(('qpc_ms', 'start_qpc_ms', 'segment', 'elapsed_s', 'pid', 'chain',
                         'ms_between_presents', 'ms_between_displays', 'pc_latency_ms', 'rank'))
        for rank, (ms, t, j, pid, chain, display, latency) in sorted(
                enumerate(top, 1), key=lambda pair: pair[1][1]):
            writer.writerow((t, round(t - ms, 4), j + 1, round((t - origin) / 1000, 4),
                             pid, chain, ms, display, latency, rank))

    coverage = 100 * covered / length if length else 0
    ratio = f'前台覆盖 {coverage:.1f}%' if length else '无有效前台时段'
    if total.n:
        n, fps, low, p99, peak, n20, n33, n50 = total.values()
        headline = (f'{game}　平均 {fps:.1f} FPS，1% Low {low:.1f} FPS，P99 {p99:.2f} ms，'
                    f'超过 33.33 ms 的间隔 {n33} 个，{ratio}。')
        details = [f'共 {n:,} 个呈现间隔，最长 {peak:.2f} ms。超过 20、33.33、50 ms '
                   f'的间隔分别有 {n20}、{n33}、{n50} 个，计数相互包含。']
        if worst:
            lo, q, local_fps, local_p99 = worst
            details.append(f'1% Low 最低的完整 10 秒从第 {(q-origin)/1000:.2f} 秒开始，'
                           f'平均 {local_fps:.1f} FPS，1% Low {lo:.1f} FPS，P99 {local_p99:.2f} ms。')
        else:
            details.append('没有覆盖至少 95% 且有 100 个间隔的完整 10 秒窗口。')
        details.append('最慢呈现间隔，时间从首次前台起算，包含切出时长')
        details.extend(f'  第 {(t-origin)/1000:.3f} 秒　{ms:.2f} ms　QPC {t:.4f} ms'
                       for ms, t, *_ in top[:5])
    else:
        headline = f'{game}　逐帧数据缺测，{ratio}，无法计算平均帧率和低帧。'
        details = []
    notes = []
    if audit['unreadable'] or audit['header']:
        notes.append('逐帧文件为空、无法完整读取或表头不符')
    if total.n and total.n < 100:
        notes.append('少于 100 帧，低帧样本不足')
    if total.n and (coverage < 95 or longest_gap >= 1000):
        notes.append('有采集缺口，仅统计已记录部分')
    if notes:
        headline += '\n' + '。'.join(notes) + '。'
    lines = [headline, '', f'前台共 {len(spans)} 段、{length/1000:.3f} 秒，'
             f'已覆盖 {covered/1000:.3f} 秒，未覆盖 {max(0,length-covered)/1000:.3f} 秒。',
             f'前台内至少 100 ms 的未覆盖区间 {audit["gaps"]} 段，最长缺口 {longest_gap:.2f} ms。',
             f'多链候选秒数 {audit["multi"]}，段内切链 {audit["switch"]} 次。'
             f'跳过无效行 {audit["invalid"]}、乱序行 {audit["late"]}、重叠间隔 {audit["overlap"]}。',
             '', *details, '']
    if game == '原神':
        lines.append('若原神设置为 60 FPS，每帧预算约 16.67 ms。偶发长间隔与持续低帧需分开判断。')
    lines.extend([
        '只统计起止均在同一前台段内的呈现间隔，每秒选择有效记录最多的 PID 和交换链。',
        '平均帧率按间隔总时长计算。1% Low 取最慢 1% 间隔（个数向上取整）的平均毫秒数再用 1000 除以它。'
        'P99 为第 99 百分位间隔。分布按微秒统计，超过一秒的间隔按毫秒分组。',
        '长间隔计数不代表实际丢帧数。缺口不计入帧率。缺测指标留空。',
        'windows.csv 在每段内按不重叠的 10 秒分窗，末窗可以不足 10 秒。间隔按结束时刻归窗，'
        '覆盖率按实际重叠时长计算。slow_frames.csv 按时间列出最长的 120 个或全部可用间隔。',
        '两个表的 qpc_ms 均为结束时刻，可与 samples.csv 对齐。elapsed_s 分别为窗口起点、帧间隔终点相对于首次前台的秒数。'
    ])
    (folder / '帧分析.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
    return headline
