"""Tests for backend/iptv_monitor.py, scripts/iptv_app_status.py, updates/homelab_update.py, and backend_patch.patch_iptv."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'updates'))

import backend_patch
import homelab_update
import iptv_app_status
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

    def test_gpu_queue_done_means_idle(self):
        done = iptv_monitor.project_gpu_queue({'holder': {'state': 'done', 'client': '192.168.0.21'}})
        self.assertTrue(done['available'])
        self.assertFalse(done['working'])
        self.assertEqual(done['state'], 'done')

        busy = iptv_monitor.project_gpu_queue({'holder': {'state': 'working', 'client': '192.168.0.21'}})
        self.assertTrue(busy['available'])
        self.assertTrue(busy['working'])
        self.assertTrue(busy['client_is_agents'])

        empty = iptv_monitor.project_gpu_queue({'holder': None})
        self.assertTrue(empty['available'])
        self.assertFalse(empty['working'])

    def test_app_projection_drops_unknown_fields(self):
        out = iptv_monitor.project_app({
            'observed_at': 1798124567,
            'apk': {'version': '1.4.0', 'version_code': 32, 'built_at': 1798092667, 'size_bytes': 123, 'path': '/secret'},
            'commit': {'branch': 'v150', 'sha': 'abc1234', 'at': 1798123986, 'subject': 'Test commit', 'extra': 'drop'},
            'plan': {'step': 'v1.4.1, session 1', 'item': 'R-1 jumping', 'extra': 'drop'},
            'pip_conversation': 126,
            'pip_working': True,
            'prompt': 'secret prompt',
        })
        serialized = json.dumps(out)
        self.assertNotIn('/secret', serialized)
        self.assertNotIn('secret prompt', serialized)
        self.assertNotIn('extra', serialized)
        self.assertEqual(out['commit']['branch'], 'v150')
        self.assertTrue(out['pip_working'])


class IptvAppStatusParserTests(unittest.TestCase):
    def test_parse_newest_apk(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / 'IPTV-1.3.0-vc29.apk').write_bytes(b'a')
            (p / 'IPTV-1.4.0-vc32.apk').write_bytes(b'bb')
            (p / 'IPTV-1.4.0-preview1.apk').write_bytes(b'ccc')
            (p / 'IPTV-1.4.0.apk').write_bytes(b'dddd')
            apk = iptv_app_status.parse_newest_apk(p)
            self.assertEqual(apk['version'], '1.4.0')
            self.assertEqual(apk['version_code'], 32)
            self.assertEqual(apk['size_bytes'], 2)

    def test_parse_plan_step_never_guesses_total(self):
        md = (
            '## vc32 release (24 Dec 2026, branch v140)\n'
            '- released\n\n'
            '## v1.4.1 session 1 (started 24 Dec 2026, branch v140)\n'
            '### R-1 jumping in a recording (cause: plain .ts has no index)\n'
            '- details\n'
        )
        plan = iptv_app_status.parse_plan_step(md)
        self.assertEqual(plan, {'step': 'v1.4.1, session 1', 'item': 'R-1 jumping in a recording'})

        # If a newer non-session heading follows, do not report an older session.
        md_done = md + '\n## vc33 release (25 Dec 2026)\n- done\n'
        self.assertIsNone(iptv_app_status.parse_plan_step(md_done))

        # No session heading at all -> None.
        self.assertIsNone(iptv_app_status.parse_plan_step('# Notes\n## Scope\n- something\n'))

    def test_read_last_commit_uses_current_branch_not_hardcoded(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            env = dict(os.environ, GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@e',
                       GIT_COMMITTER_NAME='T', GIT_COMMITTER_EMAIL='t@e')
            subprocess.run(['git', 'init', '-b', 'v150'], cwd=repo, check=True, capture_output=True)
            (repo / 'f.txt').write_text('hello')
            subprocess.run(['git', 'add', 'f.txt'], cwd=repo, check=True, capture_output=True)
            subprocess.run(['git', 'commit', '-m', 'First v150 change'], cwd=repo, check=True, capture_output=True, env=env)
            commit = iptv_app_status.read_last_commit(repo)
            self.assertEqual(commit['branch'], 'v150')
            self.assertEqual(commit['subject'], 'First v150 change')
            self.assertTrue(commit['sha'])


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


def _make_pocket_db(tasks, sessions_snapshot, sessions_patches=(), agents=()):
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE tasks (id INTEGER PRIMARY KEY, conversation_id INTEGER, kind TEXT, status TEXT)')
    conn.execute('CREATE TABLE documents (id INTEGER PRIMARY KEY, kind TEXT, owner_id INTEGER)')
    conn.execute('CREATE TABLE document_revisions (document_id INTEGER, seq INTEGER, content TEXT)')
    for tid, cid, kind, status in tasks:
        conn.execute('INSERT INTO tasks VALUES (?, ?, ?, ?)', (tid, cid, kind, status))
    conn.execute('INSERT INTO documents VALUES (1, "pocket.sessions", 0)')
    conn.execute('INSERT INTO document_revisions VALUES (1, 1, ?)', (json.dumps(sessions_snapshot),))
    for i, patch in enumerate(sessions_patches, start=2):
        conn.execute('INSERT INTO document_revisions VALUES (1, ?, ?)', (i, json.dumps(patch)))
    doc_id = 10
    for cid, agent_obj in agents:
        conn.execute('INSERT INTO documents VALUES (?, "pi.agent", ?)', (doc_id, cid))
        conn.execute('INSERT INTO document_revisions VALUES (?, 1, ?)', (doc_id, json.dumps(agent_obj)))
        doc_id += 1
    return conn


class FixTests(unittest.TestCase):
    def test_detect_iptv_working_matches_repo_cwd_and_title_not_unrelated(self):
        # Conv 126 is idle, conv 500 works on /mnt/share/repos/iptv-android,
        # conv 600 has title starting "IPTV", conv 700 is unrelated.
        conn = _make_pocket_db(
            tasks=[
                (1, 126, 'pocket.pip-follow', 'running'),
                (2, 500, 'pi.generation', 'running'),
                (3, 700, 'pi.generation', 'running'),
            ],
            sessions_snapshot={'items': {
                '126': {'title': 'PiP', 'cwd': '/root/workspace'},
                '700': {'title': 'Homelab DNS cleanup', 'cwd': '/root/workspace'},
            }},
            sessions_patches=[
                [['s', ['items', '500'], {'title': 'Build v1.4.1', 'cwd': '/mnt/share/repos/iptv-android'}]],
                [['s', ['items', '600'], {'title': 'IPTV check', 'cwd': '/root/workspace'}]],
            ],
            agents=[
                (500, {'cwd': '/mnt/share/repos/iptv-android', 'model': {'provider': 'homelab', 'modelId': 'qwen4-35b-a3b'}}),
                (600, {'cwd': '/root/workspace', 'model': {'provider': 'anthropic', 'modelId': 'claude-sonnet-5-6'}}),
                (700, {'cwd': '/root/workspace', 'model': {'provider': 'homelab', 'modelId': 'other'}}),
            ],
        )
        res = iptv_app_status.detect_iptv_working(conn)
        self.assertTrue(res['working'])
        self.assertEqual(res['sessions'], [{'title': 'Build v1.4.1', 'model': 'qwen4-35b-a3b'}])

        # Only unrelated conv 700 running -> False.
        conn.execute('UPDATE tasks SET status="terminal" WHERE id=2')
        res_idle = iptv_app_status.detect_iptv_working(conn)
        self.assertFalse(res_idle['working'])
        self.assertEqual(res_idle['sessions'], [])

        # Title starting "IPTV" running -> True even with generic cwd.
        conn.execute('INSERT INTO tasks VALUES (4, 600, "pi.tool", "running")')
        res_title = iptv_app_status.detect_iptv_working(conn)
        self.assertTrue(res_title['working'])
        self.assertEqual(res_title['sessions'], [{'title': 'IPTV check', 'model': 'claude-sonnet-5-6'}])
        conn.close()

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

    def test_app_projection_keeps_active_sessions_safely(self):
        out = iptv_monitor.project_app({
            'observed_at': 1798124567,
            'pip_working': True,
            'active_sessions': [{'title': 'IPTV v1.4.1', 'model': 'qwen4-35b-a3b', 'prompt': 'SECRET'}],
        })
        self.assertEqual(out['active_sessions'], [{'title': 'IPTV v1.4.1', 'model': 'qwen4-35b-a3b'}])
        self.assertNotIn('SECRET', json.dumps(out))

    def test_homelab_update_ssh_accepts_iptv_command(self):
        fake = {'observed_at': 1798124567, 'pip_working': True}
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {'SSH_ORIGINAL_COMMAND': 'iptv'}), \
                mock.patch.object(homelab_update, 'iptv_status', return_value=fake, create=True) as m, \
                redirect_stdout(buf):
            rc = homelab_update.main(['homelab-update', 'ssh'])
        self.assertEqual(rc, 0)
        self.assertTrue(m.called)
        self.assertEqual(json.loads(buf.getvalue()), fake)


if __name__ == '__main__':
    unittest.main()
