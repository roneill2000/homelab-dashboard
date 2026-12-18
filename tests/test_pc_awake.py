"""backend/ai_monitor.pc_awake: one awake signal for the PC, and its wiring into the Energy collector.

No request is made: every reading is patched, so nothing touches the gaming PC. The storage_monitor path is tested
with the real energy_monitor.collect (temp sqlite) so a revert of the storage_monitor line fails the test.
"""
import os
import sqlite3
import time
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ai_monitor as a
import energy_monitor
import storage_monitor

NOW = 1_793_000_000
ENGINE_KEYS = ('desktop', 'kv', 'qwen4', 'flash', 'ink')   # every source pc_awake_detail reads (4 Dec 2026: + qwen4)

_game_patch = None


def setUpModule():
    global _game_patch
    _game_patch = patch.object(a, 'game_paused_cached', return_value=False)
    _game_patch.start()


def tearDownModule():
    if _game_patch is not None:
        _game_patch.stop()


def patched(latest=None, gpu_latest=None):
    latest = latest or {k: {'online': False} for k in ENGINE_KEYS}
    return patch.multiple(a, _latest=dict(latest),
                          _pc_gpu={'latest': gpu_latest, 'history': [], 'error': None, 'last_try': 0})


class PcAwakeTests(unittest.TestCase):
    def test_nemo_online_alone_means_awake(self):
        with patched({'desktop': {'online': False}, 'kv': {'online': False}, 'nemo': {'online': True, 'last_success_at': NOW}}):
            self.assertTrue(a.pc_awake(NOW))
            online, via, observed_at = a.pc_awake_detail(NOW)
            self.assertEqual(via, 'nemo')
            self.assertEqual(observed_at, NOW)

    def test_flash_online_alone_means_awake(self):
        # A loaded Flash Smart on :8090 is enough: llama-server asleep and no Inkling must not hide it
        # (SPEC-flash-smart-dashboard-20261130, B1).
        with patched({'desktop': {'online': False}, 'kv': {'online': False}, 'ink': {'online': False},
                      'flash': {'online': True, 'last_success_at': NOW}}):
            self.assertTrue(a.pc_awake(NOW))
            online, via, observed_at = a.pc_awake_detail(NOW)
            self.assertEqual(via, 'flash')
            self.assertEqual(observed_at, NOW)

    def test_fresh_gpu_exporter_alone_means_awake(self):
        with patched({k: {'online': False} for k in ENGINE_KEYS},
                     {'observed_at': NOW - 10, 'power_w': 12.0}):
            online, via, observed_at = a.pc_awake_detail(NOW)
            self.assertTrue(online)
            self.assertEqual(via, 'gpu-exporter')
            self.assertEqual(observed_at, NOW - 10)

    def test_stale_gpu_and_offline_engines_mean_asleep(self):
        with patched({k: {'online': False} for k in ENGINE_KEYS},
                     {'observed_at': NOW - 31, 'power_w': 12.0}):
            online, via, observed_at = a.pc_awake_detail(NOW)
            self.assertFalse(online)
            self.assertIsNone(via)
            self.assertIsNone(observed_at)

    def test_snapshot_carries_the_signal(self):
        with patched({k: {'online': False} for k in ENGINE_KEYS}, {'observed_at': time.time() - 5}):
            snap = a.snapshot()
            self.assertEqual(snap['pc']['online'], True)
            self.assertEqual(snap['pc']['via'], 'gpu-exporter')

    def test_gpu_exporter_wins_over_engine(self):
        with patched({k: {'online': False} for k in ENGINE_KEYS}, {'observed_at': NOW - 5}):
            with patch.object(a, '_latest', {**{k: {'online': False} for k in ENGINE_KEYS},
                                                'kv': {'online': True, 'last_success_at': NOW}}):
                online, via, _ = a.pc_awake_detail(NOW)
                self.assertEqual(via, 'gpu-exporter')

    def test_energy_awake_in_the_ink_only_case_through_storage_monitor(self):
        # The wiring the dashboard uses: storage_monitor passes ai_monitor.pc_awake into energy_monitor.collect.
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / 'metrics.sqlite3'
            connect = lambda: sqlite3.connect(db_path)
            energy_monitor.initialize(connect)
            with connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS samples (id TEXT, ts INTEGER, read_bps REAL, write_bps REAL, used_pct REAL, latency_ms REAL, PRIMARY KEY(id, ts))')
                db.execute('CREATE TABLE IF NOT EXISTS capacity_samples (id TEXT, ts INTEGER, free_bytes REAL, size_bytes REAL, PRIMARY KEY(id, ts))')
            flag = {}

            def spy(connect_, hosts, pc_gpu, pc_online, now):
                flag['pc_online'] = pc_online

            with patch.object(storage_monitor, 'connect', connect), \
                 patch.object(storage_monitor, 'fetch', side_effect=OSError('no Glances')), \
                 patch.object(storage_monitor.ai_monitor, 'collect', lambda: None), \
                 patch.object(storage_monitor.gpu_monitor, 'fetch', lambda: None), \
                 patch.object(storage_monitor.gpu_monitor, 'collect', lambda *a, **k: None), \
                 patch.object(storage_monitor.gpu_monitor, 'pc_collect', lambda *a: None), \
                 patch.object(storage_monitor.energy_monitor, 'fetch_pc', side_effect=OSError('no PC')), \
                 patch.object(storage_monitor.energy_monitor, 'collect', spy), \
                 patch.object(storage_monitor.activity_monitor, 'sab_rate', lambda: None), \
                 patch.object(storage_monitor.activity_monitor, 'debrid_rate', lambda: None), \
                 patch.object(storage_monitor.activity_monitor, 'collect', lambda *a: None), \
                 patch.object(a, '_latest', {**{k: {'online': False} for k in ENGINE_KEYS},
                                                'nemo': {'online': True, 'last_success_at': time.time()}}), \
                 patch.object(a, '_pc_gpu', {'latest': None, 'history': [], 'error': None, 'last_try': 0}):
                storage_monitor.collect()
            # The energy collector was called with the awake signal, and it is the :8093-only case.
            self.assertIs(flag.get('pc_online'), True)
            # And with that signal, the PC device is reported awake.
            pc = energy_monitor.readings({}, None, flag['pc_online'], time.time(), energy_monitor.config())
            self.assertEqual({d['id']: d for d in pc}['pc']['state'], 'awake')


if __name__ == '__main__':
    unittest.main()
