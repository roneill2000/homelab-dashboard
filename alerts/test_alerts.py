import json, re, sys, tempfile, time, unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import homelab_alerts as a

class AlertTests(unittest.TestCase):
    def test_two_bad_runs_then_one_alert_then_recovery(self):
        cur = {'x': (True, 'T', 'd', 4)}
        s1, st = a.transitions({}, cur); self.assertEqual(s1, [])
        s2, st = a.transitions(st, cur); self.assertEqual([x[1] for x in s2], ['down'])
        s3, st = a.transitions(st, cur); self.assertEqual(s3, [])
        s4, st = a.transitions(st, {'x': (False, 'T', 'd', 4)}); self.assertEqual([x[1] for x in s4], ['up'])

    def test_failed_update_alerts_immediately_and_missing_data_is_not_recovery(self):
        s, st = a.transitions({}, {'updates-failed': (True, 'U', 'd', 5)}); self.assertEqual(len(s), 1)
        s, st = a.transitions(st, {}); self.assertEqual(s, []); self.assertTrue(st['updates-failed']['alerted'])

    def test_checks_skip_intentional_and_flag_real_problems(self):
        f = {'guests': [{'vmid': 102, 'name': 'utilities', 'failed_units': [], 'mounts': [{'path': '/mnt/UNRAID', 'state': 'stale'}]}],
             'containers': [{'name': 'Transcoding-GPU-Benchmark', 'state': 'exited'}, {'name': 'Jellyfin', 'state': 'exited'}],
             'updates': {'failed': [{'name': 'kasm', 'detail': 'apt exited 100', 'rollback': 'pct rollback 103 x'}]}}
        c = a.checks(None, None, f, 0)
        self.assertNotIn('docker:Transcoding-GPU-Benchmark', c); self.assertTrue(c['docker:Jellyfin'][0])
        self.assertTrue(c['mount:utilities:/mnt/UNRAID'][0]); self.assertIn('pct rollback', c['updates-failed'][2])

    def test_duplicates_of_other_senders_are_not_checked(self):
        t = {'updated_at': 0, 'unraid': {'online': True, 'cache_pct': 99, 'array_pct': 99}, 'scrutiny': {'online': True, 'drives': [{'name': 'sdb', 'healthy': False}]}}
        s = {'activity': {'recovery': {'backup': {'latest': {'status': 'error'}}}}}
        c = a.checks(t, s, None, 0)
        for k in ('cache-full', 'array-full', 'drives', 'backup'):
            self.assertNotIn(k, c)

    def test_app_port_checks_only_on_fresh_telemetry(self):
        t = {'updated_at': 1000, 'services': {'audiobooks': False, 'rdt': True, 'files': False}}
        c = a.checks(t, None, None, 1000)
        self.assertTrue(c['app:audiobooks'][0]); self.assertFalse(c['app:rdt'][0]); self.assertNotIn('app:files', c)
        self.assertEqual(a.page_for('app:audiobooks'), 'media')
        self.assertNotIn('app:audiobooks', a.checks(t, None, None, 1000 + 400))  # stale: homepage-stale instead
        self.assertNotIn('app:rdt', a.checks({'updated_at': 1000, 'services': {}}, None, None, 1000))

class PiAlertTests(unittest.TestCase):
    def test_pi_checks(self):
        f = {'pi': {'online': True, 'failed_units': [], 'pihole': 'inactive', 'disk_pct': 90, 'temp_c': 50,
                    'containers': [{'name': 'uptime-kuma', 'state': 'exited', 'status': 'Exited (1)'}]}}
        c = a.checks(None, None, f, 0)
        self.assertNotIn('pi-pihole', c); self.assertTrue(c['pi-disk'][0]); self.assertFalse(c['pi-temp'][0])
        self.assertTrue(c['pi-docker:uptime-kuma'][0]); self.assertNotIn('pi-reachable', c)


