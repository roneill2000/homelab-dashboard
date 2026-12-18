"""Broker RAM settle before Basalt requests (27 Nov 2026): after a resume the PC's free RAM dips below Basalt's hard
floor for a while; the broker waits for it (bounded, fail open). No network: the reader and sleep are stubs."""
import time
import unittest

import gpu_broker as g


class RamSettle(unittest.TestCase):
    def setUp(self):
        g._ram_ok['at'] = 0.0
        self.clock = [1000.0]
        self._time = g.time.time
        g.time.time = lambda: self.clock[0]

    def tearDown(self):
        g.time.time = self._time
        g._ram_ok['at'] = 0.0

    def sleep(self, s):
        self.clock[0] += s

    def reader(self, values):
        it = iter(values)
        return lambda: next(it)

    def test_non_basalt_engine_never_reads(self):
        self.assertIsNone(g.ram_settle('kvllama', sleep=self.sleep, read=lambda: self.fail('read')))

    def test_enough_ram_no_wait_and_cached(self):
        self.assertIsNone(g.ram_settle('basalt', woke=12.0, sleep=self.sleep, read=self.reader([11000])))
        self.assertIsNone(g.ram_settle('basalt', woke=12.0, sleep=self.sleep, read=lambda: self.fail('cached')))

    def test_dip_waits_until_recovered(self):
        waited = g.ram_settle('nemobasalt', woke=12.0, sleep=self.sleep, read=self.reader([1019, 1500, 2600, 4200]))
        self.assertEqual(waited, 6)
        self.assertIsNone(g.ram_settle('basalt', woke=12.0, sleep=self.sleep, read=lambda: self.fail('cached')))

    def test_basalt_flash_checked_only_after_a_wake(self):
        self.assertIsNone(g.ram_settle('basalt', sleep=self.sleep, read=lambda: self.fail('no wake: never read')))
        self.assertEqual(g.ram_settle('basalt', woke=14.0, sleep=self.sleep, read=self.reader([500, 3500])), 2)

    def test_exporter_unreachable_fails_open(self):
        self.assertIsNone(g.ram_settle('q4basalt', woke=12.0, sleep=self.sleep, read=self.reader([None])))

    def test_persistently_low_waits_once_then_bypasses(self):
        waited = g.ram_settle('q4basalt', woke=12.0, sleep=self.sleep, read=lambda: 2000)
        self.assertGreaterEqual(waited, g.RAM_SETTLE_MAX_S)
        self.assertLess(waited, g.RAM_SETTLE_MAX_S + 3)
        self.clock[0] += g.RAM_LOW_BYPASS_S - 5
        self.assertIsNone(g.ram_settle('q4basalt', woke=12.0, sleep=self.sleep, read=lambda: self.fail('bypassed')))
        self.clock[0] += 10
        self.assertIsNone(g.ram_settle('q4basalt', woke=12.0, sleep=self.sleep, read=self.reader([9000])))


if __name__ == '__main__':
    unittest.main()
