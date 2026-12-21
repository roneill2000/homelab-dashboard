"""Read-only local AI service and llama.cpp router inventory; no model loading."""
import concurrent.futures
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import re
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
# Basalt (Flash Smart :8090, Inkling :8093, Qwen4 :8095) on the gaming PC. /health is cheap and does not count as
# model activity.
# KV-streaming llama-server router on the gaming PC (qwen3.8-27b; same HTTP API and token as :8080).
KV_BASE = 'http://192.168.0.12:8092'
KV_URL = KV_BASE + '/v1'
INK_PORT = 8093  # Inkling 2 Mini on Basalt 0.5.7 (25 Nov 2026; was the NInfer-all router). Basalt-style /health.
FLASH_PORT = 8090  # Flash Smart on Basalt 0.5.7 (:8090, task Basalt-Flash), Basalt-style /health. IQ3 Flash
# (qwen3.8-flash-basalt) is retired there since 30 Nov 2026, so /health can still name it until the config changes.
QWEN4_PORT = 8095  # Qwen4-35B-A3B on Basalt (5 Dec 2026; task Basalt-Qwen4; replaced the mainline llama.cpp b12977
# router on :8094, kept stopped for rollback). Basalt-style /health.
NEMO_PORT = 8096   # NemoChonk-Nano-95B-A7B on custom 3-tier Basalt (18 Dec 2026; task Basalt-NemoChonk). Basalt-style /health.
GLIMMER_PORT = 8098  # Muse-Glimmer-1.5-30B EXL3 4.0bpw via tabbyAPI wrapper (19 Dec 2026; task EXL3-MuseGlimmer). Basalt-style /health.
_kv_state = {'token_samples': [], 'last_speed': None, 'last_active_at': 0, 'last_active_model': None,
             'last_slot_check': 0, 'stuck': None, 'watchdog': {}}
_pc_gpu = {'latest': None, 'history': [], 'error': None, 'last_try': 0}
# Hardware detail (20 Nov 2026): PCIe link in use and its maximum, SM/memory clocks, P-state 0-15 and the NVML
# clocks-event bitmask. All integers; a key the exporter did not send simply stays out of the sample.
GPU_KEYS = ('power_w', 'power_limit_w', 'temperature_c', 'utilization_pct', 'memory_util_pct', 'vram_used_mib',
            'vram_total_mib', 'fan_pct', 'clock_mhz', 'pcie_gen', 'pcie_gen_max', 'pcie_width', 'pcie_width_max',
            'sm_clock_mhz', 'mem_clock_mhz', 'pstate', 'clock_reasons')
# The System card of the Engine monitor (21 Nov 2026): the same four numbers Basalt's own monitor page shows, read
# by the PC exporter from Windows' own counters. Kept out of GPU_KEYS: they are not GPU readings and are not stored
# in the GPU history.
SYSTEM_KEYS = ('cpu_pct', 'ram_used_mib', 'ram_total_mib', 'disk_read_mb')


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
        sample = {k: raw.get(k) for k in GPU_KEYS + SYSTEM_KEYS if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool)}
        sample['name'] = raw.get('name') if isinstance(raw.get('name'), str) else None
        sample['observed_at'] = int(now)
        _pc_gpu['latest'] = sample
        _pc_gpu['error'] = None
        point = {'ts': int(now), **{k: sample.get(k) for k in ('power_w', 'temperature_c', 'utilization_pct', 'vram_used_mib')}}
        _pc_gpu['history'] = (_pc_gpu['history'] + [point])[-150:]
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


def fetch(url, token=None, timeout=4):
    """GET a JSON body. The Engine monitor uses its own 2 s timeout: a sleeping or half-awake PC must not hold a
    2 s poll open for 4 s (and a monitor poll runs every 2 s)."""
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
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
                if arg in ('--ctx-size', '-c', '--max-context'):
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


# Engines Ryan retired. Their ports are never contacted: Windows drops the packets (no refusal), so each check costs a
# full timeout. 21 Dec 2026: the broker asks every engine before each request, and :8090 (Flash Smart, retired 19 Dec)
# added 4.0 s to every turn of every local model for two days. Take a port out of here to bring its engine back.
RETIRED_PORTS = frozenset({8090})
CONNECT_TIMEOUT = 1.5  # a live PC accepts in ms; one lost SYN is retried after 1 s



def reach(port):
    """Open and close a connection to an engine's port, so a dead one fails after CONNECT_TIMEOUT, not fetch()'s 4 s."""
    socket.create_connection(('192.168.0.12', port), timeout=CONNECT_TIMEOUT).close()


def basalt(port=8090):
    if port in RETIRED_PORTS:
        raise ConnectionRefusedError(f'the engine on :{port} is retired')
    reach(port)
    result = fetch(f'http://192.168.0.12:{port}/health')
    # The three Basalt servers answer the /health shape with service 'basalt'.
    if result.get('service') != 'basalt':
        raise ValueError('Unexpected Basalt response')
    return dict(model=str(result.get('model') or '')[:80], loaded=result.get('loaded') is True,
                context_tokens=positive(result.get('max_context')), images=result.get('images') is True)


_basalt_hold = {}    # port -> (last live tok/s, at, model): keeps the speed ~5 s after a Basalt reply ends


def basalt_live(port, now):
    """Live decode speed from a loaded Basalt server's GET /metrics ('live' block), else None."""
    live = (fetch(f'http://192.168.0.12:{port}/metrics') or {}).get('live') or {}
    tps = live.get('tok_s')  # rolling decode rate; null between requests and while reading the prompt
    if isinstance(tps, (int, float)) and not isinstance(tps, bool) and tps > 0:
        _basalt_hold[port] = (round(tps, 1), now)
        return round(tps, 1), False
    held = _basalt_hold.get(port)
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


def apply_basalt_speed(result, now):
    """While the Local AI page is open and llama-server is idle, report the loaded Basalt server's live speed
    (Flash :8090, Inkling :8093, Qwen4 :8095; only one can hold the GPU)."""
    desk = result.get('desktop')
    with _lock:
        watching = now < _live_until
    if not watching or not desk or not desk.get('online') or desk.get('is_active'):
        return
    for key, port, engine in (('flash', FLASH_PORT, 'basalt'),
                              ('qwen4', QWEN4_PORT, 'q4basalt'), ('nemo', NEMO_PORT, 'nemobasalt'),
                              ('glimmer', GLIMMER_PORT, 'glimmerexl3')):
        st = result.get(key) or {}
        if not (st.get('online') and st.get('loaded')):
            continue
        try:
            got = basalt_live(port, now)
        except Exception:
            got = None
        if got:
            desk.update(active_speed=got[0], is_active=True, is_recent=got[1], active_model=st.get('model') or None,
                        active_engine=engine)
            return


