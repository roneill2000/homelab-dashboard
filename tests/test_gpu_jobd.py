"""Offline tests for jobs/gpu-jobd.py (SPEC-gpu-jobs-20261219, Parts 2-3)."""
import importlib.util
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('gpu_jobd', ROOT / 'jobs' / 'gpu-jobd.py')
g = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(g)

MANIFEST = [
    {'path': r'H:\ExLlamaV3\venv\Lib\site-packages\exllamav3\mod.py', 'sha256': 'a' * 64},
    {'path': r'H:\llm\muse-glimmer-1.5\glimmer_wrapper.py', 'sha256': 'b' * 64},
]


class FakeBroker:
    def __init__(self, refuse=False):
        self.refuse = refuse
        self.calls = []

    def request(self, path, payload, timeout=65):
        self.calls.append((path, payload))
        if path == '/queue/job':
            if self.refuse:
                return 200, {'state': 'refused', 'reason': 'Pause AI is on'}
            return 200, {'state': 'granted', 'position': 0}
        if path == '/queue/job/release':
            return 200, {'released': True}
        return 404, {'error': 'unknown path'}


class FakePC:
    result = staticmethod(g.PC.result)

    def __init__(self):
        self.scripts = []
        self.poll = {'alive': False, 'vram_mib': 100, 'game': False,
                     'log_size': 4, 'log_tail': ['ok'], 'rc': '0'}
        self.preflight = {'vram_mib': 100, 'game': False, 'manifest': MANIFEST}
        self.manifest = MANIFEST
        self.results = {'files': [{'path': r'H:\llm\gpu-jobs\x\out.txt', 'size': 12}],
                        'log_tail': ['done']}

    def run_ps(self, script, timeout=60):
        self.scripts.append(script)
        if 'GPU_PREFLIGHT=' in script:
            return 'GPU_PREFLIGHT=' + json.dumps(self.preflight)
        if 'GPU_START=' in script:
            return 'GPU_START=' + json.dumps({'pid': 123, 'rc': 0})
        if 'GPU_POLL=' in script:
            return 'GPU_POLL=' + json.dumps(self.poll)
        if 'GPU_UNLOAD=' in script:
            self.live_loaded, was = False, getattr(self, 'live_loaded', False)
            return 'GPU_UNLOAD=' + json.dumps({'unloaded': [8096] if was else []})
        if 'GPU_VRAM=' in script and getattr(self, 'live_loaded', False):
            return 'GPU_VRAM=' + json.dumps({'vram_mib': 15000})
        if 'GPU_VRAM=' in script:
            return 'GPU_VRAM=' + json.dumps({'vram_mib': 100})
        if 'GPU_MANIFEST=' in script:
            return 'GPU_MANIFEST=' + json.dumps({'files': self.manifest})
        if 'GPU_RESULTS=' in script:
            return 'GPU_RESULTS=' + json.dumps(self.results)
        return ''


def valid_data():
    return {
        'session_key': 'session-a', 'pocket_session': 'pocket-1', 'title': 'test',
        'python': g.DEFAULT_PYTHON[0], 'script': r'H:\llm\test.py', 'args': [],
        'cwd': r'H:\llm', 'timeout_s': 30, 'results': [r'H:\llm\out.txt'],
    }


def make_manager(directory, pc=None, broker=None):
    config = {'broker_url': 'http://broker.invalid', 'bind': '127.0.0.1', 'port': 0,
              'python_allowlist': g.DEFAULT_PYTHON}
    return g.JobManager(config, state_dir=directory, pc=pc or FakePC(), broker=broker or FakeBroker())


