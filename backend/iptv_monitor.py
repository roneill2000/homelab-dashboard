"""Background IPTV recorder & app build-progress collector for LXC 104.

Security invariant:
  /api/timers on the recorder can carry stream URLs with provider credentials, and
  /api/status['last_errors'] mixes normal HTTP request lines with raw errors.
  Every payload leaving this module is built by strict field allowlisting: only named
  safe fields are copied out; URLs, logins, file paths, and raw error text are dropped
  and scrubbed as defense in depth.
"""
import json
import re
import threading
import time
import urllib.request

RECORDER_URL = 'http://192.168.0.13:8791'
GPU_QUEUE_URL = 'http://127.0.0.1:8000/queue/status'
HTTP_TIMEOUT_S = 3
POLL_INTERVAL_S = 30
APP_POLL_INTERVAL_S = 60

MAX_UPCOMING = 5
MAX_RECENT = 5
MAX_FAILED = 5
FIELD_CAP = 120

_URL_RE = re.compile(r'https?://\S+|\b[a-z][a-z0-9+.-]*://\S+', re.IGNORECASE)
_CRED_RE = re.compile(r'\b[^\s/:@]+:[^\s@]+@[^\s]+')
_ALLOWED_REC_STATUSES = {'done', 'failed', 'missed', 'stopped', 'recording', 'interrupted', 'finishing'}
_ALLOWED_NOW_STATUSES = {'recording', 'finishing'}
_ALLOWED_TIMER_STATUSES = {'scheduled', 'pending', 'recording'}
_IDLE_GPU_STATES = {'done', 'idle', '', None}


def _clean_text(value, limit=FIELD_CAP):
    if value is None:
        return ''
    s = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(value)).strip()
    if not s:
        return ''
    # Defense in depth: never emit URLs or user:pass@host fragments even if a title had one.
    s = _URL_RE.sub('[redacted]', s)
    s = _CRED_RE.sub('[redacted]', s)
    return s[:limit]


def _safe_int(value):
    try:
        if isinstance(value, bool):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_iso(value):
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$', s):
        return None
    return s


def _project_recording_now_item(item):
    if not isinstance(item, dict):
        return None
    raw_status = str(item.get('status') or '').strip().lower()
    status = raw_status if raw_status in _ALLOWED_NOW_STATUSES else 'recording'
    return {
        'id': _safe_int(item.get('id')),
        'title': _clean_text(item.get('title')) or 'Untitled recording',
        'channel_id': _clean_text(item.get('channel_id'), 64) or None,
        'start': _safe_iso(item.get('start')),
        'end': _safe_iso(item.get('end')),
        'status': status,
    }


def _project_recording_item(item):
    if not isinstance(item, dict):
        return None
    raw_status = str(item.get('status') or '').strip().lower()
    status = raw_status if raw_status in _ALLOWED_REC_STATUSES else 'other'
    return {
        'id': _safe_int(item.get('id')),
        'title': _clean_text(item.get('title')) or 'Untitled recording',
        'channel_id': _clean_text(item.get('channel_id'), 64) or None,
        'start': _safe_iso(item.get('start')),
        'end': _safe_iso(item.get('end')),
        'status': status,
    }


def _project_timer_item(item):
    if not isinstance(item, dict):
        return None
    raw_status = str(item.get('status') or '').strip().lower()
    if raw_status not in _ALLOWED_TIMER_STATUSES:
        return None
    return {
        'id': _safe_int(item.get('id')),
        'title': _clean_text(item.get('title')) or 'Scheduled recording',
        'channel_id': _clean_text(item.get('channel_id'), 64) or None,
        'start': _safe_iso(item.get('start')),
        'end': _safe_iso(item.get('end')),
        'status': raw_status,
        'repeat_id': _safe_int(item.get('repeat_id')) or 0,
    }


