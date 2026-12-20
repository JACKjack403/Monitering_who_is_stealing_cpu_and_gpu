"""Offline unit tests. No clocks, monitors, GPU processes or game files required."""
import unittest

from game_live_stats import LiveStats


def frames(count, ms=10., start=0., chain='game', pid=7, shown=None):
    return [(round(start + i * ms, 4), pid, chain, round(ms, 5), shown, None)
            for i in range(1, count + 1)]


class TestLiveStats(unittest.TestCase):
    def setUp(self):
        self.live = LiveStats()

    def test_complete_windows_and_missing_values(self):
        self.assertEqual(self.live.snapshot(), (0., None, None, False))
        rows = frames(600, 1000 / 60)
        self.live.feed(rows[:5])
        self.assertIsNone(self.live.snapshot()[1])
        self.live.feed(rows[5:6])
        self.assertEqual(self.live.snapshot(), (100, 60, None, False))
        self.live.feed(rows[6:99])
        self.assertIsNone(self.live.snapshot()[2])
        self.live.feed(rows[99:100])
        self.assertEqual(self.live.snapshot(), (1666.6667, 60, 60, False))
        self.live.feed(rows[100:])
        self.assertEqual(self.live.snapshot(), (10000, 60, 60, False))
        self.live.feed([])
        self.assertEqual(self.live.snapshot(), (10000, 60, 60, False))
        self.live.reset()
        self.live.feed(frames(50, 200))
        self.assertEqual(self.live.snapshot(), (10000, 5, None, False))

    def test_low_uses_ceil_tail_mean_and_rolls_off(self):
        # 485 intervals over 5s, slowest 5 comprise 110, 60 and three 10s.
        self.live.feed(frames(1, 110) + frames(1, 60, 110) + frames(483, 10, 170))
        self.assertEqual(self.live.snapshot(), (5000, 100, 25, False))
        self.live.feed(frames(17, 10, 5000))
        self.assertEqual(self.live.snapshot(), (5170, 100, 100, False))

    def test_pick_primary_even_when_rows_interleave(self):
        primary = frames(1000, shown=10)
        secondary = frames(500, 20, chain='menu')
        self.live.feed(sorted(primary + secondary))
        self.assertEqual(self.live.snapshot(), (10000, 100, 100, False))
        self.live.feed(frames(50, 20, 10000, 'menu'))
        self.assertEqual(self.live.snapshot(), (11000, 50, 50, False))
        self.live.feed(frames(30, 10, 11000, 'fresh', pid=8))
        self.assertEqual(self.live.snapshot(), (11300, 100, None, False))

    def test_swap_chain_switch_and_old_events(self):
        self.live.feed(frames(1000))
        self.live.feed(frames(20, 10, 9800))
        self.assertEqual(self.live.snapshot(), (10000, 100, 100, False))
        self.live.feed(frames(50, 20, 10000, 'new'))
        self.assertEqual(self.live.snapshot(), (11000, 50, None, False))

    def test_drop_exact_threshold_and_hold(self):
        self.live.feed(frames(400, 12.5) + frames(30, 1000/60, 5000))
        self.assertEqual(self.live.snapshot(), (5500, 70, 60, True))
        self.live.feed(frames(159, 12.5, 5500))
        self.assertTrue(self.live.snapshot()[3])
        self.live.feed(frames(1, 12.5, 7487.5))
        self.assertFalse(self.live.snapshot()[3])

    def test_configurable_and_disabled(self):
        self.live.threshold = 40
        self.live.feed(frames(400, 12.5) + frames(30, 1000/60, 5000))
        self.assertFalse(self.live.snapshot()[3])
        self.live.threshold = 20
        self.live.feed(frames(5, 1000/60, 5500))
        self.assertTrue(self.live.snapshot()[3])
        self.live.threshold = 0
        self.assertFalse(self.live.snapshot()[3])
        self.live.feed(frames(10, 50, 5583.3333))
        self.assertFalse(self.live.snapshot()[3])

    def test_hysteresis(self):
        self.live.feed(frames(500) + frames(35, 1000 / 70, 5000))
        self.assertTrue(self.live.snapshot()[3])
        # Compared with 5s baseline of 88, 68 is ~23% lower. Stay red.
        self.live.feed(frames(136, 1000 / 68, 5500))
        self.assertTrue(self.live.snapshot()[3])
        self.live.feed(frames(50, 10, 7500))
        self.assertFalse(self.live.snapshot()[3])

    def test_batch_contains_entire_drop_and_recovery(self):
        self.live.feed(frames(500))
        self.live.feed(frames(15, 1000/30, 5000) + frames(210, 10, 5500))
        self.assertEqual(self.live.snapshot(), (7600, 100, 30, True))
        self.live.feed(frames(1, 10, 7600))
        self.assertFalse(self.live.snapshot()[3])

    def test_real_stall_vs_discontinuity(self):
        self.live.feed(frames(1000))
        self.live.feed(frames(1, 500, 10000))
        self.assertEqual(self.live.snapshot(), (10500, 51, 9, True))
        self.live.feed(frames(40, 10, 10700))  # 200 ms unobserved
        self.assertEqual(self.live.snapshot(), (11100, 100, None, False))
        self.live.feed(frames(1000, 10, 11100))
        self.live.feed(frames(1, 3000, 21100))
        self.assertEqual(self.live.snapshot(), (0., None, None, False))
        self.live.feed(frames(100, 10, 24100))
        self.assertEqual(self.live.snapshot(), (25100, 100, 100, False))

    def test_return_ignores_old_numbers_and_does_not_trigger_early_red(self):
        self.live.feed(frames(800, 10))
        self.assertEqual(self.live.snapshot()[1:3], (100, 100))
        self.live.reset()
        self.live.feed(frames(2, 60, 8100))
        self.assertEqual(self.live.snapshot()[1:], (None, None, False))
        self.live.feed(frames(97, 20, 8220))
        self.assertEqual(self.live.snapshot()[1:], (50, None, False))
        self.live.feed(frames(1, 20, 10160))
        self.assertEqual(self.live.snapshot()[1:], (50, 17, False))

    def test_invalid_rows_and_reset(self):
        self.live.feed(frames(500) + frames(25, 20, 5000))
        self.assertTrue(self.live.snapshot()[3])
        self.live.reset()
        self.live.feed([(float('inf'), 1, 'a', 10, None, None),
                        (10, 1, 'a', float('nan'), None, None),
                        (20, 1, 'a', -10, None, None)])
        self.assertEqual(self.live.snapshot(), (0., None, None, False))


if __name__ == '__main__':
    unittest.main()
