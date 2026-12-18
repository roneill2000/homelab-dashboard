"""Unit tests for the backup/homelab-restore-verify.py drill targets added in Phase 2
(SPEC-restore-drill-phase2-20261210): the dashboard-metrics target and the vzdump-boot-proof
target's guards, command sequence and guaranteed teardown. Nothing here touches a live host:
run() is replaced with a recorder and the module's paths point at temp dirs."""
import gzip
import importlib.util
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parent.parent / 'backup' / 'homelab-restore-verify.py'


def load_drill():
    spec = importlib.util.spec_from_file_location('homelab_restore_verify', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_sqlite_gz(folder, name='dashboard-metrics-20261210.sqlite3.gz', rows=3):
    db = Path(folder) / 'source.sqlite3'
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE metric (ts INTEGER, value REAL)')
    conn.executemany('INSERT INTO metric VALUES (?, ?)', [(i, float(i)) for i in range(rows)])
    conn.commit()
    conn.close()
    Path(folder, name).write_bytes(gzip.compress(db.read_bytes()))
    db.unlink()
    return Path(folder, name)


class Recorder:
    """Stands in for the drill's run(): answers canned commands and records every call."""
    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, cmd, timeout=120, stdin=None):
        key = ' '.join(str(c) for c in cmd)
        for pattern, answer in self.answers.items():
            if pattern in key:
                self.calls.append(cmd)
                return answer
        self.calls.append(cmd)
        return 0, ''

    def seen(self, *parts):
        return any(all(str(p) in ' '.join(str(c) for c in cmd) for p in parts) for cmd in self.calls)


class DashboardMetricsTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_drill()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.cfg = self.tmp / 'cfg'
        self.cfg.mkdir()
        self.work = self.tmp / 'work'
        self.work.mkdir()
        self.addCleanup(self.tmpdir.cleanup)
        patcher = patch.object(self.mod, 'CFG', self.cfg)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_target(self):
        rec = dict(target='dashboard-metrics', required=True, passed=False, archive=None,
                   age_s=None, size_bytes=None, detail='')
        return self.mod.verify_dashboard_metrics(rec, self.work), rec

    def test_valid_snapshot_passes_with_row_count(self):
        make_sqlite_gz(self.cfg, rows=5)
        (ok, detail), rec = self.run_target()
        self.assertTrue(ok)
        self.assertIn('integrity ok', detail)
        self.assertIn('5 rows', detail)
        self.assertEqual(rec['archive'], 'dashboard-metrics-20261210.sqlite3.gz')

    def test_missing_archive_fails(self):
        (ok, detail), _ = self.run_target()
        self.assertFalse(ok)
        self.assertIn('no archive matches', detail)

    def test_stale_snapshot_fails(self):
        path = make_sqlite_gz(self.cfg)
        old = time.time() - 40 * 3600
        import os
        os.utime(path, (old, old))
        (ok, detail), _ = self.run_target()
        self.assertFalse(ok)
        self.assertIn('old', detail)

    def test_corrupt_gzip_fails(self):
        path = self.cfg / 'dashboard-metrics-20261210.sqlite3.gz'
        path.write_bytes(b'not gzip at all' * 200)
        (ok, detail), _ = self.run_target()
        self.assertFalse(ok)
        self.assertIn('gunzip failed', detail)

    def test_empty_tables_fail(self):
        make_sqlite_gz(self.cfg, rows=0)
        (ok, detail), _ = self.run_target()
        self.assertFalse(ok)
        self.assertIn('empty', detail)


class BootProofTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_drill()
        # A fake clock replaces the module's time: sleep() advances it, so retry loops that never
        # succeed exhaust their deadline instantly instead of waiting (or spinning) in real time.
        self.clock = [time.time()]
        fake_time = SimpleNamespace(time=lambda: self.clock[0],
                                    sleep=lambda s: self.clock.__setitem__(0, self.clock[0] + s))
        patcher = patch.object(self.mod, 'time', fake_time)
        patcher.start()
        self.addCleanup(patcher.stop)

    def boot_answers(self, **overrides):
        base = {
            'pct status': (1, 'CT 900 does not exist'),          # VMID free
            'ip link show': (1, 'Device "vmbr99" does not exist.'),
            'ip link add': (0, ''),
            'pct restore': (0, ''),
            'pct set': (0, ''),
            'pct start': (0, ''),
            'systemctl is-system-running': (0, 'running'),
            'curl': (0, '200'),
            'PRAGMA integrity_check': (0, 'ok'),
        }
        base.update(overrides)
        return Recorder(base)

    def archive(self):
        dump = Path(tempfile.mkdtemp(prefix='drill-dump-'))
        path = dump / 'vzdump-lxc-105-2026_12_10-01_00_45.tar.zst'
        path.write_bytes(b'x' * 2048)
        self.addCleanup(lambda: [p.unlink() for p in dump.glob('*')] or dump.rmdir())
        return dump, path

    def run_target(self, answers=None):
        dump, path = self.archive()
        answers = answers or self.boot_answers()
        answers.answers['vzdump-lxc-105'] = (0, str(path) + '\n')   # newest() lists it via sh ls
        with patch.object(self.mod, 'DUMP', dump), patch.object(self.mod, 'run', answers):
            rec = dict(target='vzdump-boot-proof', required=True, passed=False, archive=None,
                       age_s=None, size_bytes=None, detail='')
            result = self.mod.verify_vzdump_boot(rec, Path(tempfile.gettempdir()))
        return result, rec, answers, path

    def test_full_pass_restores_starts_proves_and_tears_down(self):
        answers = self.boot_answers()
        (ok, detail), rec, _, path = self.run_target(answers)
        self.assertTrue(ok)
        self.assertIn('HTTP 200', detail)
        self.assertEqual(rec['archive'], path.name)
        for parts in [('pct', 'restore'), ('--unique', '1'), ('pct', 'set', '900', '-onboot', '0'),
                      ('pct', 'start', '900'), ('pct', 'stop', '900'), ('pct', 'destroy', '900', '--purge'),
                      ('ip', 'link', 'del', 'vmbr99')]:
            self.assertTrue(answers.seen(*parts), f'missing command: {parts}')
        # the throwaway is rewired to the isolated bridge before it starts
        set_cmd = next(c for c in answers.calls if 'set' in c and any('net0' in str(x) for x in c))
        self.assertIn('vmbr99', ' '.join(set_cmd))

    def test_existing_vmid_is_refused_and_nothing_is_touched(self):
        answers = self.boot_answers(**{'pct status': (0, 'status: running')})
        (ok, detail), _, _, _ = self.run_target(answers)
        self.assertFalse(ok)
        self.assertIn('refusing', detail)
        self.assertFalse(answers.seen('restore') or answers.seen('link', 'add') or answers.seen('destroy'))

    def test_existing_bridge_is_refused_and_nothing_is_touched(self):
        answers = self.boot_answers(**{'ip link show': (0, '9: vmbr99')})
        (ok, detail), _, _, _ = self.run_target(answers)
        self.assertFalse(ok)
        self.assertIn('refusing', detail)
        self.assertFalse(answers.seen('restore') or answers.seen('link', 'add') or answers.seen('destroy'))

    def test_failed_restore_still_removes_the_bridge(self):
        answers = self.boot_answers(**{'pct restore': (1, 'storage error')})
        (ok, detail), _, _, _ = self.run_target(answers)
        self.assertFalse(ok)
        self.assertIn('pct restore', detail)
        self.assertTrue(answers.seen('link', 'del', 'vmbr99'))    # bridge was created, so it must go
        self.assertFalse(answers.seen('destroy'))                 # nothing was restored

    def test_failed_boot_proof_still_destroys_container_and_bridge(self):
        answers = self.boot_answers(**{'curl': (0, '502')})
        (ok, detail), _, _, _ = self.run_target(answers)
        self.assertFalse(ok)
        self.assertIn('HTTP 502', detail)
        self.assertTrue(answers.seen('pct', 'destroy', '900', '--purge'))
        self.assertTrue(answers.seen('ip', 'link', 'del', 'vmbr99'))

    def test_teardown_failure_fails_the_target(self):
        answers = self.boot_answers(**{'pct destroy': (1, 'lv busy')})
        (ok, detail), _, _, _ = self.run_target(answers)
        self.assertFalse(ok)
        self.assertIn('TEARDOWN INCOMPLETE', detail)

    def test_no_archive_fails(self):
        dump = Path(tempfile.mkdtemp(prefix='drill-dump-empty-'))
        self.addCleanup(dump.rmdir)
        answers = self.boot_answers()
        answers.answers['vzdump-lxc-105'] = (0, '')
        with patch.object(self.mod, 'DUMP', dump), patch.object(self.mod, 'run', answers):
            rec = dict(target='vzdump-boot-proof', required=True, passed=False, archive=None,
                       age_s=None, size_bytes=None, detail='')
            ok, detail = self.mod.verify_vzdump_boot(rec, Path(tempfile.gettempdir()))
        self.assertFalse(ok)
        self.assertIn('no vzdump-lxc-105', detail)
        self.assertFalse(answers.seen('link', 'add'))


class TargetListTests(unittest.TestCase):
    def test_phase2_targets_are_registered(self):
        mod = load_drill()
        names = [name for name, _req, _fn in mod.build_targets()]
        self.assertIn('dashboard-metrics', names)
        self.assertIn('vzdump-boot-proof', names)

    def test_alert_manifest_matches_required_targets(self):
        from alerts.homelab_alerts import DRILL_REQUIRED_TARGETS
        mod = load_drill()
        expected = {name for name, required, _fn in mod.build_targets() if required}
        self.assertEqual(DRILL_REQUIRED_TARGETS, expected)


if __name__ == '__main__':
    unittest.main()