class ValidationTests(unittest.TestCase):
    def test_valid_job_and_default_timeout(self):
        data = valid_data()
        del data['timeout_s']
        clean = g.validate_job(data, g.DEFAULT_PYTHON)
        self.assertEqual(clean['timeout_s'], 1800)
        self.assertEqual(clean['script'], r'H:\llm\test.py')

    def test_rejects_unsafe_paths_and_shell_expansion(self):
        for change in (
            {'python': r'H:\Windows\python.exe'},
            {'script': r'H:\llm\..\outside.py'},
            {'cwd': r'C:\Windows'},
            {'args': ['%PATH%']},
            {'args': ['"quoted"']},
            {'session_key': 'job:reserved'},
            {'results': [r'C:\outside.txt']},
            {'timeout_s': 10801},
        ):
            data = valid_data()
            data.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                g.validate_job(data, g.DEFAULT_PYTHON)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.pc = FakePC()
        self.broker = FakeBroker()
        self.manager = make_manager(self.temp.name, self.pc, self.broker)

    def submit(self):
        public = self.manager.submit(g.validate_job(valid_data(), g.DEFAULT_PYTHON))
        return self.manager.jobs[public['id']]

    def test_cmd_arguments_are_quoted(self):
        self.assertEqual(g.cmd_quote('a&b'), '"a&b"')
        self.assertEqual(g.cmd_quote('two words'), '"two words"')
        self.assertEqual(g.cmd_quote('trail\\'), '"trail\\\\"')
        with self.assertRaises(ValueError):
            g.cmd_quote('bad%PATH%')

    def test_start_wrapper_exact_command(self):
        job = self.submit()
        self.manager.start_process(job)
        start = next(script for script in self.pc.scripts if 'GPU_START=' in script)
        expected = (
            'cmd /V:ON /c "set GPU_JOB_DIR=' + job['result_dir'] + '&& '
            + '"' + job['python'] + '" "' + job['script'] + '" > "'
            + job['result_dir'] + r'\job.log" 2>&1 & echo !ERRORLEVEL! > "'
            + job['result_dir'] + r'\job.rc""'
        )
        self.assertIn("CommandLine = '" + expected + "'", start)
        self.assertNotIn('cmd /V:ON /c ""set', start)
        self.assertNotIn('%ERRORLEVEL%', start)

    def test_rejects_delayed_expansion_in_arguments_and_script(self):
        for change in ({'args': ['bad!']}, {'script': r'H:\llm\bad!.py'}):
            data = valid_data()
            data.update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, '!'):
                g.validate_job(data, g.DEFAULT_PYTHON)
        with self.assertRaises(ValueError):
            g.cmd_quote('bad!')

    def test_kill_tree_script_has_exact_exit_zero_ending(self):
        job = self.submit()
        job['pid'] = 123
        self.manager.kill_tree(job)
        expected = f"""
$all = @(Get-CimInstance Win32_Process)
$ids = @({job['pid']})
for ($n = 0; $n -lt 20; $n++) {{
  $before = $ids.Count
  $ids = @($ids + @($all | Where-Object {{ $ids -contains $_.ParentProcessId }} | ForEach-Object {{ $_.ProcessId }}))
  $ids = @($ids | Sort-Object -Unique)
  if ($ids.Count -eq $before) {{ break }}
}}
foreach ($id in $ids) {{ Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }}
exit 0
"""
        self.assertEqual(self.pc.scripts[-1], expected)

    def test_both_log_scripts_cast_lines_to_strings(self):
        job = self.submit()
        job['pid'] = 123
        job['log_file'] = job['result_dir'] + r'\job.log'
        job['rc_file'] = job['result_dir'] + r'\job.rc'
        script = self.manager.poll_script(job)
        expected = (
            "$logTail = @(Get-Content -LiteralPath '" + job['log_file']
            + "' -Tail 60 | ForEach-Object { [string]$_ })"
        )
        self.assertIn(expected, script)
        self.manager.collect_results(job)
        results_script = self.pc.scripts[-1]
        self.assertIn(expected, results_script)

    def test_successful_job_runs_and_cleans_up(self):
        job = self.submit()
        self.manager.process_job(job)
        self.assertEqual(job['state'], 'done')
        self.assertEqual(job['rc'], 0)
        self.assertEqual(job['results'], self.pc.results['files'])
        self.assertFalse(job['_lease'])
        self.assertTrue(any('GPU_JOB_DIR=' in script for script in self.pc.scripts))
        self.assertTrue(any('Win32_Process' in script for script in self.pc.scripts))
        self.assertTrue(any('New-Item -ItemType Directory -Force -Path' in script for script in self.pc.scripts))
        self.assertFalse(any('New-Item -ItemType Directory -Force -LiteralPath' in script for script in self.pc.scripts))
        self.assertEqual([call[0] for call in self.broker.calls].count('/queue/job/release'), 1)

    def test_queued_cancel_releases_without_starting_pc_process(self):
        job = self.submit()
        job['cancel_requested'] = True
        self.manager.process_job(job)
        self.assertEqual(job['state'], 'cancelled')
        self.assertIsNone(job['pid'])
        self.assertFalse(any('GPU_START=' in script for script in self.pc.scripts))
        self.assertTrue(any(call[0] == '/queue/job/release' for call in self.broker.calls))

    def test_refusal_is_failed_with_reason(self):
        self.broker.refuse = True
        job = self.submit()
        self.manager.process_job(job)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('Pause AI is on', job['reason'])
        self.assertIsNone(job['pid'])

    def test_game_start_is_failed_and_tree_is_killed(self):
        self.pc.poll = {'alive': True, 'vram_mib': 100, 'game': True,
                        'log_size': 4, 'log_tail': [], 'rc': None}
        job = self.submit()
        self.manager.process_job(job)
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['reason'], 'game started')
        self.assertTrue(any('Stop-Process' in script for script in self.pc.scripts))

    def test_timeout_is_reported(self):
        self.pc.poll = {'alive': True, 'vram_mib': 100, 'game': False,
                        'log_size': 4, 'log_tail': [], 'rc': None}
        job = self.submit()
        job['timeout_s'] = 1
        job['pid'] = 123
        job['log_file'] = job['result_dir'] + r'\job.log'
        job['rc_file'] = job['result_dir'] + r'\job.rc'
        job['started_epoch'] = time.time() - 10
        outcome = self.manager.poll_process(job)
        self.assertEqual(outcome['state'], 'failed')
        self.assertEqual(outcome['reason'], 'timeout')

    def test_changed_manifest_fails_and_lists_file(self):
        self.pc.manifest = MANIFEST + [{'path': r'H:\ExLlamaV3\venv\Lib\site-packages\exllamav3\new.py',
                                       'sha256': 'c' * 64}]
        job = self.submit()
        self.manager.process_job(job)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('live venv or wrapper changed', job['reason'])
        self.assertIn('new.py', job['reason'])

    def test_restart_marks_interrupted_job_lost_after_cleanup(self):
        job = self.submit()
        job.update(state='running', pid=123, started_epoch=time.time(), _lease=True,
                   _preflight_done=True, _manifest={x['path']: x['sha256'] for x in MANIFEST})
        self.manager.save(job)
        recovered = make_manager(self.temp.name, FakePC(), FakeBroker())
        interrupted = recovered.jobs[job['id']]
        self.assertTrue(interrupted['_recovering'])
        recovered.process_job(interrupted)
        self.assertEqual(interrupted['state'], 'lost')
        self.assertIn('restarted', interrupted['reason'])
        self.assertFalse(interrupted['_lease'])