class CloudBackupTests(unittest.TestCase):
    def test_stale_after_36h_and_silent_before_first_run(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'last_success'
            self.assertEqual(a.cloud_backup_check(1000, f), {})
            f.write_text('0')
            self.assertFalse(a.cloud_backup_check(35 * 3600, f)['cloud-backup'][0])
            self.assertTrue(a.cloud_backup_check(37 * 3600, f)['cloud-backup'][0])


    def test_unraid_stale_after_30h_and_silent_without_data(self):
        self.assertEqual(a.unraid_backup_check(1000, None), {})
        self.assertEqual(a.unraid_backup_check(1000, {'photos': 1}), {})
        self.assertFalse(a.unraid_backup_check(29 * 3600, {'unraid': 0})['cloud-unraid'][0])
        self.assertTrue(a.unraid_backup_check(31 * 3600, {'unraid': 0})['cloud-unraid'][0])

    def test_latest_by_tag_reads_restic_times(self):
        snaps = [{'time': '2026-10-22T08:08:32.123456789-04:00', 'tags': ['unraid']},
                 {'time': '2026-10-21T23:25:40.5-04:00', 'tags': ['unraid']},
                 {'time': '2026-10-22T06:00:12Z', 'tags': ['photos']}]
        latest = a.latest_by_tag(snaps)
        self.assertEqual(latest['unraid'], 1792670912)
        self.assertEqual(latest['photos'], 1792648812)

    def test_digest_lists_backups_and_flags_problems(self):
        now = 1792700000
        fresh = {k: now - 3600 for k in a.SOURCES}
        t = {'unraid': {'cache_pct': 21.1, 'array_pct': 68.8}, 'syslog': {'online': True, 'errors_24h': 0, 'warnings_24h': 2, 'hosts_reporting': 14},
             'speedtest': {'dl': 2342.8, 'ul': 298.0}}
        f = {'updates': {'pending': [{'name': 'kasm'}]}, 'smart': {'disks': [{'role': 'parity', 'attrs': {'pending': 0}, 'running_remaining_pct': 40}]}}
        title, body, problems = a.digest_text(now, t, f, fresh, [])
        self.assertEqual((title, problems), ('Homelab: all good', []))
        for text in ('Backups: Photos', 'cache 21.1%', '2 warnings', '2343 down', 'Updates waiting: 1 (kasm)', 'Self-test running on parity (40% left)'):
            self.assertIn(text, body)
        f['smart']['disks'][0]['attrs'] = {'pending': 3}
        title, body, problems = a.digest_text(now, t, f, dict(fresh, unraid=now - 40 * 3600), ['Orange Pi running hot'])
        self.assertEqual(title, 'Homelab: 3 things to check')
        self.assertTrue(body.startswith('Needs attention: Unraid backup stale; parity disk: 3 pending; Active alert: Orange Pi running hot'))
        self.assertIn('unknown', a.digest_text(now, None, None, None, [])[1])

    def test_smart_checks_failed_test_and_overdue_only_after_settling(self):
        now = 1792700000
        disk = {'device': 'sdb', 'role': 'parity', 'model': 'HGST', 'rotational': True, 'running_remaining_pct': None,
                'last_extended': {'result': 'Completed: read failure', 'at_hours': 100, 'hours_ago': 6500}}
        new = a.smart_checks({'scheduler_installed_at': now - 3600, 'disks': [disk]}, now)
        self.assertTrue(new['smart-test:sdb'][0]); self.assertNotIn('smart-overdue:sdb', new)
        old = a.smart_checks({'scheduler_installed_at': now - 10 * 86400, 'disks': [dict(disk, last_extended=dict(disk['last_extended'], result='Completed without error'))]}, now)
        self.assertFalse(old['smart-test:sdb'][0]); self.assertTrue(old['smart-overdue:sdb'][0])
        self.assertEqual(a.smart_checks(None, now), {})
        launches = {'scheduler_installed_at': now - 10 * 86400, 'launches': {'sdb': {'ok': False, 'kind': 'extended', 'at': now, 'message': 'Device busy'}},
                    'disks': [dict(disk, last_extended=None)]}
        out = a.smart_checks(launches, now)
        self.assertTrue(out['smart-launch:sdb'][0]); self.assertIn('Device busy', out['smart-launch:sdb'][2])
        self.assertTrue(out['smart-overdue:sdb'][0])  # no test ever recorded, after the grace period

    def test_nightly_alerts_only_after_two_failed_nights_and_digest_line(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            h = Path(d) / 'h.json'
            self.assertFalse(a.nightly_check({'status': 'failed', 'local_date': '2026-10-22', 'error': 'X'}, h)['nightly-failing'][0])
            self.assertTrue(a.nightly_check({'status': 'failed', 'local_date': '2026-10-23', 'error': 'X'}, h)['nightly-failing'][0])
            self.assertFalse(a.nightly_check({'status': 'complete', 'local_date': '2026-10-24'}, h)['nightly-failing'][0])
            self.assertEqual(a.nightly_check({'status': 'running', 'local_date': '2026-10-25'}, h), {})
        n = {'status': 'complete', 'model_label': 'Gemma 4 12B \u00b7 A310 + RAM', 'findings': [1, 2], 'skipped_groups': [1], 'evidence': {'distinct_groups': 3}, 'fallback_reason': None}
        body = a.digest_text(1792700000, None, None, None, [], n)[1]
        self.assertIn('Nightly review: 3 log groups, 2 explained on Gemma 4 12B, 1 skipped', body)
        title, body, problems = a.digest_text(1792700000, None, None, None, [], {'status': 'failed', 'error': 'TimeoutError'})
        self.assertIn('Nightly log review failed', problems)

    def test_restore_check_recent_snapshots_and_event_log(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            r = Path(d) / 'rt.json'
            self.assertEqual(a.restore_test_check(1000, r), {})
            r.write_text(json.dumps({'finished_at': 0, 'checks': [{'label': 'Photos', 'ok': False, 'detail': '18 of 20 match'}, {'label': 'Configs', 'ok': None, 'detail': 'Could not run'}]}))
            out = a.restore_test_check(41 * 86400, r)
            self.assertTrue(out['restore-test'][0]); self.assertIn('Photos: 18 of 20', out['restore-test'][2]); self.assertIn('Configs: Could not run', out['restore-test'][2])
            self.assertTrue(out['restore-overdue'][0])
            ev = Path(d) / 'ev.jsonl'
            a.log_event('Disk hot', 'sdb 60 C', False, 1000, ev)
            self.assertEqual(json.loads(ev.read_text())['title'], 'Disk hot')
        snaps = [{'time': '2026-10-22T08:08:32Z', 'tags': ['unraid']}, {'time': '2026-10-21T08:08:32Z', 'tags': ['unraid']}]
        rec = a.recent_by_tag(snaps)['unraid']
        self.assertEqual(len(rec), 2); self.assertGreater(rec[0], rec[1])

    def test_restore_check_incomplete_report_is_not_a_pass(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            r = Path(d) / 'rt.json'
            r.write_text(json.dumps({'finished_at': 1000, 'checks': [
                {'label': 'Photos', 'ok': None, 'detail': 'Could not run: restic unavailable'}]}))
            out = a.restore_test_check(1001, r)
            self.assertTrue(out['restore-test'][0])
            self.assertEqual(out['restore-test'][1], 'Off-site restore test incomplete')
            self.assertIn('restic unavailable', out['restore-test'][2])
            r.write_text(json.dumps({'finished_at': 1000, 'checks': []}))
            out = a.restore_test_check(1001, r)
            self.assertTrue(out['restore-test'][0])
            self.assertIn('No checks recorded', out['restore-test'][2])

    def test_config_backup_check_and_header_encoding(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'last'
            self.assertEqual(a.config_backup_check(1000, f), {})
            f.write_text('0')
            self.assertTrue(a.config_backup_check(37 * 3600, f)['config-backup'][0])
        self.assertEqual(a.header_text('Plain title'), 'Plain title')
        self.assertTrue(a.header_text('Orange Pi 75 °C · hot').startswith('=?UTF-8?B?'))
        self.assertIn('120 words', a.why_prompt('Disk full', '97% used'))

    def test_restore_drill_passes_when_only_a_non_required_target_fails(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            self.assertEqual(a.restore_drill_check(1000, p), {})   # no report yet: never run, not a failure
            p.write_text(json.dumps({'ok': True, 'timestamp': 0, 'targets': [
                {'target': 'router-config', 'required': True, 'passed': True, 'detail': '5 key files present'},
                {'target': 'pihole-rsync-archive', 'required': False, 'passed': False, 'detail': 'job looks retired'}]}))
            out = a.restore_drill_check(2 * 86400, p)
            self.assertFalse(out['restore-drill'][0], 'a retired job must not alert')
            self.assertFalse(out['restore-drill-overdue'][0])
            self.assertEqual(a.restore_drill_check(34 * 86400, p)['restore-drill-overdue'][0], False)

    def test_restore_drill_alerts_on_a_failed_target_with_its_detail(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            p.write_text(json.dumps({'ok': False, 'timestamp': 0, 'targets': [
                {'target': 'vzdump-stream', 'required': True, 'passed': False, 'detail': 'zstd -t failed'},
                {'target': 'caddy-config', 'required': True, 'passed': False, 'detail': 'braces do not balance'},
                {'target': 'router-config', 'required': True, 'passed': True, 'detail': 'ok'}]}))
            out = a.restore_drill_check(2 * 86400, p)
            self.assertTrue(out['restore-drill'][0])
            self.assertIn('vzdump-stream: zstd -t failed', out['restore-drill'][2])
            self.assertIn('caddy-config: braces do not balance', out['restore-drill'][2])
            self.assertNotIn('router-config', out['restore-drill'][2])
            self.assertEqual(out['restore-drill'][3], 4)
            self.assertFalse(out['restore-drill-overdue'][0], 'a fresh failed drill is not also overdue')

    def test_restore_drill_alerts_when_the_report_goes_stale(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            p.write_text(json.dumps({'ok': True, 'timestamp': 0, 'targets': [{'target': 'kuma', 'required': True, 'passed': True}]}))
            out = a.restore_drill_check(36 * 86400, p)
            self.assertTrue(out['restore-drill-overdue'][0])
            self.assertIn('36 days ago', out['restore-drill-overdue'][2])
            self.assertFalse(out['restore-drill'][0], 'a stale but passing report is only overdue')
            p.write_text('{not json')
            out = a.restore_drill_check(36 * 86400, p)
            self.assertTrue(out['restore-drill'][0])
            self.assertEqual(out['restore-drill'][1], 'Backup restore drill report unavailable')
            self.assertIn('missing or unreadable', out['restore-drill'][2])

    def test_restore_drill_missing_report_after_valid_report_alerts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            p.write_text(json.dumps({'ok': True, 'timestamp': 1000, 'targets': [
                {'target': 'router-config', 'required': True, 'passed': True}]}))
            self.assertFalse(a.restore_drill_check(1001, p)['restore-drill'][0])
            p.unlink()
            out = a.restore_drill_check(1002, p)
            self.assertTrue(out['restore-drill'][0])
            self.assertIn('missing or unreadable', out['restore-drill'][2])

    def test_restore_drill_first_report_has_grace_period(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            self.assertEqual(a.restore_drill_check(1000, p), {})
            out = a.restore_drill_check(1000 + 36 * 86400, p)
            self.assertTrue(out['restore-drill-overdue'][0])
            self.assertIn('No valid restore drill report', out['restore-drill-overdue'][2])

    def test_restore_drill_rejects_inconsistent_reports(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'last.json'
            targets = [{'target': name, 'required': True, 'passed': True} for name in a.DRILL_REQUIRED_TARGETS]
            p.write_text(json.dumps({'ok': True, 'timestamp': 1000, 'targets': targets}))
            self.assertFalse(a.restore_drill_check(1001, p)['restore-drill'][0])
            p.write_text(json.dumps({'ok': True, 'timestamp': 1002, 'targets_total': 2,
                                     'targets_required': len(targets), 'targets': targets}))
            out = a.restore_drill_check(1003, p)
            self.assertTrue(out['restore-drill'][0])
            self.assertIn('targets_total', out['restore-drill'][2])
            incomplete = targets[:-1]
            p.write_text(json.dumps({'ok': True, 'timestamp': 1004, 'targets_total': len(incomplete),
                                     'targets_required': len(incomplete), 'targets_passed': len(incomplete),
                                     'targets_failed_required': 0, 'targets': incomplete}))
            out = a.restore_drill_check(1005, p)
            self.assertTrue(out['restore-drill'][0])
            self.assertIn('required target set mismatch', out['restore-drill'][2])
            self.assertIn('missing:', out['restore-drill'][2])

class SnapshotsDueTests(unittest.TestCase):
    def test_refreshes_after_a_backup_or_while_stale(self):
        from homelab_alerts import snapshots_due
        now = 1_000_000
        fresh = {'checked_at': now - 60, 'latest': {t: now - 3600 for t in ('photos', 'proxmox', 'unraid', 'configs')}}
        self.assertFalse(snapshots_due(fresh, now))
        self.assertTrue(snapshots_due(fresh, now, last_success=now - 10))
        self.assertTrue(snapshots_due(dict(fresh, latest=dict(fresh['latest'], unraid=now - 31 * 3600)), now))
        self.assertTrue(snapshots_due(dict(fresh, checked_at=now - 1800), now))
        self.assertTrue(snapshots_due(None, now))


class SnoozeAndEngineTests(unittest.TestCase):
    def test_snooze_holds_new_alerts_until_it_ends(self):
        cur = {'x': (True, 'T', 'd', 4), 'y': (False, 'Y', 'd', 3)}
        prev = {'y': {'count': 3, 'alerted': True}}
        _, st = a.transitions(prev, cur)
        sends, st = a.transitions(st, cur)
        self.assertEqual(sorted(x[1] for x in sends), ['down'])
        kept = a.hold_for_maintenance(sends, st, True)
        self.assertEqual(kept, []); self.assertFalse(st['x']['alerted'])
        sends, st = a.transitions(st, cur)  # snooze over, still bad: alerts on the next run
        self.assertEqual([x[:2] for x in a.hold_for_maintenance(sends, st, False)], [('x', 'down')])

    def test_snooze_still_sends_recoveries_and_quiet_recovery_sends_nothing(self):
        st = {'x': {'count': 3, 'alerted': True}, 'z': {'count': 5, 'alerted': False}}
        sends, st = a.transitions(st, {'x': (False, 'T', 'd', 4), 'z': (False, 'Z', 'd', 4)})
        self.assertEqual([x[:2] for x in a.hold_for_maintenance(sends, st, True)], [('x', 'up')])

    def test_broker_down_is_its_own_check(self):
        self.assertTrue(a.broker_check(ok=lambda: False)['broker-down'][0])
        self.assertFalse(a.broker_check(ok=lambda: True)['broker-down'][0])

    def test_gpu_spill_check(self):
        def live(util, power, model='qwen3.8-27b-uncensored', active=True, age=2):
            return lambda: {'gpu': {'latest': {'utilization_pct': util, 'power_w': power, 'observed_at': 1000 - age}},
                            'is_active': active, 'active_model': model}
        self.assertTrue(a.gpu_spill_check(live(100, 85), now=1000)['gpu-spill'][0])
        self.assertFalse(a.gpu_spill_check(live(100, 290), now=1000)['gpu-spill'][0])           # normal generation
        self.assertFalse(a.gpu_spill_check(live(100, 85, active=False), now=1000)['gpu-spill'][0])  # idle resets
        self.assertFalse(a.gpu_spill_check(live(100, 95, model='qwen3.8-flash-basalt'), now=1000)['gpu-spill'][0])  # Basalt is RAM-bound
        self.assertEqual(a.gpu_spill_check(live(100, 85, age=120), now=1000), {})               # stale sample: no change
        self.assertEqual(a.gpu_spill_check(lambda: 1 / 0, now=1000), {})                         # dashboard down: no change

    def test_engines_only_checked_while_pc_awake(self):
        self.assertEqual(a.ai_engine_checks(awake=lambda: False), {})
        c = a.ai_engine_checks(awake=lambda: True, basalt_ok=lambda: True, llama_ok=lambda: True, game=lambda: False, kv_ok=lambda: True)
        self.assertFalse(c['llama-down'][0]); self.assertEqual(sorted(c), ['basalt-down', 'kvllama-down', 'llama-down'])  # three engines, no more

    def test_llama_down_only_when_no_game_and_unknown_is_skipped(self):
        down = lambda **k: a.ai_engine_checks(awake=lambda: True, basalt_ok=lambda: True, llama_ok=lambda: False, kv_ok=lambda: True, **k)
        self.assertTrue(down(game=lambda: False)['llama-down'][0])
        self.assertFalse(down(game=lambda: True)['llama-down'][0])
        self.assertNotIn('llama-down', down(game=lambda: None))

    def test_kvllama_down_only_when_no_game_and_unknown_is_skipped(self):
        down = lambda **k: a.ai_engine_checks(awake=lambda: True, basalt_ok=lambda: True, llama_ok=lambda: True, kv_ok=lambda: False, **k)
        self.assertTrue(down(game=lambda: False)['kvllama-down'][0])
        self.assertFalse(down(game=lambda: True)['kvllama-down'][0])
        self.assertNotIn('kvllama-down', down(game=lambda: None))
        up = a.ai_engine_checks(awake=lambda: True, basalt_ok=lambda: True, llama_ok=lambda: True, kv_ok=lambda: True, game=lambda: False)
        self.assertFalse(up['kvllama-down'][0])


class EnergyDigestTests(unittest.TestCase):
    def test_energy_line(self):
        y = {'kwh': 3.14, 'cost': 1.129, 'covered_hours': 24, 'devices': {'pc': 1.21, 'router': 0.29}}
        self.assertEqual(a.energy_line({'yesterday': y}), 'Energy yesterday: 3.1 kWh, $1.13 (gaming PC 1.2 kWh)')
        self.assertEqual(a.energy_line({'yesterday': dict(y, cost=None, covered_hours=12.2, devices={})}), 'Energy yesterday: 3.1 kWh, readings for 12 of 24 h')
        for bad in (None, {}, {'yesterday': None}, {'yesterday': {'kwh': None}}, []):
            self.assertIsNone(a.energy_line(bad))


class StagedDigestTests(unittest.TestCase):
    """The morning digest gets one line when the dashboard repo is ahead of what was deployed."""
    NOW = 1792700000

    def body(self, staged):
        fresh = {k: self.NOW - 3600 for k in a.SOURCES}
        return a.digest_text(self.NOW, None, {'staged': staged}, fresh, [])[1]

    def test_two_commits_and_two_drifted_files_get_one_line(self):
        body = self.body({'available': True, 'deployed_sha': 'aaa111', 'head': 'bbb222', 'count': 2,
                          'commits': [{'sha': 'bbb222', 'subject': 'x'}, {'sha': 'aaa111', 'subject': 'y'}],
                          'drift': ['homelab-update', 'homelab-alerts']})
        self.assertIn('Dashboard: 2 commits staged + live homelab-update, homelab-alerts differ from repo — not deployed yet', body)
        self.assertEqual(body.count('Dashboard:'), 1)

    def test_singular_commit_and_single_drift_wording(self):
        self.assertIn('Dashboard: 1 commit staged — not deployed yet', self.body({'available': True, 'count': 1, 'commits': [], 'drift': []}))
        self.assertIn('Dashboard: live homelab-alerts differs from repo — not deployed yet',
                      self.body({'available': True, 'count': 0, 'commits': [], 'drift': ['homelab-alerts']}))

    def test_says_nothing_when_in_sync_or_unrecorded(self):
        self.assertNotIn('Dashboard:', self.body({'available': True, 'deployed_sha': 'x', 'head': 'x', 'count': 0, 'commits': [], 'drift': []}))
        self.assertNotIn('Dashboard:', self.body({'available': False, 'reason': 'no-record'}))
        self.assertNotIn('Dashboard:', self.body(None))

    def test_staged_line_is_not_a_problem(self):
        fresh = {k: self.NOW - 3600 for k in a.SOURCES}
        title, body, problems = a.digest_text(self.NOW, None, {'staged': {'available': True, 'count': 3, 'commits': [], 'drift': []}}, fresh, [])
        self.assertEqual((title, problems), ('Homelab: all good', []))
        self.assertIn('3 commits staged', body)


class StateFileTests(unittest.TestCase):
    def test_corrupt_or_missing_state_starts_fresh_and_writes_are_atomic(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, patch.object(a, 'STATE', Path(d) / 'state.json'):
            self.assertEqual(a.read_state(), {})                       # missing
            a.STATE.write_text('{"x": {"alerted": tr')                 # killed mid-write
            self.assertEqual(a.read_state(), {})
            a.write_json(a.STATE, {'k': 1})
            self.assertEqual(a.read_state(), {'k': 1}); self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ['state.json'])


class NtfyHeaderTests(unittest.TestCase):
    def sent(self, *args, **kw):
        with patch.object(a, 'topic', return_value='t'), patch.object(a.urllib.request, 'urlopen') as op:
            a.send(*args, **kw)
        return op.call_args.args[0]

    def test_problem_opens_its_page_has_why_and_snooze_and_a_stable_id(self):
        r = self.sent('down', 'Drive warning', 'sdb', 4, key='smart-test:sdb')
        h = {k.lower(): v for k, v in r.header_items()}
        self.assertEqual(h['click'], 'homelab://view/storage')
        self.assertEqual(h['x-sequence-id'], 'smart-test-sdb')
        self.assertIn('Ask AI', h['actions']); self.assertIn('Snooze 2 h', h['actions'])
        self.assertIn("headers.X-Dashboard-Action=1", h['actions']); self.assertIn("body='{\"minutes\":120}'", h['actions'])
        up = {k.lower(): v for k, v in self.sent('up', 'Drive warning', 'ok', 2, key='smart-test:sdb').header_items()}
        self.assertEqual(up['x-sequence-id'], 'smart-test-sdb'); self.assertNotIn('actions', up)  # recovery replaces it

    def test_pages_and_digest_without_key(self):
        self.assertEqual([a.page_for(k) for k in ('basalt-down', 'units:memos', 'cloud-unraid', 'homepage-stale', None)],
                         ['ai', 'fleet', 'infra', 'overview', 'overview'])
        h = {k.lower(): v for k, v in self.sent('info', 'Morning', 'x', 2).header_items()}
        self.assertNotIn('click', h); self.assertNotIn('x-sequence-id', h)


class PageMapTests(unittest.TestCase):
    def test_renamed_pages_point_at_live_views(self):
        expect = {'nightly-': 'infra', 'docker:': 'fleet', 'units:': 'fleet', 'mount:': 'fleet', 'pi-': 'fleet',
                  'cloud-': 'infra', 'config-backup': 'infra', 'restore-': 'infra', 'updates-': 'updates'}
        for prefix, page in expect.items():
            self.assertEqual(a.page_for(prefix), page)

    def test_every_page_the_alerts_can_open_is_allowed_by_the_app(self):
        # ANDROID_ALLOWED is parsed out of src/app.jsx, so this fails if the alert pages and the app allowlist drift.
        src = (Path(__file__).parent.parent / 'src' / 'app.jsx').read_text()
        views = re.findall(r"'([a-z]+)'", re.search(r'const VIEWS=\[(.*?)\]', src).group(1))
        extra = re.findall(r"'([^']+)'", re.search(r'const ANDROID_ALLOWED=new Set\(\[\.\.\.VIEWS,(.*?)\]\)', src).group(1))
        allowed = set(views) | set(extra)
        self.assertTrue(allowed, 'VIEWS / ANDROID_ALLOWED not found in src/app.jsx')
        for page in {p for _, p in a.PAGES} | {'overview'}:
            self.assertIn(page, allowed)

    def test_every_page_the_alerts_can_open_survives_the_android_app(self):
        # The app (homelab-android MainActivity, v1.10) passes only uri.getLastPathSegment() and only these names;
        # 'ops/logs' would arrive as 'logs' and the tap would do nothing.
        app_pages = {'overview', 'services', 'ai', 'media', 'network', 'fleet', 'storage', 'infra', 'updates'}
        for page in {p for _, p in a.PAGES} | {'overview'}:
            self.assertNotIn('/', page)
            self.assertIn(page, app_pages)


class CertTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory(); self.key = Path(self.dir.name) / 'ca.txt'
    def tearDown(self):
        self.dir.cleanup()
    def run_checks(self, chains, now=1000):
        return a.cert_checks(now, names=list(chains), chain=chains.get, key_file=self.key)

    def test_healthy_then_stuck_renewal_is_one_grouped_alert(self):
        good = [(1000 + 8 * 3600, 'LEAF'), (1000 + 5 * 86400, 'ROOT1')]
        c = self.run_checks({'a.lan': good, 'b.lan': good})
        self.assertFalse(c['lan-certs'][0]); self.assertFalse(c['lan-ca'][0]); self.assertEqual(self.key.read_text(), 'ROOT1')
        self.assertEqual(c['lan-certs'][2], '')  # healthy: no dangling detail
        c = self.run_checks({'a.lan': [(1000 + 3600, 'LEAF'), good[1]], 'b.lan': [], 'c.lan': good})
        self.assertTrue(c['lan-certs'][0]); self.assertIn('a.lan: expires in 1.0 h', c['lan-certs'][2]); self.assertIn('b.lan: no certificate', c['lan-certs'][2])

    def test_caddy_down_and_root_change(self):
        self.assertEqual(self.run_checks({'a.lan': [], 'b.lan': []})['lan-certs'][1], 'HTTPS on *.lan is down')
        self.key.write_text('ROOT1')
        c = self.run_checks({'a.lan': [(1000 + 8 * 3600, 'L'), (1000 + 5 * 86400, 'ROOT2')]})
        self.assertTrue(c['lan-ca'][0]); self.assertIn('new root CA', c['lan-ca'][2])
        c = self.run_checks({'a.lan': [(1000 + 8 * 3600, 'L'), (1000 + 3600, 'ROOT1')]})
        self.assertTrue(c['lan-ca'][0]); self.assertIn('intermediate', c['lan-ca'][2])

    def test_no_names_means_no_check(self):
        self.assertEqual(a.cert_checks(1000, names=[], key_file=self.key), {})


class BasaltAlertTests(unittest.TestCase):
    def check(self, **k):
        base = dict(awake=lambda: True, llama_ok=lambda: True,
                    kv_ok=lambda: True, game=lambda: False)
        base.update(k)
        return a.ai_engine_checks(**base)

    def test_up_is_no_alert(self):
        self.assertFalse(self.check(basalt_ok=lambda: True)['basalt-down'][0])

    def test_down_once_is_no_alert_down_twice_is_the_alert(self):
        cur = {'basalt-down': (True, 'Flash Smart is not running', 'd', 3)}
        s1, st = a.transitions({}, cur); self.assertEqual(s1, [])
        s2, st = a.transitions(st, cur); self.assertEqual([x[1] for x in s2], ['down'])
        self.assertEqual(a.transitions(st, cur)[0], [])

    def test_pc_asleep_is_no_alert(self):
        self.assertEqual(self.check(awake=lambda: False, basalt_ok=lambda: False), {})

    def test_game_pause_is_no_alert_and_unknown_game_is_skipped(self):
        self.assertFalse(self.check(basalt_ok=lambda: False, basalt_task=lambda: True, game=lambda: True)['basalt-down'][0])
        self.assertNotIn('basalt-down', self.check(basalt_ok=lambda: False, basalt_task=lambda: True, game=lambda: None))
        down = self.check(basalt_ok=lambda: False, basalt_task=lambda: True, game=lambda: False)
        self.assertTrue(down['basalt-down'][0]); self.assertEqual(down['basalt-down'][3], 3)

    def test_not_expected_is_skipped(self):
        # no task and never answered before: a silent :8090 is not a problem (e.g. before the trial or after it ends)
        self.assertNotIn('basalt-down', self.check(basalt_ok=lambda: False, basalt_task=lambda: False))
        self.assertNotIn('basalt-down', self.check(basalt_ok=lambda: False, basalt_task=lambda: None, basalt_seen_up=False))

    def test_seen_up_keeps_it_expected_only_when_the_pc_cannot_be_asked(self):
        self.assertTrue(self.check(basalt_ok=lambda: False, basalt_task=lambda: None, basalt_seen_up=True)['basalt-down'][0])

    def test_disabled_or_removed_task_means_retired(self):
        # Flash retired 19 Dec 2026: task disabled (reported as TASK=no); an old seen_up must not keep alerting
        self.assertNotIn('basalt-down', self.check(basalt_ok=lambda: False, basalt_task=lambda: False, basalt_seen_up=True))

    def test_seen_up_is_recorded_only_on_healthy_runs(self):
        s, st = a.transitions({}, {'basalt-down': (True, 'T', 'd', 3)}); self.assertFalse(st['basalt-down']['seen_up'])
        s, st = a.transitions(st, {}); self.assertFalse(st['basalt-down']['seen_up'])  # vanished: state kept
        s, st = a.transitions(st, {'basalt-down': (False, 'T', 'd', 3)}); self.assertTrue(st['basalt-down']['seen_up'])
        s, st = a.transitions(st, {'basalt-down': (True, 'T', 'd', 3)}); self.assertTrue(st['basalt-down']['seen_up'])  # stays remembered

    def test_page_click_and_manual_snooze(self):
        self.assertEqual(a.page_for('basalt-down'), 'ai')
        sends, st = a.transitions({'basalt-down': {'count': 2, 'alerted': True, 'seen_up': True}}, {'basalt-down': (True, 'T', 'd', 3)})
        self.assertEqual(a.hold_for_maintenance(sends, st, True), [])  # manual pause holds new alerts, as for every other alert


class BasaltTaskExistsTests(unittest.TestCase):
    def parse(self, stdout):
        with unittest.mock.patch('subprocess.run', return_value=type('R', (), {'stdout': stdout, 'returncode': 0})()):
            return a.basalt_task_exists()

    def test_parses_pcps_output(self):
        self.assertIs(self.parse("TASK=yes\r\n"), True)
        self.assertIs(self.parse("TASK=no\r\n"), False)
        self.assertIsNone(self.parse("error: not connected\r\n"))
        import subprocess as sp
        with unittest.mock.patch('subprocess.run', side_effect=sp.TimeoutExpired('pcps', 30)):
            self.assertIsNone(a.basalt_task_exists())


class CpuHogTests(unittest.TestCase):
    """SPEC-cpu-hog-alerts-20261209: delta CPU between 5-minute runs, not ps %cpu lifetime averages."""

    def proc(self, pid=100, start=1, cpu=0.0, scope='proxmox', cmd='sleep 3600', tty=1):
        return (pid, start, cpu, tty, cmd, scope)

    def streak(self, state, samples, step):
        return a.cpu_hog_streaks(samples, state, step * 300)

    def test_normal_daemon_high_cumulative_cpu_low_rate_never_alerts(self):
        state, hogs = {}, {}
        for i in range(1, 30):  # a daemon that already burned 100 CPU-hours, now at 1% of a core
            hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=360000 + i * 3)]}, i)
        self.assertEqual(hogs, {})

    def test_hot_under_two_hours_is_quiet_then_alerts_at_two_hours(self):
        state, hogs = {}, {}
        for i in range(1, 27):  # 100% of a core every 300 s: hot measured from run 2 (t=600), alerts at t=7800
            hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=i * 300)]}, i)
            if i < 26:
                self.assertEqual(hogs, {}, f'alerted too early at run {i}')
        scope, pid, pct, dur, cmd, tty = hogs['proxmox'][0]
        self.assertEqual((scope, pid, pct, round(dur, 1), tty), ('proxmox', 100, 100, 2.0, 1))
        entry = state['procs']['proxmox:100:1']  # the culprit is stored for consumers (fleet cards): tagged, redacted
        self.assertEqual((entry['scope'], entry['cmd']), ('proxmox', 'sleep 3600'))

    def test_brief_one_run_dip_below_fifty_keeps_the_streak(self):
        state = {}
        for i in range(1, 31):
            state_entry = {'proxmox': [self.proc(cpu=i * 300)]}
            if i == 20:
                state_entry = {'proxmox': [self.proc(cpu=19 * 300 + 90)]}  # one run at 30%
            hogs, state = self.streak(state, state_entry, i)
        key = 'proxmox:100:1'
        self.assertIsNotNone(state['procs'][key]['hot_since'], 'a single cool run must not clear the streak')
        self.assertTrue(hogs.get('proxmox'))

    def test_two_consecutive_cool_runs_reset(self):
        state = {}
        for i in range(1, 11):
            cpu = i * 300 if i not in (9, 10) else 8 * 300 + 90
            hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=cpu)]}, i)
        self.assertIsNone(state['procs']['proxmox:100:1']['hot_since'])
        self.assertEqual(hogs, {})

    def test_pid_reuse_with_a_new_starttime_is_a_new_process(self):
        state = {}
        for i in range(1, 31):  # pid 100 (starttime 1) hot for hours, alerting
            hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=i * 300)]}, i)
        self.assertTrue(hogs.get('proxmox'))
        # it exits; a new process reuses pid 100 with a huge lifetime CPU total but a new starttime
        hogs, state = self.streak(state, {'proxmox': [self.proc(start=2, cpu=500000)]}, 31)
        self.assertEqual(hogs, {}, 'PID reuse must not inherit the old streak or ps-style cumulative CPU')
        self.assertNotIn('proxmox:100:1', state['procs'])

    def test_a_long_gap_rebaselines_instead_of_rate(self):
        state = {}
        for i in range(1, 11):
            hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=i * 300)]}, i)
        hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=10 * 300 + 300 * 13)]}, 24)  # dt = 13 runs
        self.assertIsNone(state['procs']['proxmox:100:1']['hot_since'])
        self.assertEqual(hogs, {})

    def test_ignored_keys_never_alert(self):
        orig, a.CPU_HOG_IGNORE = a.CPU_HOG_IGNORE, {'proxmox:100:1'}
        try:
            state, hogs = {}, {}
            for i in range(1, 40):
                hogs, state = self.streak(state, {'proxmox': [self.proc(cpu=i * 300)]}, i)
            self.assertEqual(hogs, {})
        finally:
            a.CPU_HOG_IGNORE = orig

    def test_unreachable_host_is_omitted_and_exit_sends_a_recovery(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'cpu-hogs.json'
            for i in range(1, 30):
                hot = {'unraid': [self.proc(scope='unraid', cmd='./miner', cpu=i * 300)], 'proxmox': [self.proc()]}
                checks = a.cpu_hog_checks(i * 300, hot, p)
                self.assertIn('cpu-hog:unraid', checks)
            self.assertTrue(checks['cpu-hog:unraid'][0])
            # Unraid unreachable next run: its key is omitted - no false alert, no false recovery
            checks = a.cpu_hog_checks(30 * 300, {'proxmox': [self.proc()]}, p)
            self.assertNotIn('cpu-hog:unraid', checks)
            # hog killed on a reachable Unraid: bad again on two runs, then the recovery via transitions()
            sends, st = a.transitions({}, {'cpu-hog:unraid': (True, 'T', 'd', 3)})
            sends, st = a.transitions(st, {'cpu-hog:unraid': (True, 'T', 'd', 3)})
            self.assertEqual([x[1] for x in sends], ['down'])
            checks = a.cpu_hog_checks(31 * 300, {'unraid': [], 'proxmox': [self.proc()]}, p)
            self.assertFalse(checks['cpu-hog:unraid'][0])
            sends, st = a.transitions(st, checks)
            self.assertEqual([x[1] for x in sends], ['up'])

    def test_alert_body_redacts_secrets_and_lists_scope_pid_pct_duration(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'cpu-hogs.json'
            for i in range(1, 27):  # ends at t=7800: the run that crosses the 2 h threshold
                hot = {'unraid': [self.proc(pid=42, scope='unraid', tty=0, cpu=i * 300,
                                            cmd='python3 --api-key abc123 run.py password=hunter2')]}
                checks = a.cpu_hog_checks(i * 300, hot, p)
            self.assertTrue(checks['cpu-hog:unraid'][0])
            bad, title, detail, prio = checks['cpu-hog:unraid']
            self.assertTrue(bad); self.assertEqual((title, prio), ('Runaway CPU hog on Unraid', 3))
            self.assertIn('unraid pid 42 100% for 2.0 h, no tty', detail)
            self.assertIn('--api-key REDACTED', detail)
            self.assertNotIn('abc123', detail)
            self.assertNotIn('hunter2', detail)
            stored = json.loads(p.read_text())['procs']['unraid:42:1']  # the stored culprit is redacted too
            self.assertEqual(stored['scope'], 'unraid')
            self.assertIn('--api-key REDACTED', stored['cmd'])
            self.assertNotIn('abc123', stored['cmd'])
        self.assertEqual(a.page_for('cpu-hog:unraid'), 'fleet')

    def test_redact_cmdline_forms(self):
        out = a.redact_cmdline('curl -H "Authorization: Bearer tok99" --token xyz --user bob https://x')
        self.assertNotIn('xyz', out); self.assertIn('--token REDACTED', out)
        out = a.redact_cmdline('env GITHUB_TOKEN=ghp_secret git push')
        self.assertNotIn('ghp_secret', out); self.assertIn('GITHUB_TOKEN=REDACTED', out)
        self.assertEqual(a.redact_cmdline('python3 -m http.server'), 'python3 -m http.server')


if __name__ == '__main__':
    unittest.main()


class NightlyActTests(unittest.TestCase):
    def report(self):
        return {'status': 'complete', 'local_date': '2026-11-14',
                'evidence': {'groups': [{'id': 'a1', 'host': 'unraid'}, {'id': 'b2', 'host': 'proxmox'}]},
                'findings': [{'group_id': 'a1', 'verdict': 'act', 'interpretation': 'Disk sdc pending sectors rising.', 'next': 'Back up and replace sdc.'},
                             {'group_id': 'b2', 'verdict': 'watch', 'interpretation': 'x', 'next': 'y'},
                             {'group_id': 'b2', 'verdict': 'act', 'repeated': True, 'interpretation': 'old', 'next': ''}]}

    def test_message_lists_only_new_act(self):
        title, body = a.nightly_act_message(self.report())
        self.assertEqual(title, 'Nightly review: 1 to act on')
        self.assertIn('unraid: Disk sdc pending sectors rising.', body)
        self.assertIn('Fix prompt (paste into pi)', body)
        self.assertNotIn('old', body.split('Fix prompt')[0])

    def test_none_without_act_or_incomplete(self):
        r = self.report(); r['findings'] = r['findings'][1:2]
        self.assertIsNone(a.nightly_act_message(r))
        self.assertIsNone(a.nightly_act_message({'status': 'failed'}))

    def test_sent_once_per_date(self):
        import tempfile, pathlib
        calls = []
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'sent.json'
            # recent_fn stubbed: the default re-check calls the live syslog monitor, so the priority depended on
            # what the real logs said at test time (flaky; found by the 16 Nov audit). A failed re-check = push as before.
            nocheck = lambda gid, since: None
            self.assertTrue(a.nightly_act_notify(self.report(), path=p, sender=lambda *a, **k: calls.append(a), recent_fn=nocheck))
            self.assertFalse(a.nightly_act_notify(self.report(), path=p, sender=lambda *a, **k: calls.append(a), recent_fn=nocheck))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][3], 4)

    # --- item 4: live re-check before the act push ---

    def report_dated(self):
        r = self.report()
        r['evidence']['generated_at'] = 1794711600  # 2026-11-15 03:00 local, the snapshot time
        r['evidence']['window_end'] = 1794711600
        return r

    def test_recheck_still_happening_keeps_priority_and_says_so(self):
        calls = []
        fn = lambda gid, since: {'count': 7, 'error': False, 'files_scanned': 2, 'last_line': {'ts': 1794715000, 'line': 'x'}}
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(a.nightly_act_notify(self.report_dated(), path=Path(d) / 'sent.json',
                                                 sender=lambda *args, **k: calls.append(args), recent_fn=fn))
        title, body = a.nightly_act_message(self.report_dated(), a.act_group_status(self.report_dated(), fn))
        self.assertIn('still happening: 7 since', body)
        self.assertEqual(calls[0][3], 4)
        self.assertNotIn('not seen since', body)

    def test_recheck_cleared_still_pushes_at_priority_3(self):
        calls = []
        fn = lambda gid, since: {'count': 0, 'error': False, 'files_scanned': 2, 'last_line': None}
        r = self.report_dated()
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(a.nightly_act_notify(r, path=Path(d) / 'sent.json',
                                                 sender=lambda *args, **k: calls.append(args), recent_fn=fn))
        self.assertEqual(len(calls), 1, 'a cleared act is never dropped silently')
        self.assertEqual(calls[0][3], 3, 'quiet act drops to priority 3')
        self.assertIn('not seen since', calls[0][2])

    def test_recheck_failure_pushes_as_now(self):
        calls = []
        fn = lambda gid, since: None  # monitor unreachable
        r = self.report_dated()
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(a.nightly_act_notify(r, path=Path(d) / 'sent.json',
                                                 sender=lambda *args, **k: calls.append(args), recent_fn=fn))
        self.assertEqual(calls[0][3], 4, 'a failed re-check must not quiet the alert')
        self.assertNotIn('not seen since', calls[0][2], 'a failed re-check is not "it stopped"')
        self.assertNotIn('still happening', calls[0][2], 'a failed re-check claims nothing')

    def test_recheck_error_flag_is_not_cleared(self):
        # count 0 with error=True means the monitor could not read a file, not that the log is quiet.
        fn = lambda gid, since: {'count': 0, 'error': True, 'files_scanned': 1, 'last_line': None}
        status = a.act_group_status(self.report_dated(), fn)
        self.assertTrue(status['a1']['live'])
        title, body = a.nightly_act_message(self.report_dated(), status)
        self.assertNotIn('not seen since', body)

    def test_recheck_asks_since_the_snapshot_time_for_each_act_group(self):
        seen = []
        def fn(gid, since):
            seen.append((gid, since))
            return {'count': 1, 'error': False, 'files_scanned': 1, 'last_line': {'ts': since, 'line': 'x'}}
        a.nightly_act_message(self.report_dated(), a.act_group_status(self.report_dated(), fn))
        self.assertEqual(seen, [('a1', 1794711600)], 'only the new act finding, since the snapshot time')

    def test_recheck_incomplete_tail_is_not_cleared(self):
        # The re-check read only the tail and the tail's first timestamped line is already past
        # since, so lines between since and the tail were never read: count 0 here is a coverage
        # gap, not a quiet group. Treat it like a failed re-check: fail open, keep priority,
        # never say "not seen since".
        calls = []
        fn = lambda gid, since: {'count': 0, 'error': False, 'incomplete': True, 'files_scanned': 2, 'last_line': None}
        r = self.report_dated()
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(a.nightly_act_notify(r, path=Path(d) / 'sent.json',
                                                 sender=lambda *args, **k: calls.append(args), recent_fn=fn))
        self.assertEqual(len(calls), 1, 'an incomplete re-check never drops the act')
        self.assertEqual(calls[0][3], 4, 'an incomplete re-check does not quiet the alert')
        self.assertNotIn('not seen since', calls[0][2], 'an incomplete read is not "it stopped"')
        status = a.act_group_status(r, fn)
        self.assertTrue(status['a1']['live'])
        self.assertIsNone(status['a1']['count'], 'an incomplete count is not trustworthy')

    def test_recheck_that_raises_is_not_cleared(self):
        def fn(gid, since):
            raise RuntimeError('monitor died')
        status = a.act_group_status(self.report_dated(), fn)
        self.assertTrue(status['a1']['live'])

    def test_group_recent_returns_none_when_the_monitor_does_not_answer(self):
        self.assertIsNone(a.group_recent('', 1))  # no id, no call
        self.assertIsNone(a.group_recent('a1', 1, base='http://127.0.0.1:1', timeout=1))


