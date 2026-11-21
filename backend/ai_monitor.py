"""Read-only local AI service and llama.cpp router inventory; no model loading."""
import concurrent.futures
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import threading
import socket
import time
import urllib.request

CONFIG = Path('/etc/homelab-dashboard/ai.json')
_lock = threading.Lock()
_latest = {}
_last_poll = 0

# Rolling token-rate samples for active inference: [(timestamp, decoded_token_count, task_id), ...]
_token_samples = []
_last_speed = None
_last_active_at = 0
_last_active_model = None
_loop_started = False
# Every GET /slots counts as activity for llama.cpp's --sleep-idle-seconds, so polling it every 1.2 s kept the gaming
# PC's model loaded forever (27 Oct 2026). Poll it fast only while someone is watching (the Local AI page pings
# request_live()), otherwise only every WATCHDOG_INTERVAL, which is longer than the 300 s idle timer.
WATCHDOG_INTERVAL = 360
STUCK_SECONDS = 300
_live_until = 0
_last_slot_check = 0
_stuck = None        # {'key': (model, task id), 'decoded': n, 'since': t} while a slot is processing
_watchdog = {}       # last watchdog action, reported in the snapshot
# Gaming PC GPU readings (pc/gpu_metrics.py on the PC, NVML, cached 2 s there). Read only while someone is watching.
PC_GPU_URL = 'http://192.168.0.12:9835/gpu'
# Strata (Qwen3.8-Flash-Next; Coder on :8089) on the gaming PC. /health is cheap and does not count as model activity.
STRATA_URL = 'http://192.168.0.12:8088/health'
# KV-streaming llama-server router on the gaming PC (qwen3.8-27b; same HTTP API and token as :8080).
KV_BASE = 'http://192.168.0.12:8092'
KV_URL = KV_BASE + '/v1'
_kv_state = {'token_samples': [], 'last_speed': None, 'last_active_at': 0, 'last_active_model': None,
             'last_slot_check': 0, 'stuck': None, 'watchdog': {}}
_pc_gpu = {'latest': None, 'history': [], 'error': None, 'last_try': 0}
# Hardware detail (20 Nov 2026): PCIe link in use and its maximum, SM/memory clocks, P-state 0-15 and the NVML
# clocks-event bitmask. All integers; a key the exporter did not send simply stays out of the sample.
GPU_KEYS = ('power_w', 'power_limit_w', 'temperature_c', 'utilization_pct', 'memory_util_pct', 'vram_used_mib',
            'vram_total_mib', 'fan_pct', 'clock_mhz', 'pcie_gen', 'pcie_gen_max', 'pcie_width', 'pcie_width_max',
            'sm_clock_mhz', 'mem_clock_mhz', 'pstate', 'clock_reasons')


def request_live(seconds=30):
    global _live_until
    with _lock:
        _live_until = max(_live_until, time.time() + seconds)


def pc_gpu_poll(now):
    # At most every 2 s, only while watching. Keeps ~5 minutes of samples for the panel's chart.
    if now - _pc_gpu['last_try'] < 2:
        return
    _pc_gpu['last_try'] = now
    try:
        raw = fetch(PC_GPU_URL)
        if not isinstance(raw, dict) or raw.get('error'):
            raise ValueError('GPU reading failed')
        sample = {k: raw.get(k) for k in GPU_KEYS if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool)}
        sample['name'] = raw.get('name') if isinstance(raw.get('name'), str) else None
        sample['observed_at'] = int(now)
        _pc_gpu['latest'] = sample
        _pc_gpu['error'] = None
        _pc_gpu['history'] = (_pc_gpu['history'] + [{'ts': int(now), **{k: sample.get(k) for k in ('power_w', 'temperature_c', 'utilization_pct', 'vram_used_mib')}}])[-150:]
    except Exception:
        _pc_gpu['error'] = 'GPU metrics unavailable'


def live_snapshot():
    # Small payload for the Local AI page's 2 s ping: GPU readings, chart history and the generation speed.
    with _lock:
        d = copy.deepcopy(_latest.get('desktop', {}))
    return dict(pause_snapshot(), **{'gpu': {'latest': _pc_gpu['latest'], 'history': list(_pc_gpu['history']), 'error': _pc_gpu['error']},
            'active_speed': d.get('active_speed'), 'is_active': d.get('is_active'), 'is_recent': d.get('is_recent'),
            'active_model': d.get('active_model'), 'online': d.get('online')})


def unload(base_url, token, model):
    body = json.dumps({'model': model}).encode('utf-8')
    req = urllib.request.Request(base_url + '/models/unload', data=body, method='POST',
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as response:
        return response.status


def fetch(url, token=None):
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=4) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError('AI response exceeds limit')
    return json.loads(raw)