class ProgressTests(unittest.TestCase):
    def poll(self, line='waiting', **kw):
        return dict(dict(log_tail=[line], vram_mib=300, gpu_util=0, cpu_s=2.0), **kw)

    def test_a_repeated_line_is_not_progress(self):
        p = g.Progress(0)
        self.assertEqual(p.update(self.poll(), 15), 0)
        self.assertEqual(p.update(self.poll(log_tail=['waiting'] * 40), 615), 600)

    def test_each_sign_of_life_resets_the_clock(self):
        for sign in ({'log_tail': ['waiting', 'step 2']}, {'gpu_util': 40}, {'vram_mib': 900}, {'cpu_s': 9.0}):
            p = g.Progress(0)
            p.update(self.poll(), 15)
            with self.subTest(sign=sign):
                self.assertEqual(p.update(self.poll(**sign), 500), 0)

    def run_quiet(self, **limits):
        with tempfile.TemporaryDirectory() as directory:
            pc = FakePC()
            pc.poll = dict(pc.poll, alive=True, rc=None, log_tail=['waiting: loaded=False'], gpu_util=0, cpu_s=1.0)
            manager = make_manager(directory, pc=pc)
            manager.poll_s = 0.01
            manager.save = lambda job: None
            job = dict(id='a', pid=1, notes=[], log_file='x', rc_file='y', started_epoch=time.time(), timeout_s=1, **limits)
            return manager.poll_process(job), job

    def test_a_stalled_job_fails_with_its_last_line(self):
        outcome, job = self.run_quiet(stall_timeout_s=0.2)
        self.assertEqual(outcome['state'], 'failed')
        self.assertIn('stalled', outcome['reason'])
        self.assertIn('waiting: loaded=False', outcome['reason'])

    def test_a_cancel_unloads_the_live_engine_and_stays_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            pc = FakePC()
            pc.live_loaded = True
            manager = make_manager(directory, pc=pc)
            job = dict(manager.submit(g.validate_job(valid_data(), g.DEFAULT_PYTHON)))
            job = manager.jobs[job['id']]
            job.update(pid=1, started_epoch=time.time(), log_file='x', rc_file='y')
            manager.cleanup_job(job, {'state': 'cancelled', 'reason': 'cancelled'})
            self.assertEqual((job['state'], job['reason']), ('cancelled', 'cancelled'))
            self.assertIn(':8096', job['notes'][-1])

    def test_stall_limit_zero_never_ends_the_job(self):
        self.assertEqual(self.run_quiet(stall_timeout_s=0)[0]['reason'], 'timeout')

    def test_one_failed_poll_is_survived_and_four_are_not(self):
        for failures, survives in ((1, True), (g.POLL_FAILURES_MAX, False)):
            with self.subTest(failures=failures), tempfile.TemporaryDirectory() as directory:
                pc, left, real = FakePC(), [failures], FakePC.run_ps
                def flaky(script, timeout=60, pc=pc, left=left):
                    if 'GPU_POLL=' in script and left[0]:
                        left[0] -= 1
                        raise RuntimeError('pcps failed or timed out')
                    return real(pc, script, timeout)
                pc.run_ps = flaky
                manager = make_manager(directory, pc=pc)
                manager.poll_s = 0.01
                job = dict(id='a', pid=1, notes=[], log_file='x', rc_file='y', started_epoch=time.time(), timeout_s=30)
                if survives:
                    self.assertEqual(manager.poll_process(job)['state'], 'done')
                    self.assertEqual(len(job['notes']), 1)
                else:
                    self.assertRaises(RuntimeError, manager.poll_process, job)

    def test_stall_timeout_is_validated(self):
        self.assertEqual(g.validate_job(valid_data(), g.DEFAULT_PYTHON)['stall_timeout_s'], g.STALL_TIMEOUT_S)
        self.assertEqual(g.validate_job(dict(valid_data(), stall_timeout_s=0), g.DEFAULT_PYTHON)['stall_timeout_s'], 0)
        for bad in (5, 99999, True, 'x'):
            self.assertRaises(ValueError, g.validate_job, dict(valid_data(), stall_timeout_s=bad), g.DEFAULT_PYTHON)


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manager = make_manager(self.temp.name)
        self.server = g.ThreadingHTTPServer(('127.0.0.1', 0), g.JobHandler)
        self.server.manager = self.manager
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%s' % self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, data=None, header=True):
        body = None if data is None else json.dumps(data).encode()
        request = urllib.request.Request(self.base + path, data=body, method=method,
                                         headers={'Content-Type': 'application/json'})
        if header:
            request.add_header('X-GPU-Job', '1')
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_header_is_required(self):
        status, payload = self.request('POST', '/jobs', valid_data(), header=False)
        self.assertEqual(status, 403)
        self.assertEqual(payload, {'error': 'forbidden'})

    def test_submit_get_list_and_cancel(self):
        status, payload = self.request('POST', '/jobs', valid_data())
        self.assertEqual(status, 200)
        job_id = payload['id']
        status, job = self.request('GET', '/jobs/' + job_id)
        self.assertEqual(status, 200)
        self.assertEqual(job['state'], 'queued')
        self.assertEqual(job['session_key'], 'session-a')
        status, listing = self.request('GET', '/jobs?session=session-a')
        self.assertEqual(status, 200)
        self.assertEqual([x['id'] for x in listing['jobs']], [job_id])
        status, cancelled = self.request('POST', '/jobs/' + job_id + '/cancel', {})
        self.assertEqual(status, 200)
        self.assertTrue(cancelled['cancel_requested'])

    def test_bad_requests_and_missing_jobs(self):
        status, _ = self.request('POST', '/jobs', {'session_key': 'x'})
        self.assertEqual(status, 400)
        status, _ = self.request('GET', '/jobs/does-not-exist')
        self.assertEqual(status, 404)
        status, _ = self.request('POST', '/jobs/does-not-exist/cancel', {})
        self.assertEqual(status, 404)
