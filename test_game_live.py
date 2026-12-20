"""Offline tests for the recording/display handoff. No live PIDs or PM sessions."""
import csv
import gzip
import io
import mmap
import struct
import unittest
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import game_diagnostics as dg
import game_live as live
import game_presentmon as pm


TARGET = 0xFFFF0001
WRITER = 0xFFFF0002


def frames(start, n):
    return [(start + i * 20, TARGET, 'main', 20, None, None) for i in range(1, n + 1)]


class RelayTests(unittest.TestCase):
    def setUp(self):
        # Separate namespace and second view, like the display, but no live page.
        self.now = 10100.
        base = 'Local\\FrameLightTest.' + uuid.uuid4().hex + '.'
        self.enterContext(patch.object(live, 'BASE', base))
        self.enterContext(patch.object(live, 'os', SimpleNamespace(getpid=lambda: WRITER)))
        self.enterContext(patch.object(live, 'ms', lambda: self.now))
        self.page = self.enterContext(mmap.mmap(-1, 512, tagname=base + str(TARGET)))
        self.request(7, 100)

    def request(self, epoch, start, threshold=25):
        struct.pack_into('<Iidd', self.page, 0, epoch, threshold, start, self.now)

    def reply(self):
        # Verify the offsets consumed by Channel.cs, independent of live.RESULT.
        seq, epoch, worker, kind, tick, t, fps, low, red, state = struct.unpack_from(
            '<IIIIddiiii', self.page, 24)
        self.assertGreater(seq, 0)
        self.assertEqual(seq % 2, 0)
        self.assertEqual(worker, WRITER)
        self.assertEqual(tick, self.now)
        return epoch, kind, t, fps, low, red, state

    def test_short_windows_from_display(self):
        with live.Relay(TARGET, recording=True) as relay:
            relay.flush = MagicMock(return_value=0)
            struct.pack_into('<HH', self.page, 504, 100, 1000)
            relay.feed(frames(9100, 50), self.now)
            self.assertEqual(self.reply(), (7, 2, 10100, 50, 50, 0, 1))
            self.now += 100
            relay.feed([(10100 + 10*i, TARGET, 'main', 10, None, None)
                        for i in range(1, 11)], self.now)
            self.assertEqual(self.reply(), (7, 2, 10200, 100, 50, 0, 1))

    def test_switch_timeout_and_disable(self):
        with live.Relay(TARGET, recording=False) as relay:
            relay.flush = MagicMock(return_value=0)
            self.assertTrue(relay.wanted(7))
            relay.feed([], self.now)
            self.now += 150
            relay.feed(frames(100, 500), self.now)
            self.assertEqual(self.reply(), (7, 1, 10100, 50, 50, 0, 1))
            self.request(8, self.now)
            self.assertFalse(relay.wanted(7))
            self.assertTrue(relay.wanted(8))
            relay.feed(frames(100, 500), self.now)
            self.assertEqual(self.reply(), (8, 1, 0, -1, -1, 0, 1))
            self.now += 1000
            relay.feed(frames(self.now - 1000, 50), self.now)
            self.assertEqual(self.reply(), (8, 1, self.now, 50, -1, 0, 1))
            self.now += 3250
            self.request(8, 10250)
            relay.feed([], self.now)
            self.assertEqual(self.reply(), (8, 1, 0, -1, -1, 0, 1))
            self.request(0, 0)
            relay.feed([], self.now)
            self.assertIsNone(relay.stats)
            self.assertEqual(relay.flush.call_args_list, [call(live.DELIVERY_MS), call(0)])

    def test_display_only_yields_to_recorder_and_expired_heartbeat(self):
        with live.Relay(TARGET, recording=False) as relay:
            struct.pack_into('<I', self.page, 508, WRITER)
            self.assertFalse(relay.wanted(7))
            struct.pack_into('<I', self.page, 508, 0)
            relay.feed([], self.now)
            self.now += 4100
            self.assertFalse(relay.wanted(7))
            relay.feed([], self.now)
            self.assertIsNone(relay.stats)

    def test_first_batch_and_late_failure_on_switch(self):
        with live.Relay(TARGET, recording=False) as relay:
            relay.feed(frames(8100, 100), self.now)
            self.assertEqual(self.reply(), (7, 1, 10100, 50, 50, 0, 1))
            self.request(8, self.now)
            relay.fail(RuntimeError('旧会话已断开'))
            self.assertEqual(self.reply()[0], 7)

    def test_reader_error_is_visible_after_cleanup(self):
        with patch.object(live, 'foreground', return_value=TARGET), \
             patch.object(pm, 'Reader', side_effect=RuntimeError('版本不匹配 20')), \
             self.assertRaisesRegex(RuntimeError, '20'):
            live.display_only(TARGET, 7)
        self.assertEqual(self.reply(), (7, 1, 0, -1, -1, 0, -1))
        self.assertEqual(self.page[72:503].split(b'\0')[0].decode('utf-8'), '版本不匹配 20')

    def test_statistics_fault_does_not_escape_into_recorder(self):
        with live.Relay(TARGET) as relay:
            with patch('game_live_stats.LiveStats', side_effect=RuntimeError('统计失败')) as stats:
                relay.feed([], self.now)
                relay.feed([], self.now)
                stats.assert_called_once()
            self.assertEqual(self.reply(), (7, 2, 0, -1, -1, 0, -1))
            self.request(8, self.now)
            relay.feed([], self.now)
            self.assertEqual(self.reply(), (8, 2, 0, -1, -1, 0, 1))

    def test_v3_records_and_publishes_the_same_stream(self):
        # Both the compressed frame output and recording events stay in memory.
        output = io.BytesIO()
        folder = MagicMock()
        path = folder.__truediv__.return_value
        path.exists.return_value = False
        path.open.return_value = nullcontext(output)
        threads = MagicMock()
        threads.Event.return_value.is_set.return_value = False
        reader = MagicMock()
        reader.session = 91
        reader.lib.pmSetEtwFlushPeriod.return_value = 0
        invalid = [(100, TARGET, 'main', 20, None, None),
                   (115, TARGET + 1, 'main', 10, None, None),
                   (99999, TARGET, 'main', 20, None, None)]
        reader.consume.side_effect = [invalid + frames(100, 250), frames(5100, 250)]
        active = []

        def exit_reader(*_):
            active.append(self.reply())
            self.assertEqual(struct.unpack_from('<I', self.page, 508)[0], WRITER)

        def clock():
            self.now += 160
            return self.now

        reader.__exit__.side_effect = exit_reader
        with patch.object(pm, 'Reader', return_value=reader) as factory, \
             patch.object(dg, 'threading', threads), patch.object(dg, 'ms', clock), \
             patch.object(dg, 'foreground', side_effect=[TARGET] * 5 + [0]), \
             patch.object(dg, 'plugged', return_value=True), patch.object(dg, 'append') as log:
            reader.__enter__.return_value = reader
            self.assertEqual(dg.stream(folder, TARGET, 100), 0)
        factory.assert_called_once_with(TARGET)
        self.assertEqual(active, [(7, 2, 10100, 50, 50, 0, 1)])
        self.assertEqual(reader.lib.pmSetEtwFlushPeriod.call_args_list, [call(91, live.DELIVERY_MS), call(91, 0)])
        self.assertEqual(struct.unpack_from('<I', self.page, 508)[0], 0)
        self.assertEqual(struct.unpack_from('<i', self.page, 68)[0], 0)
        self.assertEqual(log.call_args.args[1][1:], ['closed', 500])
        content = gzip.decompress(output.getvalue()).decode('ascii')
        rows = list(csv.DictReader(io.StringIO(content)))
        self.assertEqual([int(row['qpc_ms']) for row in rows], list(range(120, 10101, 20)))


if __name__ == '__main__':
    unittest.main()