def project_recorder(status_raw, recordings_raw=None, timers_raw=None, repeats_raw=None, now=None):
    """Build a strictly allowlisted recorder summary dict from raw API payloads.

    Drops last_errors, urls, fallback_urls, stream_id, path, error, and any unknown fields.
    """
    if not isinstance(status_raw, dict) or not status_raw.get('ok'):
        return {
            'online': False,
            'version': None,
            'recording_now': [],
            'upcoming': [],
            'recent': [],
            'failed': [],
            'connections_used': None,
            'max_connections': None,
            'disk_free_bytes': None,
            'disk_min_free_bytes': None,
            'low_disk': False,
            'repeat_count': 0,
            'scheduled_count': 0,
        }

    recording_now = []
    if isinstance(status_raw.get('recording_now'), list):
        for item in status_raw['recording_now']:
            proj = _project_recording_now_item(item)
            if proj is not None:
                recording_now.append(proj)

    recent_all = []
    failed_all = []
    if isinstance(recordings_raw, list):
        for item in recordings_raw:
            proj = _project_recording_item(item)
            if proj is None:
                continue
            if proj['status'] in ('done', 'stopped', 'finishing'):
                recent_all.append(proj)
            elif proj['status'] in ('failed', 'missed', 'interrupted'):
                failed_all.append(proj)

    recent_all.sort(key=lambda r: r.get('end') or r.get('start') or '', reverse=True)
    failed_all.sort(key=lambda r: r.get('end') or r.get('start') or '', reverse=True)

    upcoming_all = []
    if isinstance(timers_raw, list):
        for item in timers_raw:
            proj = _project_timer_item(item)
            if proj is not None and proj['status'] in ('scheduled', 'pending'):
                upcoming_all.append(proj)
    upcoming_all.sort(key=lambda t: t.get('start') or '')

    repeat_count = 0
    if isinstance(repeats_raw, list):
        for item in repeats_raw:
            if isinstance(item, dict) and item.get('enabled', True):
                repeat_count += 1

    conn_used = _safe_int(status_raw.get('connections_used'))
    if conn_used is None:
        conn_used = len(recording_now)

    return {
        'online': True,
        'version': _clean_text(status_raw.get('version'), 24) or None,
        'recording_now': recording_now,
        'upcoming': upcoming_all[:MAX_UPCOMING],
        'scheduled_count': len(upcoming_all),
        'recent': recent_all[:MAX_RECENT],
        'failed': failed_all[:MAX_FAILED],
        'connections_used': conn_used,
        'max_connections': _safe_int(status_raw.get('max_connections')),
        'disk_free_bytes': _safe_int(status_raw.get('disk_free_bytes')),
        'disk_min_free_bytes': _safe_int(status_raw.get('disk_min_free_bytes')),
        'low_disk': bool(status_raw.get('low_disk')),
        'repeat_count': repeat_count,
    }


def project_gpu_queue(raw):
    if not isinstance(raw, dict):
        return {'available': False, 'working': False, 'state': None, 'client_is_agents': False}
    holder = raw.get('holder') if isinstance(raw.get('holder'), dict) else None
    if not holder:
        return {'available': True, 'working': False, 'state': 'idle', 'client_is_agents': False}
    state = _clean_text(holder.get('state'), 24).lower() or None
    working = state not in _IDLE_GPU_STATES
    client = str(holder.get('client') or '').strip()
    return {
        'available': True,
        'working': working,
        'state': state,
        'client_is_agents': client == '192.168.0.21',
    }


