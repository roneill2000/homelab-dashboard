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

    def _fake_answer(self, payload):
        from unittest.mock import patch
        import json
        body = json.dumps(payload).encode()
        patcher = patch.object(n.urllib.request, 'urlopen')
        open_ = patcher.start()
        self.addCleanup(patcher.stop)
        open_.return_value.__enter__.return_value.read.return_value = body

    def test_glances5_wrapper_and_cumul_counters(self):
        # Unraid's Glances moved to 5.0 on 7 Dec 2026: {"data": [...]} wrapper, *_cumul counters,
        # no per-interface link speed.
        v5 = {'data': [{'interface_name': 'eth0', 'bytes_recv_cumul': 1000, 'bytes_sent_cumul': 500,
                        'is_up': True}, {'interface_name': 'docker0', 'bytes_recv_cumul': 9, 'bytes_sent_cumul': 9}]}
        self._fake_answer(v5)
        self.assertEqual(n.read('http://x/api/5/network', 'glances'), dict(rx=1000, tx=500, speed_mbps=None))

    def test_glances4_bare_list_still_works(self):
        v4 = [{'interface_name': 'eth0', 'bytes_recv_gauge': 1000, 'bytes_sent_gauge': 500, 'speed': 1000000000}]
        self._fake_answer(v4)
        self.assertEqual(n.read('http://x/api/4/network', 'glances'), dict(rx=1000, tx=500, speed_mbps=953))


class GlancesVersionTests(unittest.TestCase):
    """storage_monitor must read both Glances 4 (Proxmox, bare lists) and Glances 5 (Unraid:
    /api/5/ paths, {"data": [...]} wrapper, *_cumul counter names)."""

    def test_rows_normalisation(self):
        v4 = [{'disk_name': 'sda', 'read_bytes_gauge': 5}]
        self.assertEqual(s._glances_rows(v4), v4)
        v5 = {'data': [{'disk_name': 'sdd', 'read_bytes_cumul': 7, 'write_count_cumul': 2}]}
        self.assertEqual(s._glances_rows(v5),
                         [{'disk_name': 'sdd', 'read_bytes_gauge': 7, 'write_count_gauge': 2}])

    def test_get_falls_back_to_api5_on_404(self):
        import io
        import json
        import urllib.error
        from unittest.mock import patch

        class FakeResponse:
            def __init__(self, payload):
                self._data = json.dumps(payload).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return self._data

        responses = [urllib.error.HTTPError('http://x/api/4/diskio', 404, 'Not Found', {}, io.BytesIO(b'')),
                     FakeResponse({'data': [{'disk_name': 'sdd', 'read_bytes_cumul': 7}]})]
        calls = []

        def fake_urlopen(url, timeout):
            calls.append(url)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with patch.object(s.urllib.request, 'urlopen', side_effect=fake_urlopen):
            out = s._glances_get('192.168.0.4', 'diskio')
        self.assertEqual(out, [{'disk_name': 'sdd', 'read_bytes_gauge': 7}])
        self.assertEqual(calls, ['http://192.168.0.4:61208/api/4/diskio', 'http://192.168.0.4:61208/api/5/diskio'])

if __name__ == '__main__':
    unittest.main()