class C200AlertTests(unittest.TestCase):
    """SPEC-c200-temps-20261203: the C200 has no other sender, so these thresholds are its only voice."""

    def probe(self, **over):
        out = {'online': True, 'ip': '192.168.0.5', 'disk_pct': 6, 'sda_temp_c': 48.0, 'sdb_temp_c': 46.0,
               'max_hdd_temp_c': 48.0, 'board_temp_c': 45.0, 'soc_temp_c': 71.8}
        out.update(over)
        return out

    def test_normal_readings_are_quiet(self):
        checks = a.c200_checks(self.probe())
        self.assertFalse(any(bad for bad, *_ in checks.values()), checks)
        self.assertEqual({k for k in checks}, {'c200-hdd-temp', 'c200-soc-temp', 'c200-disk'})

    def test_52_is_a_warning_and_60_is_the_max_temp_alert(self):
        warm = a.c200_checks(self.probe(sda_temp_c=52.0, max_hdd_temp_c=52.0))
        self.assertTrue(warm['c200-hdd-temp'][0])
        self.assertEqual(warm['c200-hdd-temp'][3], 3)
        self.assertIn('sda 52 °C, sdb 46 °C', warm['c200-hdd-temp'][2])   # both drives named, as on the card
        hot = a.c200_checks(self.probe(sdb_temp_c=60.0, max_hdd_temp_c=60.0))
        self.assertEqual(hot['c200-hdd-temp'][1], 'C200 drive at max temp')
        self.assertEqual(hot['c200-hdd-temp'][3], 5)

    def test_soc_and_capacity_thresholds(self):
        self.assertFalse(a.c200_checks(self.probe(soc_temp_c=84.9))['c200-soc-temp'][0])
        hot = a.c200_checks(self.probe(soc_temp_c=85.0))['c200-soc-temp']
        self.assertTrue(hot[0])
        self.assertEqual(hot[3], 3)
        self.assertIn('board 45 °C', hot[2])
        self.assertFalse(a.c200_checks(self.probe(disk_pct=84))['c200-disk'][0])
        full = a.c200_checks(self.probe(disk_pct=85))['c200-disk']
        self.assertTrue((full[0], full[3]))
        self.assertIn('/mnt/data', full[2])

    def test_offline_or_missing_probe_says_nothing(self):
        # A failed probe is the fleet-staleness check's problem; a temperature alert would be a guess.
        self.assertEqual(a.c200_checks(None), {})
        self.assertEqual(a.c200_checks({'online': False, 'ip': '192.168.0.5'}), {})
        self.assertEqual(a.c200_checks({'online': True}), {})

    def test_a_sensor_that_did_not_report_does_not_become_zero(self):
        checks = a.c200_checks(self.probe(sda_temp_c=None, soc_temp_c=None))
        self.assertNotIn('c200-soc-temp', checks)
        self.assertNotIn('sda', checks['c200-hdd-temp'][2])

    def test_the_alert_opens_the_page_that_shows_the_reading(self):
        self.assertEqual(a.page_for('c200-hdd-temp'), 'storage')
        self.assertEqual(a.page_for('c200-soc-temp'), 'fleet')
        for key in ('c200-smart', 'c200-mirror', 'c200-btrfs-errors', 'c200-scrub'):
            self.assertEqual(a.page_for(key), 'storage', key)


