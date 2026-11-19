import os
import sqlite3
import tempfile
import time
import unittest

import net_monitor as n
import storage_monitor as s


class SnapshotRoundingTests(unittest.TestCase):
    def test_history_and_latest_rates_are_integers(self):
        # Spec 1, Part D: 5 s byte-counter samples go out as integers; gaps stay null, never zero.
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, path)
        db = sqlite3.connect(path)
        n.initialize(lambda: db)
        now = int(time.time())
        for i in range(30):  # 2.5 min of 5 s samples, fractional rates
            db.execute('INSERT OR REPLACE INTO net_samples VALUES (?,?,?,?)', ('proxmox', now - (30 - i) * 5, 1234.6, 20.4))
        db.commit()
        # A second batch with a 195 s hole between the batches: the hole stays visible as nulls, not zeros.
        for i in range(9):
            db.execute('INSERT OR REPLACE INTO net_samples VALUES (?,?,?,?)', ('proxmox', now - 300 + i * 5, 100.5, 10.5))
        db.commit()
        snap = n.snapshot(lambda: db, window=3600, bucket=10, aggregate=s.aggregate_history)
        proxmox = next(x for x in snap['hosts'] if x['id'] == 'proxmox')
        self.assertTrue(proxmox['history'])
        for point in proxmox['history']:
            for field in ('rx_bps', 'tx_bps'):
                self.assertTrue(point[field] is None or isinstance(point[field], int), point)
        self.assertTrue([p for p in proxmox['history'] if p['rx_bps'] is None])  # the gap markers
        self.assertIsNone(proxmox['rx_bps'])  # no live sample in this process


class NetTests(unittest.TestCase):
    def test_rates_and_resets(self):
        self.assertEqual(n.rates({'rx': 0, 'tx': 0}, {'rx': 1000, 'tx': 500}, 5), (1600.0, 800.0))
        self.assertEqual(n.rates({'rx': 1000, 'tx': 500}, {'rx': 10, 'tx': 600}, 5), (None, 160.0))
        self.assertEqual(n.rates(None, {'rx': 1, 'tx': 1}, 5), (None, None))
        self.assertEqual(n.rates({'rx': 0, 'tx': 0}, {'rx': 1, 'tx': 1}, 120), (None, None))

if __name__ == '__main__':
    unittest.main()
