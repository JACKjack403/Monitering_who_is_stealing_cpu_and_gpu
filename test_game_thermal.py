"""v3 never touches the CPU SDK, even if NVML fails. No real device calls."""
import unittest
from unittest.mock import patch
import game_thermal as th


class GPU:
    def __init__(self):
        self.calls = self.closes = 0
        self.value = 64

    def sample(self):
        self.calls += 1
        if self.value is None:
            raise OSError('unavailable')
        return {'gpu_c':self.value, 'gpu_w':51.5, 'gpu_mhz':2020, 'gpu_power_cap':1}

    def close(self):
        self.closes += 1


class MonitorCheck(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        keys = th._NV.keys
        self.gpu = GPU()
        self.nv = self.enterContext(patch.object(th,'_NV',return_value=self.gpu))
        self.nv.keys = keys
        self.enterContext(patch.object(th.time,'perf_counter',side_effect=lambda:self.now))
        self.monitor = th.Monitor()
        self.addCleanup(self.monitor.close)

    def advance(self,delta=.45):
        self.now += delta
        return self.monitor.poll()

    def test_polling_and_no_cpu_provider(self):
        sample = self.advance()
        self.assertEqual((sample.cpu,sample.cpu_at,sample.gpu),(None,None,64))
        self.assertEqual(sample.extra['gpu_power_cap'],1)
        self.assertIs(sample,self.advance(.04))
        self.nv.assert_called_once_with()
        self.assertEqual(self.gpu.calls,1)
        self.gpu.value = 82
        self.assertEqual(self.advance().gpu,82)
        self.monitor.close()
        self.monitor.close()
        self.assertEqual(self.gpu.closes,1)
        with self.assertRaises(RuntimeError):
            self.monitor.poll()

    def test_errors_retry_without_alternative_sdk(self):
        self.gpu.value = None
        for i in range(10):
            sample = self.advance()
            self.assertIsNone(sample.gpu)
            self.assertTrue(sample.issue)
        self.assertEqual(self.gpu.closes,1)
        self.gpu.value = 70
        self.assertIsNone(self.advance().gpu)
        self.assertEqual(self.advance(5).gpu,70)
        self.assertEqual(self.nv.call_count,2)
        self.assertFalse(hasattr(th,'Sensors'))

    def test_invalid_temperatures(self):
        for value in (float('nan'),float('inf'),-1,0,999):
            self.gpu.value = value
            self.assertIsNone(self.advance().gpu)

    def test_missing_nvml(self):
        self.nv.side_effect = OSError()
        self.assertIsNone(self.advance().gpu)
        self.assertIsNone(self.advance(3).gpu)
        self.assertEqual(self.nv.call_count,1)
        self.assertIsNone(self.advance(3).cpu)
        self.assertEqual(self.nv.call_count,2)

