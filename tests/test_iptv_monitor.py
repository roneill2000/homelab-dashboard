"""Tests for backend/iptv_monitor.py and backend_patch.patch_iptv."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'scripts'))

import backend_patch
import iptv_monitor


class IptvAllowlistTests(unittest.TestCase):
    def test_no_urls_logins_paths_or_raw_errors_leak(self):
        fake_user = 'FAKESECRETUSER'
        fake_pass = 'FAKESECRETPASS99'
        fake_url = f'http://provider.invalid:8080/live/{fake_user}/{fake_pass}/12345.ts'
        fake_fallback = f'http://backup.invalid:8080/{fake_user}/{fake_pass}/67890.m3u8'
        fake_err = f'ConnectionError downloading {fake_url} auth={fake_user}:{fake_pass}'
        fake_path = f'/recordings/secret-{fake_user}.ts'
        fake_http_log = '192.168.0.2 - - [24/Dec/2026:10:00:00 +0000] "GET /api/status HTTP/1.1" 200 -'

        status_raw = {
            'ok': True,
            'version': '1.3.0',
            'features': ['edit', 'repeat', 'extend'],
            'recording_now': [
                {
                    'id': 99,
                    'title': 'Live News',
                    'channel_id': 'NEWS.us',
                    'start': '2026-12-24T15:00:00.000Z',
                    'end': '2026-12-24T16:00:00.000Z',
                    'path': fake_path,
                    'urls': json.dumps([fake_url]),
                    'error': fake_err,
                }
            ],
            'connections_used': 1,
            'max_connections': 2,
            'disk_free_bytes': 3_000_000_000_000,
            'disk_min_free_bytes': 200_000_000_000,
            'low_disk': False,
            'last_errors': [fake_http_log, fake_err],
            'extra_secret_field': fake_pass,
        }
        recordings_raw = [
            {
                'id': 1,
                'title': 'Finished Show',
                'channel_id': 'CH1',
                'start': '2026-12-24T05:00:00.000Z',
                'end': '2026-12-24T06:00:00.000Z',
                'path': fake_path,
                'status': 'done',
                'error': '',
                'kept': 0,
            },
            {
                'id': 2,
                'title': f'Bad Show {fake_url}',
                'channel_id': 'CH2',
                'start': '2026-12-24T07:00:00.000Z',
                'end': '2026-12-24T08:00:00.000Z',
                'path': fake_path,
                'status': 'failed',
                'error': fake_err,
            },
        ]
        timers_raw = [
            {
                'id': 10,
                'title': 'Upcoming Match',
                'channel_id': 'SPORT.us',
                'stream_id': f'stream-{fake_user}',
                'start': '2026-12-24T20:00:00.000Z',
                'end': '2026-12-24T22:00:00.000Z',
                'urls': json.dumps([fake_url]),
                'fallback_urls': json.dumps([fake_fallback]),
                'status': 'scheduled',
                'repeat_id': 3,
                'source_fingerprint': 'abc123secret',
                'source_id': 7,
            },
            {
                'id': 11,
                'title': 'Old Done Timer',
                'channel_id': 'OLD',
                'start': '2026-12-20T20:00:00.000Z',
                'end': '2026-12-20T21:00:00.000Z',
                'urls': json.dumps([fake_url]),
                'status': 'done',
            },
        ]
        repeats_raw = [
            {'id': 3, 'title': 'Daily News', 'enabled': True, 'stream_id': fake_pass, 'urls': fake_url},
            {'id': 4, 'title': 'Disabled', 'enabled': False, 'stream_id': fake_pass},
        ]

        out = iptv_monitor.project_recorder(status_raw, recordings_raw, timers_raw, repeats_raw)
        serialized = json.dumps(out)

        for forbidden in (
            fake_user,
            fake_pass,
            'provider.invalid',
            'backup.invalid',
            'http://',
            'https://',
            'ConnectionError',
            '/recordings/',
            'GET /api/status',
            'last_errors',
            'fallback_urls',
            'stream_id',
            'source_fingerprint',
            'extra_secret_field',
            'abc123secret',
        ):
            self.assertNotIn(forbidden, serialized, f'Leaked forbidden token: {forbidden}')

        self.assertTrue(out['online'])
        self.assertEqual(out['version'], '1.3.0')
        self.assertEqual(out['connections_used'], 1)
        self.assertEqual(out['max_connections'], 2)
        self.assertEqual(out['repeat_count'], 1)
        self.assertEqual(len(out['recording_now']), 1)
        self.assertEqual(out['recording_now'][0]['title'], 'Live News')
        self.assertEqual(len(out['upcoming']), 1)
        self.assertEqual(out['upcoming'][0]['title'], 'Upcoming Match')
        self.assertEqual(len(out['recent']), 1)
        self.assertEqual(out['recent'][0]['title'], 'Finished Show')
        self.assertEqual(len(out['failed']), 1)
        self.assertEqual(out['failed'][0]['status'], 'failed')
        self.assertIn('[redacted]', out['failed'][0]['title'])

    def test_offline_recorder_returns_clean_empty_state(self):
        out = iptv_monitor.project_recorder(None)
        self.assertFalse(out['online'])
        self.assertEqual(out['recording_now'], [])
        self.assertEqual(out['upcoming'], [])
        self.assertEqual(out['recent'], [])
        self.assertEqual(out['failed'], [])
        self.assertEqual(out['repeat_count'], 0)

    def test_upcoming_recent_failed_sorting_and_caps(self):
        timers = [
            {'id': i, 'title': f'T{i}', 'start': f'2026-12-25T{20 - i:02d}:00:00Z', 'end': f'2026-12-25T{21 - i:02d}:00:00Z', 'status': 'scheduled'}
            for i in range(8)
        ]
        recs = [
            {'id': i, 'title': f'R{i}', 'start': f'2026-12-24T{10 + i:02d}:00:00Z', 'end': f'2026-12-24T{11 + i:02d}:00:00Z', 'status': 'done'}
            for i in range(8)
        ] + [
            {'id': 100 + i, 'title': f'F{i}', 'start': f'2026-12-24T{10 + i:02d}:00:00Z', 'end': f'2026-12-24T{11 + i:02d}:00:00Z', 'status': 'failed' if i % 2 == 0 else 'missed'}
            for i in range(7)
        ]
        out = iptv_monitor.project_recorder({'ok': True}, recs, timers, [])
        self.assertEqual(out['scheduled_count'], 8)
        self.assertEqual(len(out['upcoming']), 5)
        self.assertEqual(out['upcoming'][0]['title'], 'T7')
        self.assertEqual(len(out['recent']), 5)
        self.assertEqual(out['recent'][0]['title'], 'R7')
        self.assertEqual(len(out['failed']), 5)
        self.assertEqual(out['failed'][0]['title'], 'F6')


class BackendPatchIptvTests(unittest.TestCase):
    def test_patch_iptv_idempotent_and_keeps_telemetry(self):
        src = (
            'import json\n'
            'class Handler:\n'
            '    def do_GET(self):\n'
            '        if self.path.startswith("/api/telemetry"):\n'
            '            return\n'
        )
        patched = backend_patch.patch_iptv(src)
        self.assertIn('if self.path == "/api/iptv":', patched)
        self.assertIn('# HOMELAB_IPTV_V1\n        if self.path.startswith("/api/telemetry"):', patched)
        self.assertEqual(backend_patch.patch_iptv(patched), patched)


class StatusTests(unittest.TestCase):
    def test_interrupted_and_finishing_statuses(self):
        status_raw = {
            'ok': True,
            'recording_now': [
                {'id': 1, 'title': 'Closing Show', 'start': '2026-12-24T14:00:00Z', 'end': '2026-12-24T15:00:00Z', 'status': 'finishing'},
            ],
        }
        recordings_raw = [
            {'id': 2, 'title': 'Cut Off Show', 'start': '2026-12-24T10:00:00Z', 'end': '2026-12-24T11:00:00Z', 'status': 'interrupted'},
            {'id': 3, 'title': 'Almost Done', 'start': '2026-12-24T14:00:00Z', 'end': '2026-12-24T15:00:00Z', 'status': 'finishing'},
        ]
        out = iptv_monitor.project_recorder(status_raw, recordings_raw, [], [])
        self.assertEqual(out['recording_now'][0]['status'], 'finishing')
        self.assertEqual([r['status'] for r in out['failed']], ['interrupted'])
        self.assertEqual(out['failed'][0]['title'], 'Cut Off Show')
        self.assertEqual([r['status'] for r in out['recent']], ['finishing'])


if __name__ == '__main__':
    unittest.main()
