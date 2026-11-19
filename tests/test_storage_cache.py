"""In-memory /api/storage snapshot cache; no database or network."""
import json
import unittest
from unittest.mock import patch

import storage_monitor as sm


class StorageCacheTests(unittest.TestCase):
    def setUp(self):
        sm._snap.clear(); sm._snap_data.clear(); sm._wanted.clear(); sm._wanted[3600] = 0.0

    def test_serves_from_memory_until_old_then_rebuilds(self):
        calls = []
        with patch.object(sm, 'snapshot', side_effect=lambda w: calls.append(w) or {'w': w, 'n': len(calls)}):
            first = sm.cached_snapshot(3600)
            self.assertEqual(json.loads(first), {'w': 3600, 'n': 1})
            self.assertIs(sm.cached_snapshot(3600), first)          # fresh: no rebuild
            sm._snap[3600] = (sm._snap[3600][0] - 60, first)
            self.assertEqual(json.loads(sm.cached_snapshot(3600))['n'], 2)
        self.assertEqual(calls, [3600, 3600])

    def test_warm_keeps_default_and_recent_windows_only(self):
        with patch.object(sm, 'snapshot', side_effect=lambda w: {'w': w}):
            sm.cached_snapshot(86400)                                # asked for just now
            sm._wanted[21600] = 0.0; sm._snap[21600] = (0, b'{}')     # asked long ago
            sm._warm()
        self.assertEqual(sorted(sm._snap), [3600, 86400])

    def test_window_is_clamped(self):
        with patch.object(sm, 'snapshot', side_effect=lambda w: {'w': w}):
            self.assertEqual(json.loads(sm.cached_snapshot(5))['w'], 900)
            self.assertEqual(json.loads(sm.cached_snapshot(3601))['w'], 21600)  # snapped to a fixed window
            self.assertEqual(json.loads(sm.cached_snapshot(10 ** 9))['w'], 86400)
            for w in range(900, 5000, 7):
                sm.cached_snapshot(w)
        self.assertLessEqual(set(sm._wanted), set(sm.WINDOWS))  # arbitrary windows can't pile up rebuilds

    def test_sections_projection_and_caching(self):
        sample = {
            'collected_at': 1000, 'history_since': 100, 'window': 3600, 'sample_seconds': 10,
            'bucket_seconds': 15, 'retention_hours': 24, 'source': 'test',
            'ai': {'desktop': {'online': True}},
            'disks': [{'id': 'cache', 'used_pct': 42, 'history': [{'ts': 1, 'read_bps': 10}]}],
            'network': {'bucket_seconds': 5, 'hosts': [{'id': 'pve', 'tx_bps': 1, 'history': [{'ts': 1, 'tx_bps': 1}]}]},
            'activity': {
                'latest': {'ts': 1000}, 'recovery': {'backup': {'latest': {'status': 'OK'}}},
                'nightly_source_available': True,
                'nightly': {'status': 'complete', 'completed_at': 900, 'evidence': {'distinct_groups': 2, 'coverage_limited': False, 'groups': [{'id': 'g1'}]}, 'findings': [{'group_id': 'g1'}, {'group_id': 'g2'}]},
                'history': [{'ts': 1, 'sab_bps': 5}],
            },
            'gpu': {'latest': {'online': True}, 'history': [{'ts': 1}]},
            'pc_gpu': {'latest': {'power_w': 20}, 'history': [{'ts': 1}]},
            'energy': {'total_w': 95},
            'ai_history': {'sessions': [{'model': 'a'}]},
        }
        calls = []
        with patch.object(sm, 'snapshot', side_effect=lambda w: calls.append(w) or sample):
            summary = json.loads(sm.cached_snapshot(3600, sections='summary'))
            self.assertIn('disks', summary)
            self.assertNotIn('history', summary['disks'][0])
            self.assertNotIn('history', summary['network']['hosts'][0])
            self.assertNotIn('history', summary['activity'])
            self.assertEqual(summary['activity']['nightly']['findings_count'], 2)
            self.assertNotIn('findings', summary['activity']['nightly'])
            self.assertNotIn('groups', summary['activity']['nightly']['evidence'])
            self.assertNotIn('gpu', summary)
            self.assertNotIn('ai_history', summary)

            disks_only = json.loads(sm.cached_snapshot(3600, sections='disks,ai'))
            self.assertIn('history', disks_only['disks'][0])
            self.assertIn('ai', disks_only)
            self.assertNotIn('network', disks_only)

            rec_nightly = json.loads(sm.cached_snapshot(3600, sections='recovery,nightly'))
            self.assertEqual(len(rec_nightly['activity']['nightly']['findings']), 2)
            self.assertIn('recovery', rec_nightly['activity'])
            self.assertNotIn('history', rec_nightly['activity'])

            rec_only = json.loads(sm.cached_snapshot(3600, sections='recovery'))
            self.assertIn('recovery', rec_only['activity'])
            self.assertEqual(rec_only['activity']['nightly']['status'], 'complete')
            self.assertEqual(rec_only['activity']['nightly']['findings_count'], 2)
            self.assertNotIn('groups', rec_only['activity']['nightly']['evidence'])
            self.assertNotIn('findings', rec_only['activity']['nightly'])

            # All three section projections served from the single snapshot build.
            self.assertEqual(calls, [3600])
            # Repeat call hits the part cache by identity.
            self.assertIs(sm.cached_snapshot(3600, sections='ai,disks'), sm.cached_snapshot(3600, sections='disks,ai'))

        with self.assertRaises(ValueError):
            sm.parse_sections('disks,unknown_section')
        self.assertIsNone(sm.parse_sections(''))
        self.assertIsNone(sm.parse_sections(None))


if __name__ == '__main__':
    unittest.main()