class C200HealthAlertTests(unittest.TestCase):
    """SPEC-c200-health-20261204 Part 2: a dead mirror half, a failing disk, Btrfs error counters, the monthly scrub."""

    HEALTH_KEYS = {'c200-mirror', 'c200-smart', 'c200-btrfs-errors', 'c200-scrub'}

    def probe(self, **over):
        out = {'online': True, 'ip': '192.168.0.5', 'disk_pct': 11, 'sda_temp_c': 48.0, 'sdb_temp_c': 46.0,
               'max_hdd_temp_c': 48.0, 'board_temp_c': 46.0, 'soc_temp_c': 70.4,
               # What the probe measured live on 4 Dec 2026: both drives PASSED, 0 reallocated, mirror whole.
               'drives': {'sda': dict(smart_ok=True, reallocated=0, pending=0, uncorrectable=0, hours=39958,
                                      btrfs_errors=0, verdict='healthy'),
                          'sdb': dict(smart_ok=True, reallocated=0, pending=0, uncorrectable=0, hours=7207,
                                      btrfs_errors=0, verdict='healthy')},
               'mirror': dict(devices=2, missing=False, degraded=False),
               'scrub': dict(last_at=None, status=None, errors=0)}
        out.update(over)
        return out

    def drive(self, name='sda', **over):
        drives = {k: dict(v) for k, v in self.probe()['drives'].items()}
        drives[name].update(over)
        return self.probe(drives=drives)

    def test_a_healthy_c200_reports_every_check_and_stays_quiet(self):
        checks = a.c200_checks(self.probe())
        self.assertTrue(self.HEALTH_KEYS <= set(checks), sorted(checks))
        self.assertFalse(any(bad for bad, *_ in checks.values()), checks)
        self.assertEqual({checks[k][3] for k in self.HEALTH_KEYS}, {5, 4, 3})

    def test_a_missing_mirror_half_is_critical(self):
        for over in (dict(mirror=dict(devices=1, missing=True, degraded=True)),
                     dict(mirror=dict(devices=2, missing=True, degraded=False)),
                     dict(mirror=dict(devices=2, missing=False, degraded=True)),
                     dict(mirror=dict(devices=1, missing=False, degraded=False))):
            with self.subTest(over=over):
                mirror = a.c200_checks(self.probe(**over))['c200-mirror']
                self.assertTrue(mirror[0])
                self.assertEqual(mirror[3], 5)
                self.assertIn('/mnt/data', mirror[2])

    def test_smart_failure_pending_uncorrectable_and_reallocated_alert(self):
        for over in (dict(smart_ok=False), dict(pending=1), dict(uncorrectable=1),
                     dict(reallocated=a.C200_REALLOC_BASELINE + 1)):
            with self.subTest(over=over):
                smart = a.c200_checks(self.drive(**over))['c200-smart']
                self.assertTrue(smart[0], over)
                self.assertEqual(smart[3], 4)
                self.assertIn('sda', smart[2])
        quiet = a.c200_checks(self.drive(reallocated=a.C200_REALLOC_BASELINE))['c200-smart']
        self.assertFalse(quiet[0])
        self.assertIn('39958 power-on hours', quiet[2])   # the reading itself is in the notification

    def test_btrfs_error_counters_alert_per_device(self):
        self.assertTrue(a.c200_checks(self.drive('sdb', btrfs_errors=4))['c200-btrfs-errors'][0])
        bad = a.c200_checks(self.drive('sdb', btrfs_errors=4))['c200-btrfs-errors']
        self.assertEqual(bad[3], 4)
        self.assertIn('sdb: 4', bad[2])
        self.assertNotIn('sda', bad[2])
        self.assertFalse(a.c200_checks(self.drive(btrfs_errors=0))['c200-btrfs-errors'][0])

    def test_a_counter_the_probe_could_not_read_is_not_an_error(self):
        # A partial device-stats list leaves btrfs_errors None: no key, so no alert and no false recovery.
        checks = a.c200_checks(self.probe(drives={'sda': dict(smart_ok=True, reallocated=None, pending=None,
                                                             uncorrectable=None, hours=None, btrfs_errors=None,
                                                             verdict='unknown')}))
        self.assertNotIn('c200-btrfs-errors', checks)
        self.assertFalse(checks['c200-smart'][0])

    def test_scrub_alerts_on_errors_and_on_a_scrub_older_than_40_days(self):
        stale = a.c200_checks(self.probe(scrub=dict(last_at=time.time() - (a.C200_SCRUB_MAX_DAYS + 10) * 86400,
                                                    status='finished', errors=0)))['c200-scrub']
        self.assertTrue(stale[0])
        self.assertEqual(stale[3], 3)
        self.assertIn('days ago', stale[2])
        errors = a.c200_checks(self.probe(scrub=dict(last_at=time.time() - 3 * 86400, status='finished', errors=3)))
        self.assertTrue(errors['c200-scrub'][0])
        self.assertIn('3 error', errors['c200-scrub'][2])

    def test_a_recent_clean_scrub_a_running_scrub_and_no_scrub_at_all_are_quiet(self):
        recent = self.probe(scrub=dict(last_at=time.time() - 10 * 86400, status='finished', errors=0))
        self.assertFalse(a.c200_checks(recent)['c200-scrub'][0])
        running = self.probe(scrub=dict(last_at=time.time(), status='in progress', errors=0))
        self.assertFalse(a.c200_checks(running)['c200-scrub'][0])
        self.assertFalse(a.c200_checks(self.probe())['c200-scrub'][0])   # no scrub has run yet (Part 2 is new)

    def test_a_probe_without_the_health_fields_says_nothing_about_health(self):
        # The probe deployed before this change reports temperatures only; it must not raise drive alerts.
        temps = a.c200_checks({'online': True, 'ip': '192.168.0.5', 'disk_pct': 6, 'sda_temp_c': 53.0,
                               'sdb_temp_c': 50.0, 'max_hdd_temp_c': 53.0, 'board_temp_c': 48.0, 'soc_temp_c': 71.8})
        self.assertEqual(set(temps) & self.HEALTH_KEYS, set())