def _decoded_count(slot):
    """How many tokens the active slot has decoded. llama-server sends next_token as a list of per-slot entries,
    older builds as one dict; 0 when the slot reports none."""
    tok = (slot or {}).get('next_token')
    if isinstance(tok, list) and tok:
        return int(tok[0].get('n_decoded') or 0)
    if isinstance(tok, dict):
        return int(tok.get('n_decoded') or 0)
    return 0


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
                # model so the GPU stops working (the router reloads it on the next request). Engines whose /slots
                # omits next_token (e.g. NInfer) cannot report token progress, so skip the counter watchdog there.
                if active_slot and 'next_token' in active_slot:
                    dec = _decoded_count(active_slot)
                    key = (loaded_model, active_slot.get('id_task'))
                    if state['stuck'] and state['stuck']['key'] == key and state['stuck']['decoded'] == dec:
                        if now - state['stuck']['since'] >= STUCK_SECONDS:
                            try:
                                unload(base_url, token, loaded_model)
                                state['watchdog'] = dict(action='unloaded', model=loaded_model, at=int(now),
                                                         stuck_seconds=int(now - state['stuck']['since']))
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
                    if 'next_token' in active_slot:
                        decoded = _decoded_count(active_slot)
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


def qwen4():
    """Qwen4-35B-A3B's Basalt server (:8095, 5 Dec 2026): the same /health shape as ink() and flash()."""
    return basalt(QWEN4_PORT)


def ink():
    return basalt(INK_PORT)


def flash():
    """Flash Smart's Basalt server (:8090), the same shape as ink(): model, loaded, context_tokens, images."""
    return basalt(FLASH_PORT)


def nemo():
    """NemoChonk-Nano-95B-A7B's Basalt server (:8096, 18 Dec 2026): the same /health shape as ink() and flash()."""
    return basalt(NEMO_PORT)


def glimmer():
    """Muse-Glimmer-1.5-30B's EXL3 lazy wrapper (:8098, 19 Dec 2026): Basalt-compatible /health."""
    return basalt(GLIMMER_PORT)


# --- Flash RAM tier and PC free RAM (spec dashboard-flash-ram-tier, 16 Dec 2026) -------------------------------
# Basalt sizes its RAM expert tier ONCE, at load time, from the RAM free at that moment, and keeps it until the
# engine reloads. A load made while a game or browser held the RAM keeps the small tier for the whole session: decode
# falls from ~50-57 tok/s to ~30-35.
#
# The tier comes from the running engine's own GET :8090/metrics block (`engine.ram_experts_mib`, the same value as
# `engine.arena_mib`; checked live on 16 Dec 2026, Basalt 0.8.0: 13946 MiB, unchanged across samples, so it is the
# load-time allocation and not a usage gauge). GET :8090/api/logs is the fallback only: on 16 Dec it answered with
# the NEWEST 500 of its 2954 entries and ignored limit/before/n, and its own window reached back only about an hour
# from the load, so the `loaded ... ram=X.XGiB` line is not reachable from the dashboard once an engine has been up
# a while. Its own number for that load was ram=14.2GiB against ram_experts_mib 13.6 GiB - the two account slightly
# differently (about 0.6 GiB here), and the low-RAM threshold is coarse enough for it not to matter.
# Free RAM comes from the PC's own exporter (:9835). Both are cached here and read only from the collector thread:
# no request thread ever waits on them, an asleep PC is never probed or woken, and every field stays None when a read
# fails (spec hard rule: never block /api/status or the GPU broker).
FLASH_RAM_LOW_GIB = 11.0    # below this a loaded Flash runs slow until it is unloaded and reloaded with more free RAM
RAM_PROBE_INTERVAL = 45.0   # seconds between probes (spec: TTL 30-60 s)
RAM_PROBE_TIMEOUT = 1.5     # the same short timeout the broker's RAM read uses
RAM_TIER_RE = re.compile(r'\bloaded\b.*?\bram=(\d+(?:\.\d+)?)\s*GiB', re.IGNORECASE)
_flash_ram = {'at': 0.0, 'seen_at': 0.0, 'free_mib': None, 'total_mib': None, 'tier_gib': None, 'log_cursor': 0, 'error': None}


def parse_ram_tier(lines):
    """The RAM tier in GiB from the newest `loaded ... ram=X.XGiB` line. Takes Basalt's log rows ({'msg': ...}) or
    plain strings; None when no line carries a tier. Rows with an engine timestamp are ordered by it, otherwise
    Basalt's own order is kept (newest last, as monitor_logs collects it)."""
    hits = []
    for order, line in enumerate(lines or []):
        msg = line.get('msg') if isinstance(line, dict) else line
        if not isinstance(msg, str):
            continue
        when = line.get('t') if isinstance(line, dict) else None
        when = when if isinstance(when, (int, float)) and not isinstance(when, bool) else None
        for m in RAM_TIER_RE.finditer(msg):
            hits.append((order, when, float(m.group(1))))
    if not hits:
        return None
    if all(h[1] is not None for h in hits):
        return max(hits, key=lambda h: h[1])[2]
    return hits[-1][2]


def pc_ram_mib(now):
    """(used_mib, total_mib) of the gaming PC: the collector's own GPU sample while it is fresh (already read every
    2 s while the Local AI page is open), otherwise one short read of the PC exporter. (None, None) when unknown."""
    with _lock:
        sample = copy.deepcopy(_pc_gpu.get('latest'))
    if isinstance(sample, dict):
        at, used, total = sample.get('observed_at'), sample.get('ram_used_mib'), sample.get('ram_total_mib')
        if (isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= now - at <= RAM_PROBE_INTERVAL
                and isinstance(used, (int, float)) and isinstance(total, (int, float)) and total > 0):
            return used, total
    raw = fetch(PC_GPU_URL, timeout=RAM_PROBE_TIMEOUT)
    used, total = (raw or {}).get('ram_used_mib'), (raw or {}).get('ram_total_mib')
    if isinstance(used, (int, float)) and isinstance(total, (int, float)) and total > 0:
        return used, total
    return None, None


def flash_ram_tier_metrics(base):
    """The RAM expert tier of the loaded engine in GiB, from its own /metrics block (Basalt 0.8.0 and newer:
    engine.ram_experts_mib, allocated once at load). None when the engine reports no such key."""
    engine = (fetch(f'{base}/metrics', timeout=RAM_PROBE_TIMEOUT) or {}).get('engine')
    mib = monitor_num((engine or {}).get('ram_experts_mib')) if isinstance(engine, dict) else None
    return round(mib / 1024, 1) if mib is not None and mib > 0 else None