def project_app(raw):
    if not isinstance(raw, dict) or raw.get('observed_at') is None:
        return {
            'available': False,
            'observed_at': None,
            'apk': None,
            'commit': None,
            'plan': None,
            'pip_conversation': 126,
            'pip_working': None,
            'active_sessions': [],
        }
    apk_raw = raw.get('apk')
    apk = None
    if isinstance(apk_raw, dict) and apk_raw.get('version'):
        apk = {
            'version': _clean_text(apk_raw.get('version'), 32),
            'version_code': _safe_int(apk_raw.get('version_code')),
            'built_at': _safe_int(apk_raw.get('built_at')),
            'size_bytes': _safe_int(apk_raw.get('size_bytes')),
        }
    commit_raw = raw.get('commit')
    commit = None
    if isinstance(commit_raw, dict) and commit_raw.get('sha'):
        commit = {
            'branch': _clean_text(commit_raw.get('branch'), 48) or None,
            'sha': _clean_text(commit_raw.get('sha'), 16),
            'at': _safe_int(commit_raw.get('at')),
            'subject': _clean_text(commit_raw.get('subject'), FIELD_CAP),
        }
    plan_raw = raw.get('plan')
    plan = None
    if isinstance(plan_raw, dict) and plan_raw.get('step'):
        plan = {'step': _clean_text(plan_raw.get('step'), 80)}
        item = _clean_text(plan_raw.get('item'), 80)
        if item:
            plan['item'] = item
    pip_working = raw.get('pip_working') if isinstance(raw.get('pip_working'), bool) else None
    active_sessions = []
    if isinstance(raw.get('active_sessions'), list):
        for s in raw['active_sessions'][:4]:
            if not isinstance(s, dict):
                continue
            title = _clean_text(s.get('title'), 80)
            model = _clean_text(s.get('model'), 64)
            if title or model:
                entry = {'title': title or 'IPTV session'}
                if model:
                    entry['model'] = model
                active_sessions.append(entry)
    return {
        'available': True,
        'observed_at': _safe_int(raw.get('observed_at')),
        'apk': apk,
        'commit': commit,
        'plan': plan,
        'pip_conversation': _safe_int(raw.get('pip_conversation')) or 126,
        'pip_working': pip_working,
        'active_sessions': active_sessions,
    }


def _fetch_json(url, timeout=HTTP_TIMEOUT_S):
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8', 'replace'))


def _poll_recorder():
    try:
        status_raw = _fetch_json(RECORDER_URL + '/api/status')
    except Exception:
        return project_recorder(None)
    if not isinstance(status_raw, dict) or not status_raw.get('ok'):
        return project_recorder(None)
    try:
        recordings_raw = _fetch_json(RECORDER_URL + '/api/recordings')
    except Exception:
        recordings_raw = []
    try:
        timers_raw = _fetch_json(RECORDER_URL + '/api/timers')
    except Exception:
        timers_raw = []
    try:
        repeats_raw = _fetch_json(RECORDER_URL + '/api/repeats')
    except Exception:
        repeats_raw = []
    return project_recorder(status_raw, recordings_raw, timers_raw, repeats_raw)


def _poll_gpu():
    try:
        raw = _fetch_json(GPU_QUEUE_URL, timeout=2)
    except Exception:
        return project_gpu_queue(None)
    return project_gpu_queue(raw)


def _poll_app():
    try:
        import update_proxy
        raw = update_proxy.remote('iptv', timeout=15)
    except Exception:
        return project_app(None)
    return project_app(raw)


_LOCK = threading.Lock()
_STARTED = False
_LAST_APP_AT = 0.0
_CACHE = {
    'ok': True,
    'loading': True,
    'observed_at': None,
    'recorder': project_recorder(None),
    'app': project_app(None),
    'gpu': project_gpu_queue(None),
}
_CACHE['recorder']['online'] = None


def _poll_once(force_app=False):
    global _LAST_APP_AT
    now = time.time()
    rec = _poll_recorder()
    gpu = _poll_gpu()
    with _LOCK:
        prev_app = _CACHE['app']
        need_app = force_app or (now - _LAST_APP_AT >= APP_POLL_INTERVAL_S)
    app = _poll_app() if need_app else prev_app
    if need_app:
        _LAST_APP_AT = now
    snapshot = {
        'ok': True,
        'loading': False,
        'observed_at': int(time.time()),
        'recorder': rec,
        'app': app,
        'gpu': gpu,
    }
    with _LOCK:
        _CACHE.clear()
        _CACHE.update(snapshot)


def _loop():
    while True:
        try:
            _poll_once()
        except Exception:
            pass
        time.sleep(POLL_INTERVAL_S)


def start():
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    t = threading.Thread(target=_loop, name='iptv-monitor', daemon=True)
    t.start()


def get_status():
    start()
    with _LOCK:
        return dict(_CACHE)
