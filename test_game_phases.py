"""Run with python -B -m unittest test_game_phases from ApexCapture."""
import csv
import datetime as dt
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import game_phases as phases


class PhaseTests(unittest.TestCase):
    base = dt.datetime(2026, 12, 17, 16, 30)
    since = base.timestamp()
    start = 'Start Custom Log:'
    load = 'Genshin Loading Log: LoadingManager OnBeginLoadScene'
    play = 'Genshin Loading Log: LoadingManager EnterScenePostFinish'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.log = self.folder / 'output_log.txt'
        self.log.touch()
        self.enterContext(mock.patch.object(phases, '_paths', return_value=[self.log]))
        self.now = 0
        self.enterContext(mock.patch.object(phases.time, 'time', side_effect=lambda: self.since+self.now))
        self.enterContext(mock.patch.object(phases.time, 'monotonic', side_effect=lambda: self.now))

    def mark(self, when, event):
        t = self.base + dt.timedelta(seconds=when)
        with self.log.open('a', encoding='utf-8') as f:
            f.write(f'[{t.isoformat(" ", timespec="milliseconds")}] {event}\n')
        self.now = when

    def test_live_warmup_transition_timeout_and_quit(self):
        live = phases.GenshinLog()
        self.mark(1, self.start)
        self.assertTrue(live.has_log(self.since))
        self.assertFalse(live.ready(self.since))
        self.mark(3, self.load)
        self.assertTrue(live.loading(self.since))
        self.mark(6, self.play)
        self.assertTrue(live.ready(self.since))
        self.now += 1
        self.assertTrue(live.ready(self.since))
        self.assertFalse(live.loading(self.since))
        self.mark(10, self.load)
        self.assertTrue(live.ready(self.since))
        self.assertTrue(live.loading(self.since))
        self.now += phases.LOAD_TIMEOUT_S+1
        self.assertFalse(live.loading(self.since))
        self.mark(self.now+1, 'Call QuitApplication')
        self.assertFalse(live.ready(self.since))

    def test_stale_log_and_rotation(self):
        live = phases.GenshinLog()
        self.mark(-9, self.start)
        self.mark(-5, self.play)
        self.now = 2
        self.assertFalse(live.ready(self.since))
        self.assertFalse(live.has_log(self.since))
        self.log.rename(self.folder/'output_log.txt.last')
        self.mark(3, self.start)
        self.mark(5, self.play)
        self.assertTrue(live.ready(self.since))
        self.assertFalse(live.ready(self.since+8))

    def test_large_log_split_across_scan(self):
        self.mark(1, self.start)
        self.mark(2, self.play)
        with self.log.open('ab') as f:
            f.write(b'x'*(1024*1024-f.tell()-37) + b'\n')
        self.mark(5, self.load)
        live = phases.GenshinLog()
        self.assertFalse(live.ready(self.since))
        self.now += 1
        self.assertTrue(live.loading(self.since))
        self.assertEqual(phases._scene_events(self.since, self.since+10)[-1][1], 'loading')
        self.mark(8, self.play)
        self.assertTrue(live.ready(self.since))

    def run_report(self, game, frames=(), version=2):
        meta = dict(game=game, local_start=self.base.isoformat(), qpc_ms=1000,
                    game_started_epoch=self.since, version=version)
        (self.folder/'session.json').write_text(json.dumps(meta))
        (self.folder/'segments.csv').write_text('start_qpc_ms,end_qpc_ms\n1000,70000\n72000,96000\n')
        (self.folder/'events.csv').write_text(
            'qpc_ms,mode\n64500,辅助中\n67000,冷却\n68700,辅助中\n70000,前台结束\n',
            encoding='utf-8')
        if frames:
            with gzip.open(self.folder/'frames.csv.gz', 'wt', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(('qpc_ms','pid','chain','ms_between_presents'))
                for t, length in frames:
                    writer.writerow((t,1,'0xab',length))
        headline = phases.report(self.folder)
        with (self.folder/'phases.csv').open(encoding='utf-8-sig') as f:
            return headline, list(csv.DictReader(f))

    def test_apex_no_stutter_filter_and_foreground_gaps(self):
        headline, rows = self.run_report('Apex', [(4000,1),(62000,80),(64502,200),
                                                 (65000,100),(71000,1000),(72800,50)])
        self.assertIn('超过 33.33 ms 共 4 帧', headline)
        self.assertIn('含大厅', headline)
        self.assertEqual([r['frames'] for r in rows if r['assisting']=='1'], ['1','0'])
        self.assertEqual(rows[-1]['assisting'], '0')
        self.assertEqual(rows[0]['end_qpc_ms'], '61000.0')
        self.assertIn('辅助中', headline)

    def test_v3_apex_presentmon_baseline_keeps_slow_frames_and_coverage(self):
        frames = [(64000 + 16*i, 16) for i in range(1, 200)] + [(67264, 80)]
        title, rows = self.run_report('Apex', frames, version=3)
        self.assertIn('候选时段覆盖 9.9%', title)
        self.assertIn('1% Low 20.8 FPS', title)
        self.assertIn('PresentMon', title)
        self.assertIn('基线测量', title)
        self.assertNotIn('辅助', (self.folder/'游玩分段.txt').read_text(encoding='utf-8-sig'))
        self.assertEqual([r['assisting'] for r in rows], ['0', '0', '0'])
        self.assertEqual([r['frames'] for r in rows], ['0', '200', '0'])
        self.assertEqual(rows[1]['coverage_pct'], '36.267')

    def test_v3_genshin_baseline_loading_and_missing_data(self):
        self.mark(1, self.start)
        self.mark(4, self.play)
        self.mark(62, self.load)
        self.mark(74, self.play)
        title, rows = self.run_report('原神', version=3)
        self.assertIn('进场后', title)
        self.assertIn('候选时段覆盖 0.0%', title)
        self.assertIn('无有效帧记录', title)
        self.assertNotIn('辅助', (self.folder/'游玩分段.txt').read_text(encoding='utf-8-sig'))
        self.assertEqual(rows[-2]['phase'], '场景加载')
        self.assertEqual(rows[-1]['phase'], '进场后')
        self.assertTrue(all(r['assisting']=='0' for r in rows))

    def test_genshin_fresh_markers_and_missing_frames(self):
        self.mark(1, self.start)
        self.mark(4, self.play)
        self.mark(62, self.load)
        self.mark(74, self.play)
        _, rows = self.run_report('原神', [(4000,3),(62000,80),(65000,100),(73000,20),(76000,90)])
        self.assertEqual(sum(int(r['frames']) for r in rows if r['candidate']=='1'), 2)
        self.assertEqual(rows[-2]['phase'], '场景加载')
        self.assertEqual(rows[-1]['phase'], '进场后')
        (self.folder/'frames.csv.gz').unlink()
        title, _ = self.run_report('原神')
        self.assertIn('无有效帧记录', title)

    def test_early_exit(self):
        self.mark(1, self.start)
        self.mark(2, 'Call QuitApplication')
        title, rows = self.run_report('原神', [(2000,10)])
        self.assertFalse(any(r['candidate']=='1' for r in rows))
        self.assertIn('无法确认进场', title)


if __name__ == '__main__':
    unittest.main()