def flash_ram_tier_read(base, after):
    """The fallback for an engine with no ram_experts_mib: one read of its log window, for (GiB tier of the newest
    `loaded ... ram=` line seen, cursor). Basalt serves only its newest 500 entries here and the cursor moving
    backwards means the engine restarted, so the caller re-reads from the start."""
    payload = fetch(f'{base}/api/logs?after={after}', timeout=RAM_PROBE_TIMEOUT)
    if not isinstance(payload, dict):
        return None, after
    last = monitor_num(payload.get('last'))
    if last is not None and last < after:
        return None, 0
    tier = parse_ram_tier(payload.get('lines'))
    return tier, (int(last) if last is not None else after)


def ram_probe(now=None):
    """Refresh the cached RAM fields in the collector thread: at most every RAM_PROBE_INTERVAL, and only while the
    collector already reports the gaming PC awake, so a sleeping PC is never probed and never woken. A failed read
    keeps the previous value; the tier resets when Flash reports unloaded (the next load sizes a new tier)."""
    now = now if isinstance(now, (int, float)) and not isinstance(now, bool) else time.time()
    with _lock:
        if now - _flash_ram['at'] < RAM_PROBE_INTERVAL:
            return
        _flash_ram['at'] = now
        flash = copy.deepcopy(_latest.get('flash')) or {}
    if not pc_awake(now):
        return
    loaded = flash.get('online') is True and flash.get('loaded') is True
    error = None
    if loaded:
        with _lock:
            after, base = _flash_ram['log_cursor'], basalt_base(FLASH_PORT)
        try:
            tier = flash_ram_tier_metrics(base)
            if tier is None:                     # an engine that reports no tier key: ask its log instead
                tier, after = flash_ram_tier_read(base, after)
                with _lock:
                    _flash_ram['log_cursor'] = after
            with _lock:
                _flash_ram['seen_at'] = now      # the engine answered: the readings are current
                if tier is not None:
                    _flash_ram['tier_gib'] = tier
        except Exception:
            error = 'engine readings unavailable'
    else:
        with _lock:
            _flash_ram['tier_gib'], _flash_ram['log_cursor'] = None, 0
    try:
        used, total = pc_ram_mib(now)
        with _lock:
            if used is not None and total is not None:
                _flash_ram['free_mib'], _flash_ram['total_mib'] = total - used, total
                _flash_ram['seen_at'] = now      # the PC exporter answered: the readings are current
    except Exception:
        error = error or 'PC RAM unavailable'
    with _lock:
        _flash_ram['error'] = error


def ram_block(flash=None):
    """The Flash RAM fields for /api/storage's `ai` section, read from the cache only (nothing is fetched here).
    Every field is None while unknown, so the card can say nothing instead of guessing."""
    flash = flash if isinstance(flash, dict) else {}
    loaded = flash.get('online') is True and flash.get('loaded') is True
    with _lock:
        cached = dict(_flash_ram)
    free, total, tier = cached['free_mib'], cached['total_mib'], cached['tier_gib'] if loaded else None
    gib = lambda mib: round(mib / 1024, 1) if isinstance(mib, (int, float)) and not isinstance(mib, bool) else None
    return {'pc_ram_free_gib': gib(free), 'pc_ram_total_gib': gib(total),
            'flash_ram_tier_gib': round(tier, 1) if isinstance(tier, (int, float)) else None,
            'flash_ram_low': bool(loaded and isinstance(tier, (int, float)) and tier < FLASH_RAM_LOW_GIB),
            'observed_at': int(cached['seen_at']) if isinstance(cached['seen_at'], (int, float)) and cached['seen_at'] else None,
            'error': cached['error']}


def collect(now=None, min_interval=1.0):
    global _last_poll
    now = now or time.time()
    with _lock:
        if now - _last_poll < min_interval:
            return
        _last_poll = now
        prior = copy.deepcopy(_latest)
    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        # 'kv': the KV-streaming llama-server router (qwen3.8-27b, :8092)
        # 'flash': Basalt serving Flash Smart (:8090). Inkling (:8093) retired 18 Dec 2026.
        futures = {k: pool.submit(fn) for k, fn in [
            ('webui', webui),
            ('desktop', desktop),
            ('kv', kv),
            ('qwen4', qwen4),   # Qwen4-35B-A3B on Basalt (:8095, 5 Dec 2026)
            ('flash', flash),
            ('nemo', nemo),     # NemoChonk-Nano-95B-A7B on Basalt (:8096, 18 Dec 2026)
            ('glimmer', glimmer),  # Muse-Glimmer-1.5-30B EXL3 (:8098, 19 Dec 2026)
        ]}
        for key, future in futures.items():
            old = prior.get(key, {})
            try:
                value = future.result()
                result[key] = dict(value, online=True, last_attempt_at=int(now), last_success_at=int(now), error=None)
            except Exception:
                result[key] = dict(old, online=False, last_attempt_at=int(now), error='Source unavailable')
    apply_kv_speed(result)
    apply_basalt_speed(result, now)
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
            try:
                monitor_collect()   # the Engine monitor payload; gated on request_live() and its own 2 s interval
            except Exception:
                pass
            try:
                ram_probe()         # Flash RAM tier + PC free RAM; own 45 s interval, awake PC only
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


def pc_awake_detail(now=None):
    """The one awake signal for the whole dashboard: True when any known source says the gaming PC is up.
    The GPU exporter (:9835, NVML) is trusted only while its newest sample is <=30 s old; engine sources are
    trusted while the collector reports them online. Returns (online, via, observed_at)."""
    now = now if isinstance(now, (int, float)) else time.time()
    with _lock:
        latest = copy.deepcopy(_latest)
        gpu = copy.deepcopy(_pc_gpu)
    sample = (gpu or {}).get('latest')
    if isinstance(sample, dict):
        at = sample.get('observed_at')
        if isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= now - at <= 30:
            return True, 'gpu-exporter', int(at)
    for key in ('desktop', 'kv', 'qwen4', 'flash', 'nemo', 'glimmer'):
        src = latest.get(key) or {}
        if src.get('online') is True:
            at = src.get('last_success_at') or src.get('observed_at') or now
            return True, key, int(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else int(now)
    return False, None, None


def pc_awake(now=None):
    """True when the gaming PC reads as awake (any fresh source above)."""
    return pc_awake_detail(now)[0]


def snapshot():
    with _lock:
        result = copy.deepcopy(_latest)
    online, via, observed_at = pc_awake_detail()
    result['pc'] = dict(online=online, via=via, observed_at=observed_at)
    result['ram'] = ram_block(result.get('flash'))   # cached Flash RAM tier / PC free RAM (16 Dec 2026)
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


SWITCH_TIMEOUT = 1200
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


def basalt_post(path, port=8090, body=None):
    base = f'http://192.168.0.12:{port}'
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(), method='POST', headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=SWITCH_TIMEOUT) as response:
        return response.status