class DecodeRegressionTests(unittest.TestCase):
    def row(self, ctx, ms_step, gen_n=120, draft_n=120):
        # steps = draft_n/12 = 10; gen_tps = 1000*gen_n/ms_step/steps
        steps = draft_n / 12 if draft_n else 1
        return [ctx, 0, gen_n, 1000 * gen_n / ms_step / steps, draft_n]
    def check(self, rows):
        return a.decode_regression_checks(now=1700000000, fetch_rows=lambda e, s: rows)
    def test_normal_and_2x_at_50k(self):
        self.assertFalse(self.check([self.row(50000, 40.0)] * 6)["decode:glimmerexl3"][0])
        self.assertTrue(self.check([self.row(50000, 80.0)] * 6)["decode:glimmerexl3"][0])
    def test_threshold_is_more_than_35_percent_above_normal(self):
        self.assertFalse(self.check([self.row(0, 32.0 * 1.34)] * 6)["decode:glimmerexl3"][0])
        self.assertTrue(self.check([self.row(0, 32.0 * 1.36)] * 6)["decode:glimmerexl3"][0])
    def test_interpolation_and_clamp_above_219k(self):
        self.assertFalse(self.check([self.row(99000, 48.0 * 1.2)] * 6)["decode:glimmerexl3"][0])
        self.assertTrue(self.check([self.row(99000, 48.0 * 2)] * 6)["decode:glimmerexl3"][0])
        self.assertFalse(self.check([self.row(250000, 63.0 * 1.2)] * 6)["decode:glimmerexl3"][0])
        self.assertTrue(self.check([self.row(250000, 63.0 * 2)] * 6)["decode:glimmerexl3"][0])
    def test_too_few_rows_or_short_generations_are_silent(self):
        self.assertEqual(self.check([self.row(1000, 100.0)] * 4), {})
        self.assertEqual(self.check([self.row(1000, 100.0, gen_n=59)] * 6), {})
        self.assertEqual(self.check([self.row(1000, 100.0, draft_n=0)] * 6), {})
    def test_context_is_prompt_plus_cache(self):
        # 20k prompt + 30k cache = 50k (normal 40); 52 ms is 1.30x at 50k, but 1.48x at 20k alone.
        rows = [[20000, 30000, 120, 1000 * 120 / 52.0 / 10, 120]] * 6
        self.assertFalse(self.check(rows)["decode:glimmerexl3"][0])
        self.assertEqual(a.page_for("decode:glimmerexl3"), "ai")


