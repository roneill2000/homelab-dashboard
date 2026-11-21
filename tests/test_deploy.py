"""Deploy broker-restart decision (SPEC 2026-11-19 Part A): a CSS/JS/dashboard-only deploy must not
restart homelab-gpu-broker; any change to a module the broker loads (or a missing file) must."""
import hashlib
import importlib.util
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()
