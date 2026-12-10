"""Deploy broker-restart decision (SPEC 2026-11-19 Part A): a CSS/JS/dashboard-only deploy must not
restart homelab-gpu-broker; any change to a module the broker loads (or a missing file) must."""
import hashlib
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace

SPEC = importlib.util.spec_from_file_location('deploy', Path(__file__).resolve().parent.parent / 'scripts' / 'deploy.py')
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class BrokerRestartTests(unittest.TestCase):
    def setUp(self):
        self.before = {name: sha('old-' + name) for name in deploy.BROKER_MODULES}
        # engine_metrics.py belongs here: the broker runs ai_monitor's collector loop, and that loop imports it.
        self.assertEqual(set(self.before), {'gpu_broker.py', 'ai_monitor.py', 'ai_history.py', 'pc_net.py', 'engine_metrics.py'})

    def test_identical_hashes_never_restart(self):
        self.assertFalse(deploy.needs_broker_restart(self.before, dict(self.before)))

    def test_each_broker_module_change_restarts(self):
        for name in deploy.BROKER_MODULES:
            after = dict(self.before)
            after[name] = sha('new-' + name)
            with self.subTest(module=name):
                self.assertTrue(deploy.needs_broker_restart(self.before, after))

    def test_missing_broker_file_restarts(self):
        before = dict(self.before, **{deploy.BROKER_MODULES[0]: None})
        self.assertTrue(deploy.needs_broker_restart(before, dict(self.before)))

    def test_dashboard_only_modules_are_not_broker_modules(self):
        # storage/qwen and friends are staged by the same deploy but must never trigger the restart.
        for name in ('index.html', 'qwen_proxy.py', 'storage_monitor.py', 'update_proxy.py', 'download_proxy.py'):
            self.assertNotIn(name, deploy.BROKER_MODULES)


class DeployedShaTests(unittest.TestCase):
    """deploy.py records the repo SHA of the deploy so the fleet probe can count staged commits."""

    def test_head_sha_is_the_real_head_of_this_repo(self):
        import subprocess
        real = subprocess.run(['git', '-C', str(deploy.ROOT), 'rev-parse', 'HEAD'],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(deploy.head_sha(), real)

    def test_head_sha_is_none_outside_a_checkout(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(deploy.head_sha(d))

    def test_record_writes_the_sha_to_the_proxmox_path(self):
        calls = []
        answer = lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0)
        self.assertTrue(deploy.record_deployed_sha('a' * 40, run=answer))
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        self.assertEqual(argv[:2], ['ssh', '-o'])
        # the remote command must be ONE ssh argument (argv[4]): ssh joins argv, so a separate
        # 'sh', '-c' pair lands on the remote shell as `sh -c mkdir ... && ...` and breaks the chain
        self.assertEqual(len(argv), 5)
        remote = argv[4]
        self.assertIn('/var/lib/homelab-dashboard/deployed-sha', remote)
        self.assertIn('a' * 40, remote)

    def test_record_failure_is_reported_and_never_raises(self):
        self.assertFalse(deploy.record_deployed_sha('a' * 40, run=lambda cmd, **kw: SimpleNamespace(returncode=1)))
        def boom(cmd, **kw):
            raise OSError('ssh is gone')
        self.assertFalse(deploy.record_deployed_sha('a' * 40, run=boom))

    def test_dirty_note_flags_uncommitted_trees_and_survives_bad_paths(self):
        import tempfile
        self.assertIsInstance(deploy.tree_dirty(), bool)          # this checkout: clean or dirty, just never an error
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(deploy.tree_dirty(d))


if __name__ == '__main__':
    unittest.main()