class DvrAlertTests(unittest.TestCase):
    NOW = 1798126000  # 2026-12-24 15:26:40 UTC
    OK = {'ok': True, 'low_disk': False, 'disk_free_bytes': 3e12, 'disk_min_free_bytes': 2e11,
          'last_errors': [['x', 'recording 3 failed: http://host.invalid/live/user/pass/1.ts']]}

    def rec(self, **k):
        return dict(dict(id=1, timer_id=1, title='News', status='failed', start='2026-12-24T14:00:00.000Z',
                         end='2026-12-24T15:00:00.000Z', error='http://host.invalid/live/user/pass/1.ts'), **k)

    def check(self, recs=(), status=None):
        return a.dvr_check(self.NOW, lambda p: (status or self.OK) if p == '/api/status' else list(recs))

    def bad(self, *args, **k):
        return sorted(key for key, v in self.check(*args, **k).items() if v[0])

    def test_down_then_recovers(self):
        def dead(_):
            raise OSError('refused')
        down, state = a.dvr_check(self.NOW, dead), {}
        for _ in range(a.CONSECUTIVE):
            sends, state = a.transitions(state, down)
        self.assertEqual([(s[0], s[1]) for s in sends], [('dvr-down', 'down')])
        sends, state = a.transitions(state, self.check())
        self.assertEqual([(s[0], s[1]) for s in sends], [('dvr-down', 'up')])

    def test_healthy_is_quiet_even_with_old_log_lines(self):
        self.assertEqual(self.bad([self.rec(status='done')]), [])

    def test_low_disk(self):
        self.assertEqual(self.bad(status=dict(self.OK, low_disk=True)), ['dvr-low-disk'])

    def test_failed_missed_and_interrupted_each_alert(self):
        recs = [self.rec(id=1), self.rec(id=2, timer_id=0, status='missed'), self.rec(id=3, timer_id=3, status='interrupted')]
        self.assertEqual(self.bad(recs), ['dvr-rec:1', 'dvr-rec:2', 'dvr-rec:3'])

    def test_old_failures_and_bad_dates_are_ignored(self):
        self.assertEqual(self.bad([self.rec(end='2026-12-22T15:00:00.000Z'), self.rec(id=2, start=None, end=None)]), [])

    def test_a_retry_that_worked_is_not_an_alert(self):
        self.assertEqual(self.bad([self.rec(id=1), self.rec(id=2, status='recording')]), [])
        self.assertEqual(self.bad([self.rec(id=1), self.rec(id=2, status='failed')]), ['dvr-rec:1', 'dvr-rec:2'])

    def test_no_address_or_error_text_in_the_alert(self):
        text = json.dumps(self.check([self.rec(title='Game http://host.invalid/live/user/pass/1.ts')]))
        for secret in ('://', 'host.invalid', 'user', 'pass/'):
            self.assertNotIn(secret, text)

    def test_opens_the_media_page(self):
        self.assertEqual(a.page_for('dvr-rec:4'), 'media')