def positive(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 1000000000 else None


def models(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
        raise ValueError('Invalid model inventory')
    out = []
    seen = set()
    for entry in payload['data'][:64]:
        if not isinstance(entry, dict):
            continue
        name = entry.get('id')
        if not isinstance(name, str) or not name or len(name) > 200 or name in seen:
            continue
        seen.add(name)
        status = entry.get('status') or {}
        status = status if isinstance(status, dict) else {}
        state = status.get('value')
        state = state if state in ('loaded', 'unloaded', 'loading', 'unloading', 'sleeping', 'failed') else 'unknown'
        args = status.get('args') or []
        configured = None
        if isinstance(args, list):
            for i, arg in enumerate(args[:-1]):
                if arg in ('--ctx-size', '-c'):
                    try:
                        configured = positive(int(args[i + 1]))
                    except (ValueError, TypeError):
                        pass
        meta = entry.get('meta') or {}
        meta = meta if isinstance(meta, dict) else {}
        context = positive(meta.get('n_ctx')) if state == 'loaded' else None
        out.append(dict(id=name, state=state, context_tokens=context or configured,
                        context_source='runtime' if context else 'configured' if configured else 'unknown'))
    if payload['data'] and not out:
        raise ValueError('No valid model records')
    return out


def webui():
    result = fetch('http://192.168.0.16:3000/api/config')
    if result.get('name') != 'Open WebUI' or result.get('status') is not True:
        raise ValueError('Unexpected WebUI response')
    return dict(version=str(result.get('version', ''))[:40])


def strata(port=8088):
    result = fetch(STRATA_URL if port == 8088 else f'http://192.168.0.12:{port}/health')
    # Basalt (the opt-in Flash engine on :8090, 20 Nov 2026) answers Strata's /health shape with service 'basalt'.
    if result.get('service') not in ('strata', 'basalt'):
        raise ValueError('Unexpected Strata response')
    return dict(model=str(result.get('model') or '')[:80], loaded=result.get('loaded') is True,
                context_tokens=positive(result.get('max_context')), images=result.get('images') is True)


_strata_hold = {}    # port -> (last live tok/s, at, model): keeps the speed ~5 s after a Strata reply ends


def strata_live(port, now):
    """Live decode speed from a loaded Strata server's GET /metrics ('live' block), else None."""
    live = (fetch(f'http://192.168.0.12:{port}/metrics') or {}).get('live') or {}
    tps = live.get('tok_s')  # rolling decode rate; null between requests and while reading the prompt
    if isinstance(tps, (int, float)) and not isinstance(tps, bool) and tps > 0:
        _strata_hold[port] = (round(tps, 1), now)
        return round(tps, 1), False
    held = _strata_hold.get(port)
    if held and now - held[1] <= 5.0:
        return held[0], True
    return None


def apply_kv_speed(result):
    """The 27B models run on the KV-streaming router (:8092, 18 Nov 2026); its live speed feeds the same desktop fields
    the Local AI page and the widget read (GPU card 'Generation', 'Loaded now'). :8080 generating wins (one GPU)."""
    desk, kv_state = result.get('desktop'), result.get('kv') or {}
    if not isinstance(desk, dict) or desk.get('is_active') or not kv_state.get('online') or not kv_state.get('is_active'):
        return
    desk.update(active_speed=kv_state.get('active_speed'), is_active=True, is_recent=kv_state.get('is_recent'),
                active_model=kv_state.get('active_model'), active_engine='kvllama')


def apply_strata_speed(result, now):
    """While the Local AI page is open and llama-server is idle, report the loaded Strata server's live speed."""
    desk = result.get('desktop')
    with _lock:
        watching = now < _live_until
    if not watching or not desk or not desk.get('online') or desk.get('is_active'):
        return
    for key, port in (('strata', 8088), ('coder', 8089)):
        st = result.get(key) or {}
        if not (st.get('online') and st.get('loaded')):
            continue
        try:
            got = strata_live(port, now)
        except Exception:
            got = None
        if got:
            desk.update(active_speed=got[0], is_active=True, is_recent=got[1], active_model=st.get('model') or None,
                        active_engine=key)
            return


def _poll_llama(v1_url, token, state, poll_gpu=False):
    # 1. Fetch model list
    model_list = models(fetch(v1_url + '/models', token))

    # 2. Check for active generation on the loaded model
    loaded_model = next((m['id'] for m in model_list if m['state'] == 'loaded'), None)
    active_speed = None
    is_active = False
    is_recent = False

    now = time.time()
    with _lock:
        watching = now < _live_until
    if poll_gpu and watching:
        pc_gpu_poll(now)
    due = now - state['last_slot_check'] >= WATCHDOG_INTERVAL
    if loaded_model and (watching or due):
        try:
            state['last_slot_check'] = now
            base_url = v1_url.replace('/v1', '')
            slots_data = fetch(f"{base_url}/slots?model={loaded_model}&autoload=false", token)
            if isinstance(slots_data, list):
                active_slot = next((s for s in slots_data if s.get('is_processing')), None)
                # Watchdog: a slot that stays "processing" with no new tokens for STUCK_SECONDS is stuck; unload the
                # model so the GPU stops working (the router reloads it on the next request).
                if active_slot:
                    tok = active_slot.get('next_token')
                    dec = tok[0].get('n_decoded', 0) if isinstance(tok, list) and tok else (tok or {}).get('n_decoded', 0) if isinstance(tok, dict) else 0
                    key = (loaded_model, active_slot.get('id_task'))
                    if state['stuck'] and state['stuck']['key'] == key and state['stuck']['decoded'] == dec:
                        if now - state['stuck']['since'] >= STUCK_SECONDS:
                            try:
                                unload(base_url, token, loaded_model)
                                state['watchdog'] = dict(action='unloaded', model=loaded_model, at=int(now), stuck_seconds=int(now - state['stuck']['since']))
                            except Exception:
                                state['watchdog'] = dict(action='unload_failed', model=loaded_model, at=int(now))
                            state['stuck'] = None
                    else:
                        state['stuck'] = dict(key=key, decoded=dec, since=now)
                else:
                    state['stuck'] = None
                if active_slot:
                    is_active = True
                    is_recent = False
                    decoded = 0
                    tokens = active_slot.get('next_token')
                    if isinstance(tokens, list) and tokens:
                        decoded = tokens[0].get('n_decoded', 0)
                    task_id = active_slot.get('id_task')

                    # Reset buffer if new task or counter rolled backwards
                    samples = state['token_samples']
                    if samples and (samples[-1][2] != task_id or decoded < samples[-1][1]):
                        samples = []

                    samples.append((now, decoded, task_id))
                    # Retain samples strictly within the last 5.0 seconds
                    samples = [s for s in samples if now - s[0] <= 5.0]
                    state['token_samples'] = samples

                    if len(samples) >= 2:
                        dt = samples[-1][0] - samples[0][0]
                        dn = samples[-1][1] - samples[0][1]
                        if dt >= 0.1 and dn > 0:
                            active_speed = round(dn / dt, 1)
                        elif dn == 0 and samples[-1][1] > 0 and dt > 0:
                            active_speed = round(samples[-1][1] / max(0.5, dt), 1)

                    if active_speed:
                        state['last_speed'] = active_speed
                        state['last_active_at'] = now
                        state['last_active_model'] = loaded_model
                else:
                    state['token_samples'] = []
                    # 5-second decay hold after generation completes
                    if state['last_speed'] and (now - state['last_active_at'] <= 5.0) and state['last_active_model'] == loaded_model:
                        is_active = True
                        is_recent = True
                        active_speed = state['last_speed']
                    else:
                        is_active = False
                        is_recent = False
                        active_speed = None
        except Exception:
            state['token_samples'] = []
    else:
        state['token_samples'] = []

    return dict(
        models=model_list,
        active_speed=active_speed,
        is_active=is_active,
        is_recent=is_recent,
        active_model=loaded_model if is_active else None,
        live=watching,
        watchdog=dict(state['watchdog']) if state['watchdog'] else None
    )


def desktop():
    global _token_samples, _last_speed, _last_active_at, _last_active_model, _last_slot_check, _stuck, _watchdog
    config = json.loads(CONFIG.read_text())
    if config.get('url') != 'http://192.168.0.12:8080/v1':
        raise ValueError('Unexpected model endpoint')
    state = {
        'token_samples': _token_samples,
        'last_speed': _last_speed,
        'last_active_at': _last_active_at,
        'last_active_model': _last_active_model,
        'last_slot_check': _last_slot_check,
        'stuck': _stuck,
        'watchdog': _watchdog,
    }
    try:
        return _poll_llama(config['url'], config['token'], state, poll_gpu=True)
    finally:
        _token_samples = state['token_samples']
        _last_speed = state['last_speed']
        _last_active_at = state['last_active_at']
        _last_active_model = state['last_active_model']
        _last_slot_check = state['last_slot_check']
        _stuck = state['stuck']
        _watchdog = state['watchdog']


def kv():
    config = json.loads(CONFIG.read_text())
    return _poll_llama(KV_URL, config['token'], _kv_state, poll_gpu=False)


def collect(now=None, min_interval=1.0):
    global _last_poll
    now = now or time.time()
    with _lock:
        if now - _last_poll < min_interval:
            return
        _last_poll = now
        prior = copy.deepcopy(_latest)
    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        # 'coder': the second Strata server (Qwen3.8 Coder for coding agents, :8089, started unloaded)
        # 'kv': the KV-streaming llama-server router (qwen3.8-27b, :8092)
        futures = {k: pool.submit(fn) for k, fn in [
            ('webui', webui),
            ('desktop', desktop),
            ('kv', kv),
            ('strata', strata),
            ('coder', lambda: strata(8089)),
        ]}
        for key, future in futures.items():
            old = prior.get(key, {})
            try:
                value = future.result()
                result[key] = dict(value, online=True, last_attempt_at=int(now), last_success_at=int(now), error=None)
            except Exception:
                result[key] = dict(old, online=False, last_attempt_at=int(now), error='Source unavailable')
    apply_kv_speed(result)
    apply_strata_speed(result, now)
    with _lock:
        _latest.clear()
        _latest.update(result)


def start():
    global _loop_started
    with _lock:
        if _loop_started:
            return
        _loop_started = True
    def loop():
        while True:
            try:
                collect(min_interval=1.0)
            except Exception:
                pass
            time.sleep(1.2)
    t = threading.Thread(target=loop, name='ai-speed-collector', daemon=True)
    t.start()


def pause_snapshot():
    """The manual-pause fields every summary carries (queue card, Local AI header, storage.ai):
    manual_paused / manual_pause_since from the shared state file, game_paused from the game-watch probe.
    The game probe is cached: it is a live TCP connect that takes 3 s against an asleep PC, and these
    summaries are read every 2 s while the Local AI page is open."""
    p = pause_state() or {}
    paused = p.get('paused') is True
    return {'manual_paused': paused, 'manual_pause_since': p.get('since') if paused else None,
            'game_paused': game_paused_cached()}


def snapshot():
    with _lock:
        result = copy.deepcopy(_latest)
        if _switch:
            result['switch'] = dict(_switch)
        return dict(pause_snapshot(), **result)


# Manual pause (gaming mode, SPEC 2026-11-19 Part 2): the broker and the dashboard run as separate processes, so the
# pause state lives in a small file both read on every request. Writing it here (LXC 104) never races Windows'
# game-watch.ps1, which only restarts llama-server while no game runs.
PAUSE_FILE = Path(os.environ.get('HOMELAB_AI_PAUSE_FILE', '/var/lib/homelab-dashboard/ai-paused.json'))
_pause_lock = threading.Lock()


def pause_state():
    """The current pause state ({'paused': bool, 'since': int, 'reason': str}) or None when no valid file exists."""
    try:
        data = json.loads(PAUSE_FILE.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('paused'), bool):
        return None
    since = data.get('since')
    reason = data.get('reason')
    return dict(paused=data['paused'],
                since=since if isinstance(since, (int, float)) and not isinstance(since, bool) else None,
                reason=reason if isinstance(reason, str) and reason else None)


def set_manual_pause(paused):
    """Write the pause state atomically (.tmp + os.replace, 0600). Returns the state just written."""
    with _pause_lock:
        state = dict(paused=bool(paused), since=int(time.time()), reason='manual')
        tmp = PAUSE_FILE.with_name(PAUSE_FILE.name + '.tmp')
        tmp.write_text(json.dumps(state))
        tmp.chmod(0o600)
        os.replace(tmp, PAUSE_FILE)
    return state


# GPU engine switch. llama-server's models and Strata cannot share the 16 GB card, so switching unloads one engine
# and (for Strata) loads the other. Runs in a thread: Strata takes ~2 min warm, up to ~15 min cold.
STRATA_BASE = 'http://192.168.0.12:8088'
SWITCH_TIMEOUT = 1200
_switch = {}
_switch_lock = threading.Lock()
# The dashboard (this module) and gpu_broker.py run as separate processes and both switch engines; this file lock keeps
# their load/unload sequences from interleaving (30 Oct 2026).
GPU_LOCK = Path('/run/homelab-gpu-switch.lock')


@contextlib.contextmanager
def gpu_switch(path=None):
    with open(path or GPU_LOCK, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def game_running():
    """game-watch.ps1 on the PC stops llama-server (:8080) while a game runs; a refused connection there means a game."""
    try:
        socket.create_connection(('192.168.0.12', 8080), timeout=3).close()
        return False
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


_game_cached = {'at': 0.0, 'value': False}
_game_probe_lock = threading.Lock()


def game_paused_cached(max_age=15.0):
    """game_running() at most once per max_age seconds, for the read-only summaries (queue card, /api/ai/live,
    storage.ai). The broker's own switch decision keeps using the fresh game_running(). Never blocks: a stale
    value starts one background refresh and the caller gets the last value (the probe is a TCP connect, 3 s
    against an asleep PC, and the dashboard's /api/ai/queue proxy gives up after 2 s)."""
    if time.time() - _game_cached['at'] >= max_age and _game_probe_lock.acquire(blocking=False):
        def refresh():
            try:
                _game_cached.update(at=time.time(), value=game_running())
            finally:
                _game_probe_lock.release()
        threading.Thread(target=refresh, daemon=True).start()
    return _game_cached['value']


def strata_post(path, port=8088):
    req = urllib.request.Request((STRATA_BASE if port == 8088 else f'http://192.168.0.12:{port}') + path, data=b'{}', method='POST', headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=SWITCH_TIMEOUT) as response:
        return response.status


def wait_strata(loaded, timeout=SWITCH_TIMEOUT, sleep=time.sleep, port=8088, every=0.5):
    # every: /health is a cheap local call; the old 5 s poll left each GPU switch idle for up to 5 s per wait (8 Nov 2026)
    until = time.time() + timeout
    while time.time() < until:
        try:
            if strata(port).get('loaded') is loaded:
                return True
        except Exception:
            pass
        sleep(every)
    return False


def _unload_router(v1_url, token):
    base_url = v1_url.replace('/v1', '')
    for m in models(fetch(v1_url + '/models', token)):
        if m['state'] in ('loaded', 'loading'):
            unload(base_url, token, m['id'])


def unload_llama():
    config = json.loads(CONFIG.read_text())
    _unload_router(config['url'], config['token'])


def unload_kvllama():
    config = json.loads(CONFIG.read_text())
    _unload_router(KV_URL, config['token'])


def unload_all_engines():
    """Free the GPU across all four engines (the dashboard's Pause action). Under the shared switch lock, so it
    cannot interleave with a broker swap. Each engine is best-effort: an unreachable server (PC asleep, a game
    already stopped it) holds no VRAM and is reported, not an error. Returns {'llama': ..., 'kvllama': ...,
    'strata': ..., 'coder': ...} with per-engine results."""
    results = {}
    with gpu_switch():
        for name, fn in (('llama', unload_llama), ('kvllama', unload_kvllama)):
            try:
                fn()
                results[name] = 'unloaded'
            except Exception as exc:
                # URLError is an OSError subclass: a dead network path is 'unreachable', not a failure.
                results[name] = 'unreachable' if isinstance(exc, OSError) else 'failed'
        for name, port in (('strata', 8088), ('coder', 8089), ('basalt', 8090)):
            try:
                st = strata(port)
            except Exception:
                results[name] = 'unreachable'
                continue
            try:
                if st.get('loaded') is True:
                    strata_post('/unload', port=port)
                    wait_strata(False, timeout=120, port=port)
                results[name] = 'unloaded' if st.get('loaded') is True else 'not-loaded'
            except Exception:
                results[name] = 'failed'
    return results


def _run_switch(target):
    global _switch, _last_poll
    try:
        with gpu_switch():
            if target == 'strata' and game_running():
                ok, message = None, 'A game is running on the gaming PC, so Strata was not loaded.'
            elif target == 'strata':
                unload_llama()
                try:
                    unload_kvllama()
                except Exception:
                    pass
                strata_post('/load')
                ok = wait_strata(True)
            else:
                strata_post('/unload')
                ok = wait_strata(False)
        state, message = ('done', None) if ok else ('failed', message if ok is None else 'The engine did not finish switching in time.')
    except Exception:
        state, message = 'failed', 'Could not reach the gaming PC.'
    with _switch_lock:
        _switch = dict(_switch, state=state, finished_at=int(time.time()), message=message)
    with _lock:
        _last_poll = 0


def switch_engine(target, start=True):
    """Start switching the GPU to 'strata' or 'llama'. Returns (accepted, state)."""
    global _switch
    if target not in ('strata', 'llama'):
        return False, dict(error='Unknown engine')
    with _switch_lock:
        if _switch.get('state') == 'running':
            return False, dict(_switch, error='A switch is already running')
        _switch = dict(target=target, state='running', started_at=int(time.time()), message=None)
        state = dict(_switch)
    if start:
        threading.Thread(target=_run_switch, args=(target,), daemon=True).start()
    return True, state
