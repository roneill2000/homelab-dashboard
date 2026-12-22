#!/usr/bin/env python3
"""gpu-jobd: one GPU test job at a time, with a broker lease and PC cleanup.

Stdlib only. The HTTP API listens on Proxmox; PC operations go through pcps. Job JSON is persisted in
/var/lib/gpu-jobd so a restart can recover or clean up an interrupted job.
"""
import datetime
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE_DIR = Path('/var/lib/gpu-jobd')
CONFIG_PATH = Path('/etc/gpu-jobd.json')
PCPS = '/usr/local/bin/pcps'
BROKER_URL = 'http://192.168.0.2:8000'
BIND = '192.168.0.3'
PORT = 8996
ALLOWED_CLIENTS = {'127.0.0.1', '192.168.0.21'}
DEFAULT_PYTHON = [
    r'H:\ExLlamaV3\venv\Scripts\python.exe',
    r'H:\llm\tabbyAPI\venv\Scripts\python.exe',
]
ROOTS = ('H:\\llm\\', 'H:\\Basalt\\')
TERMINAL = {'done', 'failed', 'cancelled', 'lost'}
MAX_BODY = 1024 * 1024
STALL_WARN_S = 120        # no sign of life for this long: the job is shown as stalled
STALL_TIMEOUT_S = 600     # ... and this long ends it (per job: stall_timeout_s, 0 = never)
POLL_FAILURES_MAX = 4     # polls of the PC that may fail in a row before the job is given up


class Progress:
    """Is a running job doing anything? Signs of life: a log line not seen before, GPU use, a VRAM change, or CPU time
    in the job's process tree. A log that only repeats one line is not one (21 Dec 2026: two jobs held the GPU while
    printing the same 'waiting: loaded=False' line; the first did so for its full 20 minutes)."""
    def __init__(self, now):
        self.seen, self.vram, self.cpu, self.at = set(), None, None, now

    def update(self, poll, now):
        lines = {str(x).strip() for x in poll.get('log_tail') or []} - {''}
        alive = bool(lines - self.seen)
        self.seen |= lines
        alive = alive or (poll.get('gpu_util') or 0) >= 5
        vram, cpu = poll.get('vram_mib'), poll.get('cpu_s')
        if vram is not None:
            alive = alive or (self.vram is not None and abs(vram - self.vram) >= 256)
            self.vram = vram
        if cpu is not None:
            alive = alive or (self.cpu is not None and cpu - self.cpu >= 1)
            self.cpu = cpu
        if alive:
            self.at = now
        return now - self.at


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def cmd_quote(value):
    """Quote one argument for cmd.exe; user-supplied expansion/quote characters are rejected."""
    value = str(value)
    if any(c in value for c in ('"', '%', '!', '\r', '\n', '\x00')):
        raise ValueError('unsafe character in Windows command argument')
    trailing = len(value) - len(value.rstrip('\\'))
    return '"' + value + ('\\' * trailing) + '"'