def wait_basalt(loaded, timeout=SWITCH_TIMEOUT, sleep=time.sleep, port=8090, every=0.5):
    # every: /health is a cheap local call; the old 5 s poll left each GPU switch idle for up to 5 s per wait (8 Nov 2026)
    until = time.time() + timeout
    while time.time() < until:
        try:
            if basalt(port).get('loaded') is loaded:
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
    """Free the GPU across all engines (the dashboard's Pause action). Under the shared switch lock, so it
    cannot interleave with a broker swap. Each engine is best-effort: an unreachable server (PC asleep, a game
    already stopped it) holds no VRAM and is reported, not an error. Returns {'llama': ..., 'kvllama': ...,
    'q4basalt': ..., 'basalt': ..., 'inkbasalt': ...} with per-engine results."""
    results = {}
    with gpu_switch():
        for name, fn in (('llama', unload_llama), ('kvllama', unload_kvllama)):
            try:
                fn()
                results[name] = 'unloaded'
            except Exception as exc:
                # URLError is an OSError subclass: a dead network path is 'unreachable', not a failure.
                results[name] = 'unreachable' if isinstance(exc, OSError) else 'failed'
        for name, port in (('basalt', FLASH_PORT), ('q4basalt', QWEN4_PORT),
                           ('nemobasalt', NEMO_PORT), ('glimmerexl3', GLIMMER_PORT)):
            try:
                st = basalt(port)
            except Exception:
                results[name] = 'unreachable'
                continue
            try:
                if st.get('loaded') is True:
                    basalt_post('/unload', port=port)
                    wait_basalt(False, timeout=120, port=port)
                results[name] = 'unloaded' if st.get('loaded') is True else 'not-loaded'
            except Exception:
                results[name] = 'failed'
    return results


# ---- Engine monitor (21 Nov 2026) -----------------------------------------------------------------------
# The Engine monitor panel at the top of Local AI copies Basalt's own monitor page (MIT, Jesus Gulfo), so it reads
# the same numbers from the same places. While Basalt (:8090) is the loaded engine: its GET /metrics (engine, live,
# requests, best, totals, hardware, history), GET /slots and GET /api/logs?after=n. For every other engine: what
# this module already measures (the loaded model, live tok/s), the broker's GET /queue/status, the recorded request
# log (ai_history) and the PC's own exporter for the GPU and System readings. Fetched at most every
# MONITOR_INTERVAL, only while the Local AI page is open (request_live()), and only after an engine answered: an
# asleep PC is not probed, no request reaches the GPU broker's queue or a model endpoint, and Basalt's /slots is
# polled no faster than its own page polls it. The GPU and System cards always prefer the PC's own exporter
# (:9835), which also reports the fan, clocks, P-state and throttle reasons Basalt does not send.
# Three Basalt servers since 5 Dec 2026: Flash (:8090), Inkling 2 Mini (:8093) and Qwen4-35B-A3B (:8095). The
# panel reads whichever holds a model (only one can: one GPU); the log cursor starts again when it changes.
BASALT_PORTS = (8090, 8095, 8096, 8098)
BASALT_BASE = 'http://192.168.0.12:8090'
BASALT_METRICS = BASALT_BASE + '/metrics'
BASALT_SLOTS = BASALT_BASE + '/slots'
BASALT_LOGS = BASALT_BASE + '/api/logs'


def basalt_base(port):
    return f'http://192.168.0.12:{port}'
BROKER_QUEUE_URL = 'http://127.0.0.1:8000/queue/status'
MONITOR_INTERVAL = 2.0     # the same 2 s the GPU exporter and the live feed use
MONITOR_TIMEOUT = 2.0
MONITOR_HIST = 60          # one chart window: the last 60 seconds
MONITOR_REQUESTS = 12      # Basalt's own /metrics request list is 12 rows
MONITOR_LOG_LINES = 120    # the log window kept for the panel
MONITOR_REQUEST_HOURS = 24 # the request list and best rates of an engine with no monitor API of its own
# engine id -> key in _latest, in the order the panel prefers when more than one could be described
MONITOR_ENGINES = (('llama', 'desktop'), ('kvllama', 'kv'), ('q4basalt', 'qwen4'), ('basalt', 'flash'), ('nemobasalt', 'nemo'), ('glimmerexl3', 'glimmer'))
_monitor = {'at': 0.0, 'payload': None, 'logs': [], 'log_last': 0, 'logs_reset': None}
# The engine's own Prometheus page (Basalt's monitor_port, 8081 in the sample): the expert totals and the time to
# first byte, the two numbers the engine keeps as counters and histograms instead of a JSON block. Read at most
# every ENGINE_INTERVAL, separately from /metrics so the JSON poll stays 2 s. 'basalt:8081' is the same engine
# monitor page as :8090, so it is not a second thing to wake.
# Basalt 0.5.0 serves no Prometheus page (no monitor port; checked 21 Nov 2026), so no engine is listed: reading
# a dead port cost the collector loop a 2 s timeout every ENGINE_INTERVAL. Add an engine here once it has one.
ENGINE_METRICS = {}   # engine id -> its metrics page
ENGINE_INTERVAL = 5.0        # seconds between reads of an engine's Prometheus page
ENGINE_MAX_ROWS = 5000       # a read stops here: a big text page must not block the loop
ENGINE_CACHE = {}            # engine id -> {'at','sample','error'}; also holds the counters of the previous read
ENGINE_CUM = {}              # cumulative name|engine/model -> value, from the previous read