def norm_win(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value or '\r' in value or '\n' in value:
        return None
    value = value.strip().replace('/', '\\').rstrip('\\')
    if not re.match(r'^[A-Za-z]:\\', value) or '..' in value.split('\\'):
        return None
    return value


def under_root(value):
    value = norm_win(value)
    if value is None:
        return None
    low = value.lower()
    for root in ROOTS:
        root_low = root.lower().rstrip('\\')
        if low == root_low or low.startswith(root_low + '\\'):
            return value
    return None


def validate_job(data, allowlist):
    if not isinstance(data, dict):
        raise ValueError('body must be a JSON object')
    for field in ('session_key', 'pocket_session', 'python', 'script', 'cwd'):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError(field + ' must be a non-empty string')
        if len(data[field]) > 500 or any(c in data[field] for c in '\r\n\x00'):
            raise ValueError(field + ' is too long or contains control characters')
    if data['session_key'].startswith('job:'):
        raise ValueError('session_key may not use the reserved job: namespace')
    title = data.get('title', '')
    if not isinstance(title, str) or len(title) > 200 or any(c in title for c in '\r\n\x00'):
        raise ValueError('title must be a single line of at most 200 characters')
    args = data.get('args', [])
    results = data.get('results', [])
    if not isinstance(args, list) or any(not isinstance(x, str) or '\x00' in x or '\r' in x or '\n' in x for x in args):
        raise ValueError('args must be a list of single-line strings')
    if not isinstance(results, list) or any(not isinstance(x, str) for x in results):
        raise ValueError('results must be a list of paths')
    timeout = data.get('timeout_s', 1800)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 10800:
        raise ValueError('timeout_s must be between 1 and 10800 seconds')
    stall = data.get('stall_timeout_s', STALL_TIMEOUT_S)
    if isinstance(stall, bool) or not isinstance(stall, (int, float)) or not (stall == 0 or 60 <= stall <= 10800):
        raise ValueError('stall_timeout_s must be 0 (never) or between 60 and 10800 seconds')
    python = norm_win(data['python'])
    allowed = {norm_win(x).lower() for x in allowlist if norm_win(x)}
    if python is None or python.lower() not in allowed:
        raise ValueError('python is not in the gpu-jobd allowlist')
    script, cwd = under_root(data['script']), under_root(data['cwd'])
    if script is None or cwd is None:
        raise ValueError('script and cwd must be under H:\\llm\\ or H:\\Basalt\\')
    clean_results = []
    for item in results:
        path = under_root(item)
        if path is None:
            raise ValueError('results paths must be under H:\\llm\\ or H:\\Basalt\\')
        clean_results.append(path)
    # cmd.exe percent and delayed expansion are not a shell argument interface.
    if any('%' in x or '!' in x or '"' in x for x in [python, script] + args):
        raise ValueError('args and script may not contain %, !, or double quotes (cmd.exe expansion)')
    return {'session_key': data['session_key'], 'pocket_session': data['pocket_session'],
            'title': title, 'python': python, 'script': script, 'args': args, 'cwd': cwd,
            'timeout_s': int(timeout), 'stall_timeout_s': int(stall), 'results': clean_results}


def load_config(path=CONFIG_PATH):
    config = {'broker_url': BROKER_URL, 'bind': BIND, 'port': PORT, 'python_allowlist': DEFAULT_PYTHON}
    try:
        supplied = json.loads(Path(path).read_text())
    except FileNotFoundError:
        supplied = {}
    if not isinstance(supplied, dict):
        raise ValueError('gpu-jobd config must be a JSON object')
    config.update({k: v for k, v in supplied.items() if k in ('broker_url', 'bind', 'port')})
    allow = supplied.get('python_allowlist', supplied.get('python', DEFAULT_PYTHON))
    if not isinstance(allow, list) or any(not isinstance(x, str) for x in allow):
        raise ValueError('python_allowlist must be a list of paths')
    config['python_allowlist'] = allow
    return config


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def public_job(job):
    return {k: v for k, v in job.items() if not k.startswith('_')}


class PC:
    def __init__(self, executable=PCPS):
        self.executable = executable

    def run_ps(self, script, timeout=60):
        env = os.environ.copy()
        env['PCPS_NO_STAMP'] = '1'
        try:
            proc = subprocess.run([self.executable], input=script, text=True, capture_output=True,
                                  timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError('pcps failed or timed out: ' + str(exc)) from exc
        if proc.returncode:
            raise RuntimeError('pcps exited %s: %s' % (proc.returncode, proc.stderr.strip()[-500:]))
        return proc.stdout

    @staticmethod
    def result(output, marker):
        for line in output.splitlines():
            if line.startswith(marker):
                try:
                    return json.loads(line[len(marker):])
                except ValueError as exc:
                    raise RuntimeError('invalid pcps result') from exc
        raise RuntimeError('pcps result marker %s missing' % marker)


class Broker:
    def __init__(self, base_url=BROKER_URL):
        self.base_url = base_url.rstrip('/')

    def request(self, path, payload, timeout=65):
        request = urllib.request.Request(self.base_url + path, data=json.dumps(payload).encode(),
                                         headers={'Content-Type': 'application/json', 'X-Dashboard-Action': '1'},
                                         method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            except Exception:
                return exc.code, {'error': 'broker HTTP error'}
        except (OSError, ValueError) as exc:
            return 0, {'error': str(exc)}

class JobManager:
    def __init__(self, config, state_dir=STATE_DIR, pc=None, broker=None):
        self.config = config
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.pc = pc or PC()
        self.broker = broker or Broker(config['broker_url'])
        self.jobs = {}
        self.cv = threading.Condition()
        self.active = None
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, name='gpu-jobd-worker', daemon=True)
        self.load()

    def job_path(self, job_id):
        return self.state_dir / (job_id + '.json')

    def save(self, job):
        job['updated'] = now_iso()
        atomic_json(self.job_path(job['id']), job)

    def load(self):
        for path in self.state_dir.glob('*.json'):
            try:
                job = json.loads(path.read_text())
                if not isinstance(job, dict) or not isinstance(job.get('id'), str):
                    continue
                self.jobs[job['id']] = job
                job.setdefault('notes', [])
                job.setdefault('_keep_awake_key', 'gpu-jobd:' + job['id'])
                job.setdefault('_requested_results', [])
                job.setdefault('_manifest', None)
                job.setdefault('_preflight_done', False)
                if job.get('state') in TERMINAL and job.get('_lease'):
                    try:
                        self.release_lease(job)
                        self.save(job)
                    except Exception as exc:
                        job['notes'].append('startup lease release failed: %s' % str(exc)[:300])
                        self.save(job)
                if job.get('state') not in TERMINAL:
                    # Any interrupted active job is cleaned up, not resumed with a stale lease.
                    job['_recovering'] = True
                    job['state'] = 'cleaning'
                    job['reason'] = 'gpu-jobd restarted; cleanup required'
                    self.save(job)
            except (OSError, ValueError):
                # A malformed state file must not prevent the other jobs from starting.
                continue

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()
        with self.cv:
            self.cv.notify_all()

    def submit(self, data):
        with self.cv:
            session = data['session_key']
            queued = [j for j in self.jobs.values() if j.get('session_key') == session and
                      j.get('state') in ('queued', 'waiting-gpu')]
            active = [j for j in self.jobs.values() if j.get('state') not in TERMINAL]
            if len(queued) >= 3:
                raise ValueError('at most 3 queued jobs per session')
            if len(active) >= 8:
                raise ValueError('at most 8 active jobs')
            job_id = uuid.uuid4().hex[:12]
            while job_id in self.jobs:
                job_id = uuid.uuid4().hex[:12]
            job = dict(data, id=job_id, state='queued', created=now_iso(), updated=now_iso(),
                       started=None, finished=None, rc=None, duration_s=None, reason=None,
                       notes=[], pid=None, result_dir='H:\\llm\\gpu-jobs\\' + job_id,
                       results=[], log_tail=[], cancel_requested=False,
                       _requested_results=data['results'], _lease=False, _preflight_done=False, _manifest=None,
                       _keep_awake_key='gpu-jobd:' + job_id, _recovering=False)
            self.jobs[job_id] = job
            self.save(job)
            self.cv.notify_all()
            return public_job(job)

    def cancel(self, job_id):
        with self.cv:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job.get('state') not in TERMINAL:
                job['cancel_requested'] = True
                job['notes'].append('cancellation requested ' + now_iso())
                self.save(job)
                self.cv.notify_all()
            return public_job(job)

    def list_jobs(self, session=None):
        with self.cv:
            jobs = [public_job(j) for j in self.jobs.values()
                    if session is None or j.get('session_key') == session]
            return sorted(jobs, key=lambda j: j.get('created', ''))

    def get_job(self, job_id):
        with self.cv:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            return public_job(job)

    def next_job(self):
        with self.cv:
            if self.active is not None:
                return self.jobs.get(self.active)
            candidates = [j for j in self.jobs.values() if j.get('state') in ('queued', 'waiting-gpu', 'cleaning', 'running')]
            if not candidates:
                return None
            job = min(candidates, key=lambda j: j.get('created', ''))
            self.active = job['id']
            return job

    def run(self):
        while not self.stopping.is_set():
            job = self.next_job()
            if job is None:
                with self.cv:
                    self.cv.wait(1)
                continue
            try:
                self.process_job(job)
            except Exception as exc:
                # process_job has its own cleanup; this is a last-resort state safeguard.
                reason = 'worker error: ' + str(exc)[:500]
                try:
                    self.cleanup_job(job, {'state': 'failed', 'reason': reason})
                except Exception as cleanup_exc:
                    job['state'] = 'failed'
                    job['reason'] = reason + '; cleanup error: ' + str(cleanup_exc)[:300]
                    self.save(job)
            finally:
                with self.cv:
                    if self.active == job['id']:
                        self.active = None
                    self.cv.notify_all()

    def release_lease(self, job):
        # Releasing a queued id is also how cancellation removes its broker waiter.
        job.setdefault('notes', [])
        status, result = self.broker.request('/queue/job/release', {'id': job['id']}, timeout=15)
        if status == 200 and (result.get('released') or result.get('reason') == 'not the job holder'):
            job['_lease'] = False
        else:
            job['notes'].append('lease release failed: %s %s' % (status, str(result)[:300]))

    def acquire_lease(self, job):
        deadline = time.time() + job['timeout_s'] + 300
        while not self.stopping.is_set() and not job.get('cancel_requested'):
            job['state'] = 'waiting-gpu'
            self.save(job)
            status, result = self.broker.request('/queue/job', {
                'id': job['id'], 'session_key': job['session_key'], 'timeout_s': job['timeout_s']}, timeout=65)
            if status == 200 and result.get('state') == 'granted':
                job['_lease'] = True
                self.save(job)
                return True
            if status == 200 and result.get('state') == 'refused':
                job['reason'] = 'broker refused grant: ' + str(result.get('reason', 'unknown'))
                job['last_error'] = job['reason']
                self.release_lease(job)
                return False
            if time.time() >= deadline:
                job['reason'] = 'timeout waiting for GPU lease'
                job['last_error'] = job['reason']
                self.release_lease(job)
                return False
            with self.cv:
                self.cv.wait(1)
        return False

    def preflight(self, job):
        root = r'H:\ExLlamaV3\venv\Lib\site-packages\exllamav3'
        wrapper = r'H:\llm\muse-glimmer-1.5\glimmer_wrapper.py'
        keep = r'C:\llm\keep-awake.txt'
        key = job['_keep_awake_key']
        script = rf"""
$ErrorActionPreference = 'Stop'
$root = {ps_quote(root)}
$wrapper = {ps_quote(wrapper)}
$keep = {ps_quote(keep)}
$key = {ps_quote(key)}
$game = Test-Path -LiteralPath 'C:\llm\service\paused-for-game.txt'
$vram = $null
if (-not $game) {{
  for ($i = 0; $i -lt 25; $i++) {{
    $text = (& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($null -ne $text -and $text.Trim() -match '^\d+') {{ $vram = [int]$matches[0]; if ($vram -lt 1536) {{ break }} }}
    Start-Sleep -Seconds 2
  }}
}}
$game = Test-Path -LiteralPath 'C:\llm\service\paused-for-game.txt'
if (-not $game -and $null -ne $vram -and $vram -lt 1536) {{
  if (-not (Test-Path -LiteralPath $root) -or -not (Test-Path -LiteralPath $wrapper)) {{ throw 'integrity manifest path missing' }}
  $manifest = @(Get-ChildItem -LiteralPath $root -Recurse -File | Where-Object {{ $_.Extension -in '.py', '.pyd' }} | ForEach-Object {{
    [pscustomobject]@{{ path = $_.FullName; sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower() }}
  }})
  $manifest += [pscustomobject]@{{ path = $wrapper; sha256 = (Get-FileHash -LiteralPath $wrapper -Algorithm SHA256).Hash.ToLower() }}
  $lines = @()
  if (Test-Path -LiteralPath $keep) {{ $lines = @(Get-Content -LiteralPath $keep) }}
  $lines = @($lines | Where-Object {{ $_ -ne $key }})
  $lines += $key
  Set-Content -LiteralPath $keep -Value $lines
}}
$result = [pscustomobject]@{{ vram_mib = $vram; game = [bool]$game; manifest = [array]$manifest; keep_awake = $key }}
'GPU_PREFLIGHT=' + (ConvertTo-Json -InputObject $result -Compress -Depth 5)
"""
        result = self.pc.result(self.pc.run_ps(script, timeout=60), 'GPU_PREFLIGHT=')
        if result.get('game'):
            raise RuntimeError('A game is running on the gaming PC')
        if result.get('vram_mib') is None or result['vram_mib'] >= 1536:
            raise RuntimeError('VRAM did not fall below 1.5 GiB after unload')
        if not result.get('manifest'):
            raise RuntimeError('integrity manifest was empty')
        job['_manifest'] = {str(x['path']): str(x['sha256']).lower() for x in result['manifest']}
        job['_preflight_done'] = True
        self.save(job)

    def start_process(self, job):
        log_file = job['result_dir'] + r'\job.log'
        rc_file = job['result_dir'] + r'\job.rc'
        command = ' '.join(cmd_quote(x) for x in [job['python'], job['script']] + job['args'])
        env = 'set GPU_JOB_DIR=' + job['result_dir'] + '&& '
        wrapped = 'cmd /V:ON /c "' + env + command + ' > ' + cmd_quote(log_file) + \
                  ' 2>&1 & echo !ERRORLEVEL! > ' + cmd_quote(rc_file) + '"'
        script = f"""
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path {ps_quote(job['result_dir'])} | Out-Null
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ CommandLine = {ps_quote(wrapped)}; CurrentDirectory = {ps_quote(job['cwd'])} }}
'GPU_START=' + (ConvertTo-Json -InputObject @{{ pid = $r.ProcessId; rc = $r.ReturnValue }} -Compress)
"""
        result = self.pc.result(self.pc.run_ps(script, timeout=60), 'GPU_START=')
        if result.get('rc') != 0 or not result.get('pid'):
            raise RuntimeError('Win32_Process Create failed: ' + str(result))
        job.update(pid=result['pid'], state='running', started=now_iso(), started_epoch=time.time(),
                   log_file=log_file, rc_file=rc_file)
        self.save(job)

    def poll_script(self, job):
        return rf"""
$ErrorActionPreference = 'Stop'
$all = @(Get-CimInstance Win32_Process)
$ids = @({int(job['pid'])})
for ($n = 0; $n -lt 20; $n++) {{
  $before = $ids.Count
  $ids = @($ids + @($all | Where-Object {{ $ids -contains $_.ParentProcessId }} | ForEach-Object {{ $_.ProcessId }}))
  $ids = @($ids | Sort-Object -Unique)
  if ($ids.Count -eq $before) {{ break }}
}}
$alive = @($all | Where-Object {{ $ids -contains $_.ProcessId }}).Count -gt 0
$text = (& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
$vram = $null
if ($null -ne $text -and $text.Trim() -match '^\d+') {{ $vram = [int]$matches[0] }}
$text = (& nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
$util = $null
if ($null -ne $text -and $text.Trim() -match '^\d+') {{ $util = [int]$matches[0] }}
$cpu = 0.0
$all | Where-Object {{ $ids -contains $_.ProcessId }} | ForEach-Object {{ $cpu += ([double]$_.KernelModeTime + [double]$_.UserModeTime) / 1e7 }}
$game = Test-Path -LiteralPath 'C:\llm\service\paused-for-game.txt'
$logTail = @()
$logSize = 0
if (Test-Path -LiteralPath {ps_quote(job['log_file'])}) {{
  $logTail = @(Get-Content -LiteralPath {ps_quote(job['log_file'])} -Tail 60 | ForEach-Object {{ [string]$_ }})
  $logSize = (Get-Item -LiteralPath {ps_quote(job['log_file'])}).Length
}}
$rc = $null
if (Test-Path -LiteralPath {ps_quote(job['rc_file'])}) {{ $rc = (Get-Content -LiteralPath {ps_quote(job['rc_file'])} -Raw).Trim() }}
'GPU_POLL=' + (ConvertTo-Json -InputObject @{{ alive = $alive; vram_mib = $vram; gpu_util = $util; cpu_s = [math]::Round($cpu, 1); game = [bool]$game; log_size = $logSize; log_tail = [array]$logTail; rc = $rc }} -Compress -Depth 5)
"""

    def poll_process(self, job):
        progress, failures = Progress(time.time()), 0
        while not self.stopping.is_set():
            if job.get('cancel_requested'):
                return {'state': 'cancelled', 'reason': 'cancelled'}
            try:
                result = self.pc.result(self.pc.run_ps(self.poll_script(job), timeout=30), 'GPU_POLL=')
                failures = 0
            except RuntimeError as exc:
                failures += 1  # one slow or dropped SSH call must not kill a healthy job
                job['notes'].append('poll failed (%d in a row): %s' % (failures, str(exc)[:200]))
                self.save(job)
                if failures >= POLL_FAILURES_MAX:
                    raise
                if time.time() - job.get('started_epoch', time.time()) >= job['timeout_s']:
                    return {'state': 'failed', 'reason': 'timeout', 'rc': None}
                with self.cv:
                    self.cv.wait(getattr(self, 'poll_s', 15))
                continue
            quiet = progress.update(result, time.time())
            job['gpu_util'] = result.get('gpu_util')
            job['stalled_s'] = round(quiet) if quiet >= STALL_WARN_S else None
            job['log_tail'] = result.get('log_tail') or []
            job['vram_mib'] = result.get('vram_mib')
            job['log_size'] = result.get('log_size', 0)
            self.save(job)
            if result.get('game'):
                return {'state': 'failed', 'reason': 'game started'}
            if not result.get('alive'):
                try:
                    rc = int(result.get('rc'))
                except (TypeError, ValueError):
                    return {'state': 'failed', 'reason': 'process exit code unavailable'}
                return {'state': 'done' if rc == 0 else 'failed', 'reason': None if rc == 0 else 'process exited nonzero', 'rc': rc}
            if time.time() - job.get('started_epoch', time.time()) >= job['timeout_s']:
                return {'state': 'failed', 'reason': 'timeout', 'rc': None}
            limit = job.get('stall_timeout_s', STALL_TIMEOUT_S)
            if limit and quiet >= limit:
                last = next((x for x in reversed(job['log_tail']) if str(x).strip()), '(no output)')
                return {'state': 'failed', 'rc': None,
                        'reason': 'stalled: no new output and GPU and CPU idle for %d s; last line: %s' % (quiet, str(last).strip()[:200])}
            with self.cv:
                self.cv.wait(getattr(self, 'poll_s', 15))
        return {'state': 'lost', 'reason': 'gpu-jobd stopped; cleanup required'}

    def kill_tree(self, job):
        if not job.get('pid'):
            return
        script = f"""
$all = @(Get-CimInstance Win32_Process)
$ids = @({int(job['pid'])})
for ($n = 0; $n -lt 20; $n++) {{
  $before = $ids.Count
  $ids = @($ids + @($all | Where-Object {{ $ids -contains $_.ParentProcessId }} | ForEach-Object {{ $_.ProcessId }}))
  $ids = @($ids | Sort-Object -Unique)
  if ($ids.Count -eq $before) {{ break }}
}}
foreach ($id in $ids) {{ Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }}
exit 0
"""
        self.pc.run_ps(script, timeout=60)

    def kill_listeners(self, job):
        if not job.get('started_epoch'):
            return
        started = datetime.datetime.fromtimestamp(job['started_epoch'], datetime.timezone.utc).isoformat()
        script = f"""
$ErrorActionPreference = 'Stop'
$ports = @(18099, 18090, 18091, 18092, 18093, 18094, 18095, 18096, 18097)
$start = [DateTime]::Parse({ps_quote(started)}).ToUniversalTime()
$killed = @()
$connections = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object {{ $ports -contains $_.LocalPort }})
foreach ($connection in $connections) {{
  $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($connection.OwningProcess)" -ErrorAction SilentlyContinue
  if ($null -ne $process) {{
    $created = [Management.ManagementDateTimeConverter]::ToDateTime($process.CreationDate).ToUniversalTime()
    if ($created -ge $start) {{
      Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
      $killed += $process.ProcessId
    }}
  }}
}}
'GPU_LISTENERS=' + (ConvertTo-Json -InputObject @{{ killed = [array]$killed }} -Compress)
"""
        self.pc.run_ps(script, timeout=60)

    def unload_live(self, job):
        """A job may use a live engine, and a cancelled or crashed one leaves its model loaded: that VRAM never falls by
        itself (21 Dec 2026: a cancel was reported as 'failed'). The job still holds the lease, so no chat uses it."""
        script = r"""
$unloaded = @()
foreach ($port in 8090, 8095, 8096, 8098) {
  try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 3 } catch { continue }
  if ($health.loaded -ne $true -and $health.loading -ne $true) { continue }
  try {
    Invoke-RestMethod -Uri "http://127.0.0.1:$port/unload" -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 45 | Out-Null
    $unloaded += $port
  } catch { }
}
'GPU_UNLOAD=' + (ConvertTo-Json -InputObject @{ unloaded = [array]$unloaded } -Compress)
"""
        ports = self.pc.result(self.pc.run_ps(script, timeout=90), 'GPU_UNLOAD=').get('unloaded') or []
        if ports:
            job['notes'].append('unloaded the live engine the job left loaded: ' + ', '.join(':%s' % p for p in ports))

    def wait_vram(self, job):
        script = r"""
$vram = $null
for ($i = 0; $i -lt 25; $i++) {
  $text = (& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
  if ($null -ne $text -and $text.Trim() -match '^\d+') { $vram = [int]$matches[0]; if ($vram -lt 1536) { break } }
  Start-Sleep -Seconds 2
}
'GPU_VRAM=' + (ConvertTo-Json -InputObject @{ vram_mib = $vram } -Compress)
"""
        result = self.pc.result(self.pc.run_ps(script, timeout=60), 'GPU_VRAM=')
        if result.get('vram_mib') is None or result['vram_mib'] >= 1536:
            raise RuntimeError('VRAM did not fall below 1.5 GiB during cleanup')

    def read_manifest(self, job):
        root = r'H:\ExLlamaV3\venv\Lib\site-packages\exllamav3'
        wrapper = r'H:\llm\muse-glimmer-1.5\glimmer_wrapper.py'
        script = f"""
$ErrorActionPreference = 'Stop'
$manifest = @(Get-ChildItem -LiteralPath {ps_quote(root)} -Recurse -File | Where-Object {{ $_.Extension -in '.py', '.pyd' }} | ForEach-Object {{
  [pscustomobject]@{{ path = $_.FullName; sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower() }}
}})
$manifest += [pscustomobject]@{{ path = {ps_quote(wrapper)}; sha256 = (Get-FileHash -LiteralPath {ps_quote(wrapper)} -Algorithm SHA256).Hash.ToLower() }}
'GPU_MANIFEST=' + (ConvertTo-Json -InputObject @{{ files = [array]$manifest }} -Compress -Depth 5)
"""
        result = self.pc.result(self.pc.run_ps(script, timeout=60), 'GPU_MANIFEST=')
        return {str(x['path']): str(x['sha256']).lower() for x in result.get('files', [])}

    def remove_keep_awake(self, job):
        keep = r'C:\llm\keep-awake.txt'
        key = job['_keep_awake_key']
        script = f"""
$keep = {ps_quote(keep)}
$key = {ps_quote(key)}
if (Test-Path -LiteralPath $keep) {{
  $lines = @(Get-Content -LiteralPath $keep | Where-Object {{ $_ -ne $key }})
  # idle-sleep.ps1 only checks that the file exists: an empty one would keep the PC awake for good
  if (@($lines | Where-Object {{ $_.Trim() }}).Count) {{ Set-Content -LiteralPath $keep -Value $lines }}
  else {{ Remove-Item -LiteralPath $keep -Force }}
}}
"""
        self.pc.run_ps(script, timeout=30)

    def collect_results(self, job):
        requested = ', '.join(ps_quote(x) for x in job.get('_requested_results', []))
        log_file = job.get('log_file', job['result_dir'] + r'\job.log')
        script = f"""
$ErrorActionPreference = 'Stop'
$paths = @()
if (Test-Path -LiteralPath {ps_quote(job['result_dir'])}) {{
  $paths += @(Get-ChildItem -LiteralPath {ps_quote(job['result_dir'])} -Recurse -File | ForEach-Object {{ $_.FullName }})
}}
$requested = @({requested})
foreach ($path in $requested) {{ if (Test-Path -LiteralPath $path) {{ $paths += $path }} }}
$files = @($paths | Sort-Object -Unique | ForEach-Object {{
  $item = Get-Item -LiteralPath $_
  [pscustomobject]@{{ path = $item.FullName; size = $item.Length }}
}})
$logTail = @()
if (Test-Path -LiteralPath {ps_quote(log_file)}) {{
  $logTail = @(Get-Content -LiteralPath {ps_quote(log_file)} -Tail 60 | ForEach-Object {{ [string]$_ }})
}}
'GPU_RESULTS=' + (ConvertTo-Json -InputObject @{{ files = [array]$files; log_tail = [array]$logTail }} -Compress -Depth 5)
"""
        result = self.pc.result(self.pc.run_ps(script, timeout=60), 'GPU_RESULTS=')
        job['results'] = result.get('files') or []
        job['log_tail'] = result.get('log_tail') or []

    def cleanup_job(self, job, outcome):
        job.setdefault('notes', [])
        job['state'] = 'cleaning'
        self.save(job)
        errors = []
        steps = (
            ('kill process tree', self.kill_tree),
            ('kill listeners', self.kill_listeners),
            ('unload live engines', self.unload_live),
            ('wait for VRAM', self.wait_vram),
        )
        for label, step in steps:
            if label in ('unload live engines', 'wait for VRAM') and not (job.get('_preflight_done') or job.get('pid')):
                continue
            try:
                step(job)
            except Exception as exc:
                message = '%s: %s' % (label, str(exc)[:500])
                errors.append(message)
                job['notes'].append(message)
        if job.get('_preflight_done'):
            try:
                before = job.get('_manifest') or {}
                after = self.read_manifest(job)
                changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
                if changed:
                    outcome = {'state': 'failed', 'rc': outcome.get('rc'),
                               'reason': 'live venv or wrapper changed by the job: ' + ', '.join(changed)}
            except Exception as exc:
                message = 'integrity check: %s' % str(exc)[:500]
                errors.append(message)
                job['notes'].append(message)
        for label, step in (('remove keep-awake', self.remove_keep_awake),
                            ('collect results', self.collect_results),
                            ('release lease', self.release_lease)):
            try:
                step(job)
            except Exception as exc:
                message = '%s: %s' % (label, str(exc)[:500])
                errors.append(message)
                job['notes'].append(message)
        if errors:
            suffix = 'cleanup failed: ' + '; '.join(errors)[:1000]
            if outcome.get('state') == 'failed':
                outcome['reason'] = str(outcome.get('reason') or 'failed') + '; ' + suffix
            else:
                outcome = {'state': 'failed', 'reason': suffix, 'rc': outcome.get('rc')}
        job['state'] = outcome.get('state', 'failed')
        job['reason'] = outcome.get('reason')
        job['rc'] = outcome.get('rc')
        job['finished'] = now_iso()
        job['duration_s'] = round(time.time() - job['started_epoch'], 3) if job.get('started_epoch') else None
        job['_recovering'] = False
        job['stalled_s'] = None
        self.save(job)

    def process_job(self, job):
        if job['state'] in TERMINAL:
            if job.get('_lease'):
                try:
                    self.release_lease(job)
                    self.save(job)
                except Exception as exc:
                    job['notes'].append('lease release failed: %s' % str(exc)[:300])
                    self.save(job)
            return
        outcome = None
        try:
            if job.get('_recovering'):
                outcome = {'state': 'lost', 'reason': 'gpu-jobd restarted; cleanup required'}
            elif job.get('cancel_requested') and job['state'] in ('queued', 'waiting-gpu'):
                outcome = {'state': 'cancelled', 'reason': 'cancelled'}
            else:
                if job['state'] == 'queued':
                    job['state'] = 'waiting-gpu'
                    self.save(job)
                if not job.get('_lease'):
                    if not self.acquire_lease(job):
                        if job.get('cancel_requested'):
                            outcome = {'state': 'cancelled', 'reason': 'cancelled'}
                        elif self.stopping.is_set():
                            outcome = {'state': 'lost', 'reason': 'gpu-jobd stopped while waiting for GPU'}
                        else:
                            outcome = {'state': 'failed', 'reason': job.get('last_error') or 'could not acquire GPU lease'}
                if outcome is None:
                    if not job.get('_preflight_done'):
                        self.preflight(job)
                    if job['state'] != 'running':
                        self.start_process(job)
                    outcome = self.poll_process(job)
        except Exception as exc:
            outcome = {'state': 'failed', 'reason': str(exc)[:1000]}
        if outcome is None:
            outcome = {'state': 'failed', 'reason': 'worker stopped without a result'}
        self.cleanup_job(job, outcome)

class JobHandler(BaseHTTPRequestHandler):
    server_version = 'gpu-jobd/1'

    def send_json(self, status, value):
        body = json.dumps(value, sort_keys=True).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if self.client_address[0] not in ALLOWED_CLIENTS or self.headers.get('X-GPU-Job') != '1':
            self.send_json(403, {'error': 'forbidden'})
            return False
        return True

    def body(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise ValueError('invalid Content-Length')
        if length < 0 or length > MAX_BODY:
            raise ValueError('request body too large')
        return json.loads(self.rfile.read(length))

    def do_GET(self):
        if not self.authorized():
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == '/health':
                self.send_json(200, {'ok': True})
            elif parsed.path == '/jobs':
                session = urllib.parse.parse_qs(parsed.query).get('session', [None])[0]
                self.send_json(200, {'jobs': self.server.manager.list_jobs(session)})
            elif parsed.path.startswith('/jobs/') and parsed.path.count('/') == 2:
                self.send_json(200, self.server.manager.get_job(parsed.path.rsplit('/', 1)[1]))
            else:
                self.send_json(404, {'error': 'not found'})
        except KeyError:
            self.send_json(404, {'error': 'job not found'})
        except Exception as exc:
            self.send_json(500, {'error': str(exc)[:500]})

    def do_POST(self):
        if not self.authorized():
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == '/jobs':
                data = validate_job(self.body(), self.server.manager.config['python_allowlist'])
                job = self.server.manager.submit(data)
                self.send_json(200, {'id': job['id']})
                return
            match = re.fullmatch(r'/jobs/([0-9a-f]+)/cancel', parsed.path)
            if match:
                self.send_json(200, self.server.manager.cancel(match.group(1)))
                return
            self.send_json(404, {'error': 'not found'})
        except KeyError:
            self.send_json(404, {'error': 'job not found'})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {'error': str(exc)[:500]})
        except Exception as exc:
            self.send_json(500, {'error': str(exc)[:500]})


def main():
    config = load_config()
    manager = JobManager(config)
    server = ThreadingHTTPServer((config['bind'], config['port']), JobHandler)
    server.manager = manager
    manager.start()

    def stop(signum, frame):
        manager.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        manager.stop()
        server.server_close()


if __name__ == '__main__':
    main()