def monitor_num(value):
    """A number the panel can show: int or float, never a bool, never NaN."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else None


def monitor_mib(value):
    """Bytes to whole MiB: Basalt reports VRAM and RAM in bytes, the exporter and the panel use MiB."""
    n = monitor_num(value)
    return int(round(n / 1048576)) if n is not None else None


def monitor_series(values, count=MONITOR_HIST):
    """A chart series: the last `count` values, None where the engine reported none, padded to `count` so a card
    keeps its shape (Basalt's tail(), MIT, Jesus Gulfo)."""
    out = [monitor_num(v) for v in values][-count:] if isinstance(values, list) else []
    return [None] * (count - len(out)) + out


def monitor_history(now):
    """The GPU chart series from the exporter's own samples, the last MONITOR_HIST seconds. Empty when the exporter
    is not answering, so the panel can fall back to the engine's own samples."""
    with _lock:
        samples = [s for s in _pc_gpu['history'] if monitor_num(s.get('ts')) is not None and s['ts'] >= now - MONITOR_HIST]
    return {'load': [s.get('utilization_pct') for s in samples], 'power': [s.get('power_w') for s in samples],
            'temp': [s.get('temperature_c') for s in samples]}


def basalt_gpu(metrics):
    """Basalt's hardware.gpus[0], in the exporter's own field names, so one card reads either source. The three
    60 second sparklines are Basalt's own history.gpus[0] arrays (one sample per second, like its monitor page)."""
    g = next((x for x in ((metrics.get('hardware') or {}).get('gpus') or []) if isinstance(x, dict)), {})
    s = next((x for x in ((metrics.get('hardware_static') or {}).get('gpus') or []) if isinstance(x, dict)), {})
    h = next((x for x in ((metrics.get('history') or {}).get('gpus') or []) if isinstance(x, dict)), {})
    return {'name': s.get('name') if isinstance(s.get('name'), str) else None,
            'utilization_pct': monitor_num(g.get('util')), 'temperature_c': monitor_num(g.get('temp')),
            'power_w': monitor_num(g.get('power')), 'power_limit_w': monitor_num(g.get('power_limit')),
            'vram_used_mib': monitor_mib(g.get('mem_used')), 'vram_total_mib': monitor_mib(g.get('mem_total')),
            'pcie_gen': monitor_num(g.get('pcie_gen')), 'pcie_gen_max': monitor_num(g.get('pcie_gen_max')),
            'pcie_width': monitor_num(g.get('pcie_width')), 'pcie_width_max': monitor_num(g.get('pcie_width_max')),
            'hist': {'load': monitor_series(h.get('util')), 'power': monitor_series(h.get('power')),
                     'temp': monitor_series(h.get('temp'))}}


def basalt_system(metrics):
    """Basalt's hardware block (CPU %, RAM, disk read) plus its static CPU and driver line."""
    hw, st = metrics.get('hardware') or {}, metrics.get('hardware_static') or {}
    text = lambda k: st.get(k) if isinstance(st.get(k), str) else (str(st[k]) if st.get(k) is not None else None)
    return {'cpu_pct': monitor_num(hw.get('cpu')), 'ram_used_mib': monitor_mib(hw.get('ram_used')),
            'ram_total_mib': monitor_mib(hw.get('ram_total')), 'disk_read_mb': monitor_num(hw.get('disk_read_mb')),
            'cpu_name': text('cpu_name'), 'cores': monitor_num(st.get('cores')),
            'driver': text('driver'), 'cuda': text('cuda')}


def basalt_context(metrics, slots):
    """One slot's window, used against the window size (Basalt's contextPane, MIT, Jesus Gulfo)."""
    slot = slots[0] if slots and isinstance(slots[0], dict) else {}
    used, window = monitor_num(slot.get('ctx_used')), monitor_num(slot.get('n_ctx'))
    window = window or monitor_num((metrics.get('engine') or {}).get('context'))
    return {'used': used, 'max': window, 'pct': int(round(used / window * 100)) if (used is not None and window) else None}


def basalt_requests(metrics):
    """The newest finished requests, as Basalt reports them (id, endpoint, output, rate, duration, prompt, reused)."""
    out = []
    for r in (metrics.get('requests') or [])[:MONITOR_REQUESTS]:
        if not isinstance(r, dict):
            continue
        out.append({'id': r.get('id') if isinstance(r.get('id'), str) else None,
                    'time': monitor_num(r.get('time')), 'path': r.get('path') if isinstance(r.get('path'), str) else None,
                    'out': monitor_num(r.get('output_tokens')), 'tps': monitor_num(r.get('decode_tok_s')),
                    'dur': monitor_num(r.get('duration_s')), 'prompt': monitor_num(r.get('prompt_tokens')),
                    'reused': monitor_num(r.get('reused')), 'prompt_ms': monitor_num(r.get('prompt_ms')),
                    'ttfb': monitor_num(r.get('ttft_s')), 'hit': monitor_num(r.get('hit_rate')),
                    'pcie_share': monitor_num(r.get('pcie_share')), 'ssd_share': monitor_num(r.get('ssd_share')),
                    'slot': monitor_num(r.get('slot')),   # which slot served it, shown when the engine runs more than one
                    'finish': r.get('finish') if isinstance(r.get('finish'), str) else None})
    return out


def basalt_speed(metrics, requests):
    """The Speed card, copied from Basalt's drawHero (MIT, Jesus Gulfo): the live rate while the engine runs,
    otherwise the newest finished request that has one. The charts are the engine's own 60 one-second samples."""
    live, hist, best = metrics.get('live') or {}, metrics.get('history') or {}, metrics.get('best') or {}
    generating, reading = live.get('state') == 'generating', live.get('state') == 'reading'
    live_dec = monitor_num(live.get('tok_s')) if generating else None
    last_dec = next((r['tps'] for r in requests if r['tps'] is not None), None)
    read_of = lambda r: (r['prompt'] or 0) - min(r['reused'] or 0, r['prompt'] or 0)
    last_pre = next((read_of(r) / (r['prompt_ms'] / 1000) for r in requests
                     if r['prompt_ms'] and read_of(r) > 0), None)
    live_pre = monitor_num(live.get('prefill_tok_s_mean')) if reading else None
    last = requests[0] if requests else {}
    chip = None
    conv = metrics.get('conversation')
    if isinstance(conv, dict) and monitor_num(conv.get('parked')) and conv['parked'] >= 1 and not generating:
        chip = f"{conv['parked']} chat{'s' if conv['parked'] > 1 else ''} cached · {monitor_mib(conv.get('bytes')) or 0} GiB"

    def best_of(block):
        block = block if isinstance(block, dict) else {}
        return {'tps': monitor_num(block.get('tok_s')), 'id': block.get('id') if isinstance(block.get('id'), str) else None,
                'tokens': monitor_num(block.get('output_tokens')) or monitor_num(block.get('read_tokens')),
                'time': monitor_num(block.get('time'))}
    return {'decode': live_dec if live_dec is not None else last_dec,
            'decode_note': 'Decode' if live_dec is not None else ('Decode · Last request' if last_dec is not None else 'Decode'),
            'decode_hist': monitor_series(hist.get('tok_s')),
            'prefill': live_pre if live_pre else last_pre,
            'prefill_note': 'Prefill' if live_pre else ('Prefill · Last request' if last_pre is not None else 'Prefill'),
            'prefill_hist': monitor_series(hist.get('prefill_tok_s_mean')),
            'prompt': last.get('prompt'), 'prompt_ms': last.get('prompt_ms'), 'reused': last.get('reused'),
            'hit_pct': int(round(last['reused'] / last['prompt'] * 100)) if (last.get('prompt') and last.get('reused') is not None) else None,
            'best_decode': best_of(best.get('decode')), 'best_prefill': best_of(best.get('prefill')),
            'window': 'since the engine started', 'chip': chip}


def basalt_experts(metrics, requests):
    """The Experts card, copied from Basalt's drawSide and drawWeights (MIT, Jesus Gulfo): where the last request's
    routed experts came from, or for a dense model where its weights sit. Fractions for experts, bytes for weights."""
    eng = metrics.get('engine') or {}
    req = requests[0] if requests else {}
    spill = eng.get('spill') if isinstance(eng.get('spill'), dict) else None
    if monitor_num(eng.get('host_weight_bytes')) is not None:      # a dense model: no experts, weights only
        b = lambda v: monitor_num(v) if (monitor_num(v) or 0) > 0 else 0
        ram = b(eng.get('host_weight_bytes')) + b(eng.get('host_embedding_bytes')) + b(eng.get('host_vision_bytes'))
        gpu = monitor_num(eng.get('gpu_weight_bytes'))
        tiers = [['VRAM', gpu if gpu is not None else 0], ['RAM', ram]]
        if spill:
            tiers.append(['SSD', b(spill.get('bytes'))])
        off = (gpu or 0) + ram + (b(spill.get('bytes')) if spill else 0)
        note = 'SSD in use' if (spill and b(spill.get('bytes'))) else ('RAM in use' if ram else 'On the GPU')
        return {'kind': 'weights', 'unit': 'bytes', 'note': note, 'tiers': tiers,
                'warn': (f'{round(spill["bytes"] / 1073741824, 1)} GiB of weights on SSD' if (spill and b(spill.get('bytes')))
                         else (f'{round(ram / 1073741824, 1)} GiB of weights in RAM' if ram else None)) if off else None}
    total, resident = monitor_num(eng.get('expert_total')), monitor_num(eng.get('expert_slots'))
    holds = bool(resident is not None and total and resident >= total)
    hit = 1 if holds else (monitor_num(req.get('hit')) if req.get('hit') is not None else None)
    peer = monitor_num(req.get('pcie_share')) if req.get('pcie_share') else None
    ssd = (monitor_num(req.get('ssd_share')) if req.get('ssd_share') is not None else (None if hit is None else 0)) if spill else 0
    tiers = [['VRAM', None if hit is None else hit * (1 - (peer or 0))]]
    if peer is not None:
        tiers.append(['Peer', peer])
    tiers.append(['CPU', None if hit is None else max(0, (1 - hit) * (1 - (peer or 0)) - (ssd or 0))])
    if spill:
        tiers.append(['SSD', ssd])
    return {'kind': 'experts', 'unit': 'fraction',
            'note': 'SSD in use' if spill else ('All in VRAM' if holds else 'Last request'), 'tiers': tiers,
            'spill': {'experts': monitor_num(spill.get('experts')), 'bytes': monitor_num(spill.get('bytes'))} if spill else None,
            'warn': None}


def basalt_totals(metrics):
    t = metrics.get('totals') if isinstance(metrics.get('totals'), dict) else {}
    return {k: monitor_num(t.get(k)) for k in ('requests', 'prompt', 'reused', 'written', 'prompt_ms', 'decode_ms', 'since')}


# Engines with a Prometheus metrics page of their own (engine id -> it is read by backend/engine_metrics.py). An
# engine not listed here is skipped, so its panel costs the engine nothing.
MONITOR_METRIC_ENGINES = ('basalt',)


def engine_metrics(payload):
    """Add the two readings only an engine's own Prometheus page has: the expert totals (how many experts exist,
    where they sit, how many were routed, and how fast) and the time to first byte (mean, median, p95). Counters
    only, read at most every ENGINE_INTERVAL, so nothing here makes an engine compute anything or loads a model."""
    if payload.get('engine') not in MONITOR_METRIC_ENGINES:
        return
    try:
        import engine_metrics
        cached = engine_metrics.read(payload['engine'], model=payload.get('model'))
    except Exception as exc:
        if payload.get('experts') is not None:
            payload['experts']['error'] = f'engine metrics: {str(exc)[:80]}'
        return
    sample, experts = cached.get('sample'), payload.get('experts')
    if not sample:
        if cached.get('error') and experts is not None:
            experts['error'] = f"engine metrics: {cached['error']}"
        return
    rows = sample['experts']
    # A row is only used when it is the model the panel describes: the expert totals of a KV router's draft model
    # must not be shown under the name of its final model.
    key = next((k for k, row in sorted(rows.items()) if row.get('model') and row['model'] == payload.get('model')), None)
    if key is None and len(rows) == 1 and not payload.get('model'):
        key = next(iter(sorted(rows)))
    if experts is not None and key:
        totals = dict(rows[key])
        totals['rates_over'] = engine_metrics.ENGINE_INTERVAL     # the seconds each rate is measured over
        totals['error'] = cached.get('error')
        experts['totals'] = totals
    if payload.get('speed') is not None and sample['ttft']:
        first, *rest = sorted(sample['ttft'].items())
        # The row key is `engine/model`, so the models the histogram covers can be listed without guessing.
        payload['speed']['ttft'] = dict(first[1], models=sorted({key.split('/', 1)[1] for key, _ in [first] + rest if '/' in key}))

def basalt_state(metrics):
    """The state word, copied from Basalt's stateWord and draw (MIT, Jesus Gulfo): the phase names a single running
    request (Thinking, Answering, Tool call), a queue is counted, an engine with no model loaded says so."""
    live = metrics.get('live') or {}
    models = [m for m in (metrics.get('models') or []) if isinstance(m, dict)]
    state = str(live.get('state') or 'idle')
    def status(m):
        s = m.get('status') if isinstance(m.get('status'), dict) else {}
        return s.get('value')
    load = live.get('load') if (state == 'loading' and isinstance(live.get('load'), dict)) else None
    weights = bool(load and load.get('kind') != 'wake')
    none = bool(models) and not any(status(m) in ('loaded', 'loading') for m in models)
    label, phase = state.capitalize(), live.get('phase')
    if state == 'generating' and (live.get('slots') or {}).get('active') == 1 and isinstance(phase, str):
        if phase in ('thinking', 'answering'):
            label = phase.capitalize()
        elif phase.startswith('writing a tool call') or phase == 'tool call complete':
            label = 'Tool call'
    if weights:
        label = 'Loading'
    elif load:
        label = 'Waking up'
    elif (monitor_num(live.get('queued')) or 0) > 0:
        label = f'{label} · {live["queued"]} queued'
    elif none:
        label = 'Load failed' if any(status(m) == 'failed' for m in models) else 'No model'
    return {'state': state, 'label': label, 'phase': phase if isinstance(phase, str) else None,
            'load_percent': monitor_num((load or {}).get('percent')) if weights else None,
            'queued': monitor_num(live.get('queued')) or 0}


def monitor_logs(now, running, base=BASALT_BASE):
    """New engine log lines (Basalt's GET /api/logs?after=n, MIT, Jesus Gulfo). The cursor moving backwards means the
    engine restarted: the window is cleared and one note is left in its place. Asked only while Basalt is the
    monitor engine; the window is cleared when it is not."""
    if not running:
        with _lock:
            _monitor.update(logs=[], log_last=0, logs_reset=None)
        return []
    with _lock:
        if _monitor.get('log_base', BASALT_BASE) != base:   # another Basalt server: its own cursor from 0
            _monitor.update(logs=[], log_last=0, logs_reset=None, log_base=base)
        after, kept, reset = _monitor['log_last'], list(_monitor['logs']), _monitor['logs_reset']
    try:
        payload = fetch(f'{base}/api/logs?after={after}', timeout=MONITOR_TIMEOUT)
    except Exception:
        return kept
    if not isinstance(payload, dict):
        return kept
    last = monitor_num(payload.get('last'))
    lines = [l for l in (payload.get('lines') or []) if isinstance(l, dict)]
    if last is not None and last < after:
        kept, reset, after = [], int(now), 0
    else:
        kept += [{'t': monitor_num(l.get('t')), 'lvl': l.get('lvl') if isinstance(l.get('lvl'), str) else 'info',
                  'src': l.get('src') if isinstance(l.get('src'), str) else None,
                  'msg': l.get('msg') if isinstance(l.get('msg'), str) else ''} for l in lines][-MONITOR_LOG_LINES:]
        if last is not None:
            after = int(last)
        if lines:
            reset = None
    with _lock:
        _monitor.update(logs=kept, log_last=after, logs_reset=reset)
    return kept


def engine_requests(model=None):
    """The newest finished requests (newest first) of the loaded model, for an engine with no request list of its own,
    read from the dashboard's own request log (ai_history, written by the GPU broker). Nothing is asked of the engine
    or the broker. The log's prompt_n is the tokens READ (cache_n came from the cache), so 'prompt' here is their sum:
    the whole prompt, as Basalt reports it (the panel's cache hit read 18,056% before, 21 Nov 2026)."""
    try:
        import ai_history
        rows = ai_history.recent(limit=MONITOR_REQUESTS, hours=MONITOR_REQUEST_HOURS, model=model)
    except Exception:
        return []
    out = []
    for r in rows:
        read, cached = monitor_num(r.get('prompt_n')), monitor_num(r.get('cache_n'))
        whole = (read or 0) + (cached or 0) if (read is not None or cached is not None) else None
        out.append({'id': None, 'time': monitor_num(r.get('ts')), 'path': '/v1/chat/completions',
                    'out': monitor_num(r.get('gen_n')), 'tps': monitor_num(r.get('gen_tps')),
                    'dur': monitor_num(r.get('wall_s')), 'prompt': whole,
                    'reused': cached, 'prompt_ms': None, 'prompt_tps': monitor_num(r.get('prompt_tps')),
                    'ttfb': monitor_num(r.get('ttfb_s')), 'finish': 'stop' if r.get('ok') else 'error',
                    'client': r.get('client') if isinstance(r.get('client'), str) else None,
                    'queued': monitor_num(r.get('queued_s')), 'swap': r.get('swap') if isinstance(r.get('swap'), str) else None})
    return out


def broker_queue():
    """The GPU session-lease queue (GET /queue/status on the broker, localhost, never GPU work), shaped like
    Basalt's own queue rows so the Queue tab reads one shape. Prompt sizes are not part of a lease."""
    try:
        data = fetch(BROKER_QUEUE_URL, timeout=MONITOR_TIMEOUT)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    row = lambda d: {'api': d.get('client') or d.get('session') or 'client', 'prompt_tokens': None,
                     'waited_s': monitor_num(d.get('age_s'))}
    holder = data.get('holder') if isinstance(data.get('holder'), dict) else None
    rows = [row(q) for q in (data.get('queue') or []) if isinstance(q, dict)][:MONITOR_REQUESTS]
    return {'count': len(rows), 'rows': rows, 'note': 'GPU lease queue',
            'holder': ({'api': holder.get('client') or holder.get('session') or 'client',
                        'state': holder.get('state') if isinstance(holder.get('state'), str) else None,
                        'held_s': monitor_num(holder.get('hold_s'))} if holder else None)}


def monitor_engine(prior):
    """Which engine the panel describes: the one holding a model on the GPU. llama-server first (it answers the
    dashboard's own chats), then the KV router, then the Basalt servers. (None, None) when nothing is loaded."""
    for key, latest_key in MONITOR_ENGINES:
        st = prior.get(latest_key) or {}
        if not st.get('online'):
            continue
        if key in ('llama', 'kvllama'):
            if any(m.get('state') == 'loaded' for m in (st.get('models') or []) if isinstance(m, dict)):
                return key, st
        elif st.get('loaded') is True:
            return key, st
    return None, None


def engine_speed(requests, live_speed, generating):
    """Decode and prefill for an engine with no speed history of its own: the live rate the normal polling already
    measures, else the newest recorded request that has a rate. 'Best' is the best of the last 24 hours."""
    rates = [r['tps'] for r in requests if r['tps'] is not None]
    live = monitor_num(live_speed) if generating else None
    last = rates[0] if rates else None
    pre = next((r['prompt_tps'] for r in requests if r.get('prompt_tps')), None)
    return {'decode': live if live is not None else last,
            'decode_note': 'Decode' if live is not None else ('Decode · Last request' if last is not None else 'Decode'),
            'decode_hist': [], 'prefill': pre,
            'prefill_note': 'Prefill · Last request' if pre is not None else 'Prefill', 'prefill_hist': [],
            'prompt': requests[0].get('prompt') if requests else None, 'prompt_ms': None,
            'reused': requests[0].get('reused') if requests else None,
            'hit_pct': (int(round(requests[0]['reused'] / requests[0]['prompt'] * 100))
                        if (requests and requests[0].get('prompt') and requests[0].get('reused') is not None) else None),
            'best_decode': {'tps': max(rates) if rates else None, 'id': None, 'tokens': None, 'time': None},
            'best_prefill': {'tps': max((r['prompt_tps'] for r in requests if r.get('prompt_tps')), default=None),
                             'id': None, 'tokens': None, 'time': None},
            'window': f'last {MONITOR_REQUEST_HOURS} hours', 'chip': None}


def engine_model(st):
    """The model an engine without a monitor page serves now: the active one, else the loaded one, else its own."""
    models = [m for m in (st.get('models') or []) if isinstance(m, dict)]
    loaded = next((m for m in models if m.get('state') == 'loaded'), None)
    return st.get('active_model') or (loaded or {}).get('id') or st.get('model') or None


def engine_context(requests, window):
    """The window the newest finished request filled (its whole prompt plus its answer) against the window size;
    the engine itself is not asked. None without a window; 'used' None without a request."""
    if not window:
        return None
    last = requests[0] if requests else {}
    used = (last.get('prompt') or 0) + (last.get('out') or 0) if (last.get('prompt') is not None) else None
    used = min(used, window) if used is not None else None
    return {'used': used, 'max': window, 'pct': int(round(used / window * 100)) if used is not None else None}


def engine_monitor(key, st, requests, queue):
    """The monitor payload of an engine with no monitor page of its own. Everything here is already measured by the
    normal polling (loaded model, live tok/s) or already recorded (requests, the lease queue); the panel asks the
    engine for nothing extra, so it cannot load a model, wake the PC or touch the GPU queue."""
    models = [m for m in (st.get('models') or []) if isinstance(m, dict)]
    loaded = next((m for m in models if m.get('state') == 'loaded'), None)
    loading = any(m.get('state') in ('loading', 'unloading') for m in models)
    active, recent = st.get('is_active') is True, st.get('is_recent') is True
    model = engine_model(st)
    if not st.get('online'):
        state, label = 'offline', 'Offline'
    elif loading:
        state, label = 'loading', 'Loading'
    elif active and not recent:
        state, label = 'generating', 'Generating'
    elif key in ('basalt', 'q4basalt', 'nemobasalt', 'glimmerexl3') and st.get('loaded') is not True and not models:
        state, label = 'unloaded', 'No model'
    else:
        state, label = 'idle', 'Idle'
    window = (loaded or {}).get('context_tokens') or monitor_num(st.get('context_tokens'))
    return {'engine': key, 'host': {'llama': '192.168.0.12:8080', 'kvllama': '192.168.0.12:8092',
                                    'q4basalt': '192.168.0.12:8095',
                                    'basalt': '192.168.0.12:8090',
                                    'nemobasalt': '192.168.0.12:8096',
                                    'glimmerexl3': '192.168.0.12:8098'}[key],
            'model': model, 'state': state, 'label': label, 'phase': None, 'load_percent': None, 'queued': 0,
            'gpu': {}, 'system': {}, 'experts': None,
            'speed': engine_speed(requests, st.get('active_speed'), state == 'generating'),
            'context': engine_context(requests, window),
            'totals': None, 'requests': requests,
            'queue': queue or {'count': 0, 'rows': [], 'note': 'GPU lease queue', 'holder': None}, 'logs': []}


def monitor_exporter(payload, sample, error, history):
    """The GPU and System cards read the PC's own exporter first: it also reports the fan, the clocks, the P-state
    and the throttle reasons no engine sends. A field the exporter did not send keeps the engine's own value, so a
    missing counter never blanks a card."""
    gpu, system = payload['gpu'], payload['system']
    for key in GPU_KEYS:
        if monitor_num((sample or {}).get(key)) is not None:
            gpu[key] = sample[key]
    for key in SYSTEM_KEYS:
        if monitor_num((sample or {}).get(key)) is not None:
            system[key] = sample[key]
    if sample and sample.get('name'):
        gpu['name'] = sample['name']
    kept = gpu.get('hist') or {}
    # Basalt's own one-second arrays first; the exporter's 2 s samples fill in when the engine reports none.
    if not any(monitor_num(v) is not None for v in kept.get('load', [])) and \
       not any(monitor_num(v) is not None for v in kept.get('power', [])):
        gpu['hist'] = history if any(monitor_num(v) is not None for v in history.get('load', [])) else kept
    gpu['error'] = error


def monitor_collect(now=None):
    """Build the Engine monitor payload: at most every MONITOR_INTERVAL, only while the Local AI page is open
    (request_live()), and only after an engine answered. An asleep PC is not probed and no request goes to a model
    endpoint or the broker's queue. GET /api/ai/monitor serves the payload cached here."""
    now = now or time.time()
    with _lock:
        if now >= _live_until or now - _monitor['at'] < MONITOR_INTERVAL:
            return
        prior = copy.deepcopy(_latest)
    reachable = any((prior.get(k) or {}).get('online') for k in ('desktop', 'kv', 'qwen4', 'flash', 'nemo', 'glimmer'))
    metrics, slots, base = None, [], BASALT_BASE
    if reachable:
        # /health first (cheap, and it does not count as model activity. Only when Basalt
        # answers and holds a model do we ask it for /metrics, /slots and the log window - no faster than its own
        # monitor page polls the same three.
        for port in BASALT_PORTS:
            try:
                if basalt(port).get('loaded'):
                    base = basalt_base(port)
                    got = fetch(base + '/metrics', timeout=MONITOR_TIMEOUT)
                    if isinstance(got, dict):
                        metrics = got
                        slots = fetch(base + '/slots', timeout=MONITOR_TIMEOUT)
                        if not isinstance(slots, list):
                            slots = []
                    break
            except Exception:
                metrics, slots = None, []
    pc_gpu_poll(now)
    with _lock:
        sample, error = copy.deepcopy(_pc_gpu['latest']), _pc_gpu['error']
    logs = monitor_logs(now, running=bool(metrics), base=base)
    if metrics:
        requests = basalt_requests(metrics)
        live = metrics.get('live') or {}
        payload = {'engine': 'basalt', 'host': base.split('//', 1)[1],
                   'model': (metrics.get('engine') or {}).get('model') or None,
                   'version': (metrics.get('engine') or {}).get('version') if isinstance((metrics.get('engine') or {}).get('version'), str) else None,
                   **basalt_state(metrics),
                   'gpu': basalt_gpu(metrics),
                   'system': basalt_system(metrics), 'experts': basalt_experts(metrics, requests),
                   'speed': basalt_speed(metrics, requests), 'context': basalt_context(metrics, slots),
                   'totals': basalt_totals(metrics), 'requests': requests,
                   'queue': {'count': monitor_num(live.get('queued')) or 0,
                             'rows': [{**{k: monitor_num(q.get(k)) for k in ('prompt_tokens', 'waited_s')},
                                       'api': q.get('api') if isinstance(q.get('api'), str) else None}
                                      for q in (live.get('queue') or []) if isinstance(q, dict)][:MONITOR_REQUESTS],
                             'note': None, 'holder': None},
                   'logs': logs, 'logs_reset': _monitor['logs_reset'], 'slots': slots}
    else:
        key, st = monitor_engine(prior)
        if not key:
            payload = {'engine': None, 'host': None, 'model': None, 'state': 'offline', 'label': 'No engine loaded',
                       'phase': None, 'load_percent': None, 'queued': 0,
                       'gpu': {}, 'system': {}, 'experts': None, 'speed': None, 'context': None, 'totals': None,
                       'requests': [], 'queue': None, 'logs': [], 'logs_reset': None, 'slots': []}
        else:
            payload = engine_monitor(key, st, engine_requests(engine_model(st)), broker_queue())
            payload.update(logs=[], logs_reset=None, slots=[])
    engine_metrics(payload)
    monitor_exporter(payload, sample, error, monitor_history(now))
    with _lock:
        _monitor.update(at=now, payload=payload)


def monitor_snapshot():
    """The cached Engine monitor payload for GET /api/ai/monitor. Nothing is fetched here: the collector loop builds
    it while the Local AI page is open, so the request path never touches the gaming PC."""
    with _lock:
        payload, at = copy.deepcopy(_monitor['payload']), _monitor['at']
    if not payload:
        return {'at': 0, 'error': 'Waiting for the first reading'}
    return dict(payload, at=int(at), error=None)
