"""GPU broker: one engine on the gaming PC's 16 GB card at a time, switched automatically.

Listens on :8080 (llama-server router) and :8092 (KV-streaming llama-server router) on this host and forwards to the
same ports on the PC. Before forwarding a generation request it makes sure the right engine holds the GPU: every
other engine is unloaded first (both llama-servers' models, the other Basalt server), then a Basalt server is
loaded if it isn't. Status reads (/models, /health, /slots, ...) pass straight through and never switch. Responses
stream (SSE) as they arrive. Clients keep their own auth headers.

:8000 is one URL for every model (http://192.168.0.2:8000/v1): GET /v1/models lists all engines' models and a
generation request goes to the engine its `model` names, with the same switching. The broker adds llama-server's token
there, so clients configure one connection with no key.
"""
import http.client
import hashlib
import http.server
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
import urllib.request
import uuid

import ai_history
import ai_monitor
import pc_net

PC = '192.168.0.12'
PORTS = {8080: 'llama', 8092: 'kvllama'}
# The Basalt servers (one model each, /health + /load + /unload; all start unloaded with --lazy). Only one is ever
# loaded. 'basalt' (20 Nov 2026, opt-in): Basalt 0.5.0 serving the Qwen3.8 Flash weights as model
# 'qwen3.8-flash-basalt' on :8090 (task Basalt-Flash on the PC). It has the Basalt control API, so it is driven the same way.
# 'inkbasalt' (25 Nov 2026, Ryan): Inkling 2 Mini on Basalt 0.5.7 (:8093, task Basalt-Inkling, 128k fp8 KV, lazy);
# replaced NInfer-all ('inkllama', llama.cpp-API router on the same port). /mnt/share/ai/basalt-inkling-20261125/.
# 'inkbasalt' (:8093, Inkling 2 Mini) retired 18 Dec 2026 (superseded by Qwen4).
# 'q4basalt' (5 Dec 2026, Ryan): Qwen4-35B-A3B on the 20261205 Basalt build (:8095, task Basalt-Qwen4, 262k fp16 KV,
# lazy); replaced the mainline llama.cpp b12977 router 'qwen4llama' (:8094, kept stopped for rollback).
# /mnt/share/ai/basalt-qwen4-20261205/.
# 'nemobasalt' (18 Dec 2026, Ryan): NemoChonk-Nano-95B-A7B MXFP4 on custom 3-tier NVMe/RAM2/VRAM Basalt build (:8096,
# task Basalt-NemoChonk, 256k fp8 KV, lazy). /mnt/share/ai/nemochonk-nano-20261218/.
# 'glimmerexl3' (19 Dec 2026, Ryan): Muse-Glimmer-1.5-30B EXL3 4.0bpw via tabbyAPI lazy wrapper (:8098,
# task EXL3-MuseGlimmer, 256k Q8 sysmem KV, c2048, ngram 8). /mnt/share/ai/muse-glimmer-1.5-20261219/.
BASALT = {'basalt': 8090, 'q4basalt': 8095, 'nemobasalt': 8096, 'glimmerexl3': 8098}
# :8090 serves Flash Smart (UD-IQ4_XS, Basalt 0.5.7) only, since Ryan retired IQ3 Flash on 30 Nov 2026. Basalt answers
# 404 to a name it does not serve, so every basalt-routed request is rewritten to this id (rewrite_flash_model) and it
# is the only name /v1/models lists for :8090. A cold start names it on /v1/load, because a bare /load takes the last
# model used. The retired id stays named here: old history rows carry it, and Claude removes it from the Basalt config.
FLASH_MODEL = 'qwen3.8-flash-smart-basalt'
FLASH_MODEL_RETIRED = 'qwen3.8-flash-basalt'   # IQ3 Flash, retired 30 Nov 2026: never served, never listed
# The llama.cpp-API routers (main :8080, KV-streaming :8092). Only one engine holds the GPU at a time. The mainline
# Qwen4 router (:8094, service llm-router-qwen4) is retired since 5 Dec 2026: Qwen4 now runs on Basalt ('q4basalt').
LLAMA = {'llama': 8080, 'kvllama': 8092}
# Models the KV-streaming router serves (18 Nov 2026: the stock 27B and Heretic at 262,144 context with MTP3). The old
# 'qwen3.8-27b-long' name is an alias of 'qwen3.8-27b' (rewrite_kv_model).
KV_MODELS = {'qwen3.8-27b', 'qwen3.8-27b-long', 'qwen3.8-27b-heretic'}  # Cold Fusion retired 18 Nov 2026 (file kept on H:)
# The Qwen4-35B-A3B id (5 Dec 2026: NVFP4 on Basalt at 262,144 context, fp16 KV; the mainline llama.cpp router
# :8094 is retired, kept stopped for rollback).
QWEN4_MODELS = {'qwen4-35b-a3b'}
# Inkling 2 Mini retired 18 Dec 2026.
INK_MODELS = set()
# NemoChonk-Nano-95B-A7B id (18 Dec 2026: custom 3-tier Basalt on :8096, 262,144 ctx, fp8 KV).
NEMO_MODELS = {'nemochonk-nano-95b', 'nemochonk-nano-95b-uncensored'}
# Muse-Glimmer-1.5-30B id (19 Dec 2026: EXL3 4.0bpw via tabbyAPI wrapper on :8098, 262,144 ctx, Q8 sysmem KV, ngram 8).
GLIMMER_MODELS = {'muse-glimmer-1.5-30b'}
# One URL for every local model (2 Nov 2026): http://192.168.0.2:8000/v1. The request's `model` picks the engine,
# GET /v1/models lists all of them, and the broker adds llama-server's token itself, so clients need no key.
UNIFIED_PORT = 8000
_names = {'at': 0.0, 'basalt': '', 'q4basalt': '', 'nemobasalt': '', 'glimmerexl3': ''}
_names_lock = threading.Lock()
_llama_ids = {'at': 0.0, 'ids': []}
# Generation requests still streaming, per engine. A request for another engine waits (up to DRAIN_TIMEOUT) for these to
# finish before its swap, so a swap never cuts a reply mid-stream (Sonnet audit, 2 Nov 2026: ping-pong between clients).
_inflight = {'llama': 0, 'kvllama': 0, 'q4basalt': 0, 'basalt': 0, 'nemobasalt': 0, 'glimmerexl3': 0}
_inflight_cv = threading.Condition()
DRAIN_TIMEOUT = 600
# Requests that generate (and so need their engine on the GPU). Anything else is forwarded as-is.
GENERATE = ('/v1/chat/completions', '/v1/completions', '/v1/messages', '/v1/embeddings', '/v1/responses',
            '/completion', '/completions', '/chat/completions', '/embedding', '/embeddings', '/infill')
HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailers', 'transfer-encoding',
       'upgrade', 'host', 'content-length'}
MAX_BODY = 64 * 1024 * 1024
_switch_lock = threading.Lock()
# Browsers attach Origin to cross-site requests; the broker's clients (Hermes, Open WebUI, the Qwen broker) are
# servers and send none. Host must name this machine, which stops DNS rebinding (a foreign name resolving here).
HOSTS = {'192.168.0.2', '127.0.0.1', 'localhost'}
# No browser chat page is served here; the Basalt servers are used from Open WebUI and the dashboard.
PAGES = set()
# Only these machines may use the broker (7 Nov 2026 audit: any phone/TV/IoT device on the main Wi-Fi could otherwise
# drive the GPU with a plain script, which sends no Origin). Dashboard itself, Proxmox (alerts, benchmarks), Unraid
# (Ask box / nightly), Open WebUI, Caddy, Hermes.
# 192.168.0.20 is the Caddy VIP (floats between LXC 115 and the Orange Pi); .29 is LXC 115's
# base IP since the 8 Dec 2026 Caddy HA move — keep both allowed.
CLIENTS = {'127.0.0.1', '192.168.0.2', '192.168.0.3', '192.168.0.4', '192.168.0.16', '192.168.0.20', '192.168.0.21', '192.168.0.29'}


def client_allowed(address):
    return (address or '').removeprefix('::ffff:') in CLIENTS


# ---- GPU session queue (SPEC-session-queue, 14 Nov 2026; Phase 1 report session-queue-phase1-20261114) ----
# One lease for the whole GPU: the holder session's requests (same session key) go straight through and keep
# their prompt cache; a request from another session waits its turn instead of swapping the engine away. Off
# until Ryan sets Environment=QUEUE_ENABLED=1 on homelab-gpu-broker.service (systemctl edit) and restarts it;
# with the flag off nothing below changes behaviour (the new history columns stay None).
QUEUE_ENABLED = os.environ.get('QUEUE_ENABLED', '0').strip().lower() in ('1', 'true', 'on', 'yes')
# 7 Dec 2026 (Ryan: "allow new sessions to just work"): a holder keeps the GPU only while it is using it. A waiting
# session gets the lease as soon as the holder's turn ends (no grace), when the holder has had no request in
# flight for LEASE_IDLE_S mid-turn (a long tool run), or after FAIR_HOLD_S of continuous holding. Losing the lease
# costs the old session one re-read of its history when it comes back (27B ~1,550 tok/s, Qwen4 ~7,900 tok/s).
# History: grace was 600 s (done) / 180 s (ask), idle 600 s from request start, fairness 15 min.
LEASE_IDLE_S = 60        # holder mid-turn with nothing in flight for this long while someone waits: lease passes
ASK_GRACE_S = 0          # after an ask card the lease passes at once if someone waits
DONE_GRACE_S = 0         # after a finished reply the lease passes at once if someone waits
FAIR_HOLD_S = 300        # >5 min held with someone waiting -> handover (the holder re-queues and pays one re-read)
LOAD_ATTEMPTS = 3        # a Basalt load cut off by a server restart (the PC's resume task) is asked again
LOAD_RESTART_WAIT_S = 90  # how long to wait for a restarting Basalt server to answer before the next attempt
LEASE_MAX_S = 4 * 3600   # a lease with no progress (session died mid-turn) is cut after 4 h, queue or not
QUEUE_HOLD_S = 120       # a non-streaming request waits at most this long, then 503 + Retry-After
QUEUE_KEEPALIVE_S = 15   # SSE comment every 15 s while queued: undici (pi family) kills a silent stream at 300 s
TOOL_HOLD_MAX_S = 1800   # holder's own tool call running (rh-queue POST /queue/tool): idle/fairness wait up to this per command
SESSION_KEY_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')  # pi-family session keys (uuid)
GRANTED_UNUSED_S = 30   # a lease granted to a queue head whose request never lands (dead client) is passed on
# GPU test jobs are different from chat sessions: they hold the lease without a request in flight. Their only
# automatic expiry is the hard backstop below; jobd releases them explicitly after cleanup.
JOB_BACKSTOP_S = 300
JOB_WAIT_S = 60
JOB_POLL_S = 1.0
JOB_PREPARING_STALE_S = 1200  # a grant whose unload has run this long without finishing is abandoned (generous: drain 600 s + unloads)
JOB_REFUSAL_TTL_S = 120       # a refused job id keeps answering "refused" for this long, so overlapping polls agree
JOB_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
# within this long: one ghost entry can block the live line at most this much.
# Pass-through clients (Ryan): never queue, never take or move the lease. They are served at once (evicting the
# holder's cache as today); the holder keeps its lease and its queue place. Decided per client in ONE constant.
PASS_THROUGH = {'192.168.0.16',   # Open WebUI: short interactive chats (a queued wait would die at its 600 s aiohttp
                '192.168.0.4',    #   total cap anyway; Ryan won't use it while things are queued)
                '192.168.0.3'}    #   Proxmox (homelab-why, alerts, benchmarks): same rule, nothing found against it
# Queued sessions wait FIFO by first request. Status reads, /queue/* and a Basalt server's /load never queue. No phone ping
# for long waits (Ryan).


def client_ip(address):
    return (address or '').removeprefix('::ffff:')


def is_pass_through(address):
    return client_ip(address) in PASS_THROUGH


def model_family(model):
    """Model id without the quant tag: the cache is per conversation, not per quant, and switching between two quants
    of the same model must not look like a new session ('qwen3.8-27b-iq2_xs' -> 'qwen3.8-27b')."""
    m = (model or '').strip().lower()
    return re.sub(r'-(i?[qa]\d+[a-z_]*|a\d+b)$', '', m) or m


def msg_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(p.get('text', '') for p in content if isinstance(p, dict) and p.get('type') == 'text')
    return ''


def session_key(headers, body, ip):
    """Stable id for the lease. First choice: the pi-family header x-session-affinity (Pi sends it once models.json
    sets compat.sendSessionAffinityHeaders; survives compaction). Fallback: hash of client IP + model family +
    system message + first user message. Phase 1 measured that fallback: stable across turns, NOT stable across
    compaction (the summary becomes the new first message, so the session re-queues - its cache is gone then
    anyway), and only the first user message separates two Pocket sessions - prefer the header whenever present."""
    aff = (headers.get('x-session-affinity') or '').strip()
    if aff and len(aff) <= 200:
        return aff
    try:
        data = json.loads(body) if body else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    system = first_user = ''
    msgs = data.get('messages')
    if isinstance(msgs, list):
        for m in msgs:
            if isinstance(m, dict) and m.get('role') == 'system' and not system:
                system = msg_text(m.get('content'))[:4000]
            elif isinstance(m, dict) and m.get('role') == 'user' and not first_user:
                first_user = msg_text(m.get('content'))[:4000]
    raw = '\x1f'.join((ip, model_family(data.get('model')), system, first_user))
    return 'fb:' + hashlib.sha256(raw.encode('utf-8', 'replace')).hexdigest()[:20]
# NOTE (spec gap, deliberate): the spec's same-IP side-request fallback - treat a bare request from the holder's
# IP while the holder is working as the holder's own side request - is NOT implemented. Every pi-family client
# (Pocket, terminal pi, Paseo) now sends x-session-affinity, so side requests already carry the holder's key;
# header-less callers (Open WebUI title/tag runs) are pass-through and never touch the lease anyway.


# Lease state: the holder session plus its queue of waiters, one lock for both. A holder's state is kept from what
# its last response was: working (tool calls came back = the turn continues), waiting (an ask card opened for
# a person), done (the reply ended with no tool calls). Pass-through requests never read or write this.
_lease = {'engine': None, 'key': None, 'client': None, 'since': 0.0, 'last_req': 0.0, 'release_at': float('inf'), 'state': None,
          'entered': False, 'busy': 0, 'job': None, 'tool_since': None}  # tool_since: the holder's own tool call started (rh-queue); busy: holder requests in flight; entered=True: lease was granted from the queue head; no request has landed for it yet
_queue = []  # FIFO sessions: [{'key': str, 'client': str, 'first': float, 'expire': float?}]
# 'expire' is set only by a non-streaming 503: the entry keeps its place only while that session could still
# return inside QUEUE_HOLD_S; past that it is a ghost and the next lease_update drops it. A waiter whose socket
# write fails (client hung up mid-park) removes its own entry the same tick; a lease granted to a dead head is
# passed on by the unused rule, so no ghost can block the live line for more than ~GRANTED_UNUSED_S.
_lease_cv = threading.Condition()
_job_refusals = {}  # job key -> (reason, expires_at); guarded by _lease_cv
_job_prepare_workers = {}  # job key -> launch token; one unload worker per job, guarded by _lease_cv


def is_job_key(key):
    """Job lease keys are reserved for the Proxmox-only /queue/job endpoints."""
    return isinstance(key, str) and key.startswith('job:') and len(key) > 4


def current_job():
    """The current job metadata; call with _lease_cv held. None for an ordinary session holder."""
    if not is_job_key(_lease.get('key')):
        return None
    job = _lease.get('job')
    return dict(job) if isinstance(job, dict) else None


def job_lease_active():
    with _lease_cv:
        return is_job_key(_lease.get('key'))


def job_remaining_s(job, now=None):
    now = time.time() if now is None else now
    try:
        return max(0.0, float(job.get('timeout_s', 1800)) - (now - float(job.get('since', now))))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def job_busy_message(fallback_id='unknown'):
    """'GPU busy' text from the LIVE job when there is one (its id and remaining time); the id remembered by a waiter
    is only a fallback. Call with _lease_cv held."""
    job = current_job()
    if job is not None:
        job_id, remaining = job.get('id', fallback_id), job_remaining_s(job)
    else:
        job_id, remaining = fallback_id, 0.0
    minutes = max(1, int(round(remaining / 60))) if remaining > 0 else 0
    return f'GPU busy: test job {job_id} running, ~{minutes} min left'


def remember_job_refusal(key, reason, now=None):
    """Keep a short record of a refused/abandoned job grant (call with _lease_cv held)."""
    now = time.time() if now is None else now
    for k in [k for k, (_, exp) in _job_refusals.items() if exp <= now]:
        del _job_refusals[k]
    _job_refusals[key] = (reason, now + JOB_REFUSAL_TTL_S)


def job_refusal_for(key, now=None):
    """The remembered refusal reason for this job key, or None (call with _lease_cv held)."""
    now = time.time() if now is None else now
    entry = _job_refusals.get(key)
    if entry is None:
        return None
    if entry[1] <= now:
        del _job_refusals[key]
        return None
    return entry[0]


def one_shot(key):
    """A request with no x-session-affinity header gets a hashed 'fb:' key. From the pi family those are Pocket's own
    side jobs (compaction, titles): one request each, and the session that asked is blocked until it is answered.
    15 Nov 2026 (Claude, Ryan approved): they wait at the front of the line, not the back (a compaction once waited
    ~18 min behind full 15-min turns), and hand the GPU on as soon as their reply ends."""
    return isinstance(key, str) and key.startswith('fb:')


RIDER_POLL_S = 0.5


def side_rider(key, client, engine):
    """True for a header-less one-shot (Pocket's compaction summary or title) from the holder's own machine that
    needs the engine the holder is already using. 5 Dec 2026 (Ryan, "Fix"): Pocket compacts in the background while
    the conversation keeps working and sends no x-session-affinity on that request, so as an ordinary one-shot it
    waited for its own conversation's lease to go idle (6-7 min on 5 Dec, then was discarded as stale). Such a
    request rides with the holder instead (see lease_wait). A different engine never rides: that would switch the
    GPU under the holder. Call under _lease_cv."""
    if is_job_key(_lease.get('key')):
        return False  # a pass-through request must never ride with a test job
    return (engine is not None and one_shot(key) and bool(_lease['key']) and not one_shot(_lease['key'])
            and _lease.get('client') == client and _lease.get('engine') == engine)


def queue_add(entry):
    """FIFO waiters, with two explicit priorities. Pass-through clients queued because of a job are served first
    after that job; one-shot side requests retain their existing priority among ordinary sessions."""
    if entry.get('pass_through'):
        i = 0
        while i < len(_queue) and _queue[i].get('pass_through'):
            i += 1
        _queue.insert(i, entry)
        return
    first_ordinary = 0
    while first_ordinary < len(_queue) and _queue[first_ordinary].get('pass_through'):
        first_ordinary += 1
    if one_shot(entry.get('key')):
        i = first_ordinary
        while i < len(_queue) and one_shot(_queue[i].get('key')) and not _queue[i].get('pass_through'):
            i += 1
        _queue.insert(i, entry)
    else:
        _queue.append(entry)


def tool_holds(now):
    """True while the holder's own tool call runs (the rh-queue drop-in reports it through POST /queue/tool) and the
    queue head is another pi-family session or a GPU job: then the idle and fairness rules wait, up to TOOL_HOLD_MAX_S
    per command (Ryan, 20 Dec 2026: a holder keeps the GPU while its own command runs). Any other waiter - a test
    script with its own key, an 'fb:' one-shot - still gets the GPU by the old rules, so a tool that tests a model
    through this broker never waits on its own session."""
    since = _lease.get('tool_since')
    if since is None or not _queue or now - since >= TOOL_HOLD_MAX_S:
        return False
    head = _queue[0].get('key') or ''
    return bool(SESSION_KEY_RE.match(head)) or is_job_key(head)


def stream_finished(tail):
    """Did a streamed reply end properly? OpenAI chat/completions: a non-null finish_reason; Anthropic messages:
    message_stop; Responses API: response.completed. A stream that just stops (engine crash, router reset) has none,
    and pi reports 'Stream ended without finish_reason' (20 Dec 2026: such a cut was recorded as ok)."""
    text = (tail or b'').decode('utf-8', 'replace')
    return bool(re.search(r'"finish_reason"\s*:\s*"[^"]+"', text) or re.search(r'"type"\s*:\s*"message_stop"', text)
                or 'response.completed' in text)


def lease_release(now):
    """Why the holder may lose the lease now, or None. idle: no request for LEASE_IDLE_S. grace: a done/ask
    signal older than DONE/ASK_GRACE_S (release_at). max: LEASE_MAX_S of continuous holding. fairness: Ryan's
    hand-over - held past FAIR_HOLD_S while someone waits. idle/grace only matter with a waiting queue: with no
    waiters the lease simply stays and costs nothing (the next request takes it either way)."""
    if not _lease['key']:
        return None
    if is_job_key(_lease['key']):
        job = _lease.get('job') or {}
        try:
            since = float(job.get('since', _lease['since']))
            timeout_s = float(job.get('timeout_s', 1800))
        except (TypeError, ValueError):
            since, timeout_s = _lease['since'], 1800
        if now - since >= timeout_s + JOB_BACKSTOP_S:
            return 'job-backstop'
        if not job.get('ready'):
            if job.get('preparing'):
                if now - float(job.get('preparing_at', since)) >= JOB_PREPARING_STALE_S:
                    return 'job-prepare-stale'
            elif now - since >= GRANTED_UNUSED_S:
                return 'job-unclaimed'  # granted from the queue head but its poller never came to claim it
        return None  # no idle, grace, fairness, unused, or LEASE_MAX_S expiry for a job
    if now - _lease['since'] >= LEASE_MAX_S:
        return 'max'
    if _lease['entered'] and now - _lease['since'] >= GRANTED_UNUSED_S and _queue:
        return 'unused'  # granted head never sent a request: dead lease, pass it to the live line
    if now >= _lease['release_at'] and _queue:
        return 'grace'
    if not _lease.get('busy') and now - _lease['last_req'] >= LEASE_IDLE_S and _queue and not tool_holds(now):
        return 'idle'
    if not _lease.get('busy') and now - _lease['since'] >= FAIR_HOLD_S and _queue and not tool_holds(now):
        return 'fairness'
    return None


def lease_update(now, locked=False):
    """Under the lock: recheck the lease and hand it to the queue head when it expired; a fairness hand-over also
    puts the demoted holder at the back of the queue (it pays one re-read later). Wakes every parked waiter.
    locked=True: the caller already holds _lease_cv (lease_wait, queue_release); bare callers (replay, tests) take
    the lock themselves. No private Condition API: the caller states its ownership instead."""
    if locked:
        return _lease_update(now)
    with _lease_cv:
        return _lease_update(now)


def _lease_update(now):
    gone = [q for q in _queue if q.get('expire') is not None and now >= q['expire']]
    for q in gone:  # identity check: two ghost entries could carry equal fields
        _queue.remove(q)
        log(f"queue: ghost entry {q['key'][:24]} ({q['client']}) expired: no retry inside QUEUE_HOLD_S")
    reason = lease_release(now)
    if reason is None:
        if not _lease['key'] and _queue:  # free lease + waiters (release endpoint, or released earlier): hand over
            reason = 'free'
        else:
            return
    old, old_client = _lease['key'], _lease['client']
    old_job = current_job() if is_job_key(old) else None
    if is_job_key(old) and reason in ('job-backstop', 'job-unclaimed', 'job-prepare-stale'):
        _queue[:] = [q for q in _queue if q.get('key') != old]
        if reason == 'job-backstop':
            remember_job_refusal(old, 'GPU job backstop expired', now)
    if reason == 'job-backstop':
        log(f"queue: GPU JOB BACKSTOP after {(old_job or {}).get('timeout_s', '?')} s timeout + {JOB_BACKSTOP_S} s; "
            f"releasing {old} loudly")
    elif reason in ('job-unclaimed', 'job-prepare-stale'):
        text = ('job grant was never claimed' if reason == 'job-unclaimed' else 'job grant preparation went stale')
        remember_job_refusal(old, text, now)
        log(f'queue: {old}: {text}; dropping it (not requeued)')
    if reason == 'fairness':
        _queue.append({'key': old, 'client': old_client, 'first': now})
    _lease.update(engine=None, key=None, client=None, since=0.0, last_req=0.0, release_at=float('inf'), state=None, entered=False,
                  busy=0, tool_since=None, job=None)
    if _queue:
        head = _queue.pop(0)
        job = dict(head['job']) if isinstance(head.get('job'), dict) else None
        if job is not None:
            job['since'] = now  # the job timeout/backstop starts when the GPU lease is granted
            job['ready'] = False
            job.pop('preparing', None)
            job.pop('preparing_at', None)
            job.pop('prepare_token', None)
        _lease.update(engine=None, key=head['key'], client=head['client'], since=now, last_req=now, release_at=float('inf'),
                      state='job' if job else 'working', entered=True, busy=0, tool_since=None, job=job)
    log(f"queue: lease {(old or 'none')[:24]} ({old_client}) -> {_lease['key'][:24] if _lease['key'] else 'free'} "
        f"({reason})")
    _lease_cv.notify_all()


def lease_grant(key, client, now):
    """A session with no holder running takes the lease and goes straight through. Lock-safe from anywhere."""
    with _lease_cv:
        if _lease['key']:  # raced: someone else took it a moment earlier
            return
        _lease.update(engine=None, key=key, client=client, since=now, last_req=now, release_at=float('inf'), state='working',
                      entered=False, busy=0, tool_since=None, job=None)  # a live request took the lease itself
        log(f'queue: lease to {client} ({key[:24]})')
        _lease_cv.notify_all()


def lease_end(now, state, key):
    """What a holder's finished response was: update release_at for done/ask (only while someone waits), else keep
    working. key must still be the holder - a pass-through or a hand-over may have changed that during the stream."""
    with _lease_cv:
        if _lease['key'] != key or is_job_key(key):
            return  # no longer the holder, or a job lease (jobd releases it explicitly)
        if one_shot(key):
            # one request, one reply: no grace. With a waiter the lease moves on now; alone it simply stays.
            _lease['state'] = 'done'
            _lease['release_at'] = now
            _lease_update(now)
            _lease_cv.notify_all()
            return
        if state == 'waiting':
            _lease['state'] = 'waiting'
            _lease['release_at'] = now + ASK_GRACE_S
        elif state == 'done':
            _lease['state'] = 'done'
            _lease['release_at'] = now + DONE_GRACE_S
        else:
            _lease['state'] = 'working'
            _lease['release_at'] = float('inf')
        _lease_update(now)  # grace 0: a waiting session gets the GPU now, not at the next waiter tick
        _lease_cv.notify_all()


def lease_finish(now, key, counted, ok, tail):
    """A request that ran under the lease ended (any way: reply, error, refusal, hang-up). counted: it was one of the
    holder's in-flight requests (lease_wait counted it). A failed request ends its session's hold at once, like a
    finished turn: 7 Dec 2026 a Qwen4 load cut off by the PC's resume restart left its lease 'working' for 10 min while
    Ryan's next session waited. The session's retry simply takes the lease again or queues."""
    with _lease_cv:
        if _lease['key'] != key or is_job_key(key):
            return  # hand-over, pass-through, release, or a job lease moved the lease meanwhile
        if counted:
            _lease['busy'] = max(0, _lease.get('busy', 0) - 1)
            _lease['last_req'] = now  # idle is measured from the end of the last request
    if ok:
        lease_end(now, finish_state(tail), key)
    else:
        lease_end(now, 'done', key)


def lease_snapshot():
    """GET /queue/status (never queued): who holds the GPU, who waits. Same small JSON the dashboard row shows.
    manual_paused / manual_pause_since come from the shared pause file (read per call, so a dashboard toggle
    is visible here without a restart); game_paused from the cached game-watch probe. Read before taking the
    lease lock: the game probe is a TCP connect (up to 3 s against an asleep PC) and must never hold up the queue."""
    paused = ai_monitor.pause_snapshot()
    with _lease_cv:
        now = time.time()
        lease_update(now, locked=True)  # status also enforces the job hard backstop
        holder = None
        if _lease['key']:
            holder = dict(session=_lease['key'], client=_lease['client'], state=_lease['state'],
                          hold_s=round(now - _lease['since'], 1), idle_s=round(now - _lease['last_req'], 1),
                          tool_s=round(now - _lease['tool_since'], 1) if _lease.get('tool_since') is not None else None)
        job = current_job()
        if job is not None:
            for internal in ('ready', 'preparing', 'preparing_at', 'prepare_token'):
                job.pop(internal, None)  # internal grant state is not part of the public status
        return dict(enabled=bool(QUEUE_ENABLED), holder=holder, job=job,
                    queue=[dict(position=n + 1, session=q['key'], client=q['client'], age_s=round(now - q['first'], 1))
                           for n, q in enumerate(_queue)],
                    **paused)


def finish_state(tail):
    """From the last 256 KB of a streamed reply: 'waiting' if an ask tool call is visible, 'done' if it ended with
    no tool calls (finish_reason stop/length), else working. A heuristic by design: the broker cannot see the client
    side (approval cards, ask answers), those show up later as idle or the ask-card release endpoint."""
    text = (tail or b'').decode('utf-8', 'replace')
    tool = '"tool_calls"' in text
    if tool and re.search(r'"(?:name|function)"\s*:\s*"(?:streamable-http__)?ask"', text):
        return 'waiting'
    if not tool and re.search(r'"finish_reason"\s*:\s*"(?:stop|length)"', text):
        return 'done'
    return 'working'


class GamePaused(RuntimeError):
    pass


class ManualPaused(RuntimeError):
    pass
_log_lock = threading.Lock()


def log(message):
    with _log_lock:
        print(time.strftime('%Y-%m-%d %H:%M:%S'), message, flush=True)


def needs_gpu(method, path):
    return method == 'POST' and path.split('?', 1)[0].rstrip('/') in GENERATE


def basalt_loaded(engine):
    try:
        return ai_monitor.basalt(BASALT[engine]).get('loaded') is True
    except Exception:
        return False  # a Basalt server that isn't running holds no GPU


def game_running():
    return ai_monitor.game_running()


def _llama_busy(url, token):
    return any(m['state'] in ('loaded', 'loading')
               for m in ai_monitor.models(ai_monitor.fetch(url, token)))


def llama_busy():
    try:
        config = json.loads(ai_monitor.CONFIG.read_text())
        return _llama_busy(config['url'] + '/models', config['token'])
    except Exception:
        return False


def kvllama_busy():
    try:
        return _llama_busy(f'http://{PC}:{LLAMA["kvllama"]}/v1/models', llama_token())
    except Exception:
        return False


# Broker wake-on-request (12 Nov 2026): a sleeping gaming PC is woken by the first generation request itself, so
# Ryan can leave it asleep overnight and still ask a model. Only generate/load requests wake; status reads never do.
WAKE_TIMEOUT = 90  # the whole budget: PC coming up plus the requested engine answering its health URL
WAKE_RESEND = 15   # re-send the magic packet at most this often while waiting (the NIC can miss one packet)
_wake_lock = threading.Lock()          # one wake sequence at a time; concurrent requests share it
_cancel = {'at': 0.0}                 # last sleep-countdown cancel (Part A rule: at most once per 60 s)
_sleep_requested_at = 0.0             # Part B hook: set when the broker itself asks the PC to sleep
# 'PC confirmed awake' cache: a generation request otherwise opens a fresh port-22 TCP probe per request, which shows
# up in the PC's OpenSSH log as one 'Connection closed by 192.168.0.3' per model call. A confirmed stamp is trusted for
# this long; a successful pc_awake() probe sets it, so does any upstream engine reply (a model answered -> the PC is up,
# no probe needed). A failed upstream connection clears it: that is the only cheap sign the PC may have slept since.
# The probe stays on port 22 only; the engine ports (8080/8092) close while a game runs, so they cannot tell awake
# from asleep and must not become the cache's proof.
AWAKE_CACHE = 15.0
_awake = {'at': 0.0}


def confirm_awake():
    _awake['at'] = time.time()


def awake_cached():
    return time.time() - _awake['at'] < AWAKE_CACHE


def forget_awake():
    _awake['at'] = 0.0


class WakeTimeout(RuntimeError):
    pass


def engine_ready(engine):
    """True when the requested engine answers its cheap status URL (:8080/:8092 /health, or the Basalt servers
    /health, the ones ai_monitor already uses; they do not count as model activity)."""
    try:
        if engine in LLAMA:
            req = urllib.request.Request(f'http://{PC}:{LLAMA[engine]}/health',
                                         headers={'Authorization': 'Bearer ' + llama_token()})
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status == 200
        return isinstance(ai_monitor.basalt(BASALT[engine]), dict)
    except Exception:
        return False


def ensure_awake(engine, timeout=WAKE_TIMEOUT, sleep=time.sleep):
    """Wake the gaming PC when a generation request finds it asleep. Fast path: awake -> None (~1 ms LAN TCP).
    Otherwise one wake sequence at a time under _wake_lock: magic packet, then poll pc_awake every 1 s (re-sending
    the packet every WAKE_RESEND s) until the PC answers, then wait within the same deadline for engine_ready.
    Returns the seconds spent waking; raises WakeTimeout on the deadline. A stamp set within AWAKE_CACHE s skips the
    probe entirely (returns None like an awake PC would); it is never trusted past that, so a PC that slept between
    requests is still woken on the next one."""
    if awake_cached():
        return None
    if pc_net.pc_awake(timeout=1):
        confirm_awake()
        return None
    deadline = time.time() + timeout
    with _wake_lock:
        if awake_cached() or pc_net.pc_awake(timeout=1):  # woken by a concurrent request while this one waited on the lock
            confirm_awake()
            return None
        t0 = time.time()
        pc_net.wake_pc()
        log('wake: sent')
        sent_at = t0
        while not pc_net.pc_awake(timeout=1):
            if time.time() >= deadline:
                raise WakeTimeout('the gaming PC did not come up')
            if time.time() - sent_at >= WAKE_RESEND:
                pc_net.wake_pc()
                log('wake: sent')
                sent_at = time.time()
            sleep(1)
        confirm_awake()  # the poll that ended the loop was a successful probe
        log(f'wake: PC up after {time.time() - t0:.0f} s')
        while not engine_ready(engine):
            if time.time() >= deadline:
                raise WakeTimeout('the engine did not answer its health URL')
            sleep(1)
        log(f'wake: engine ready after {time.time() - t0:.0f} s')
        return time.time() - t0


# RAM settle for Basalt (27 Nov 2026, Ryan: "you must fix the out of ram issue"): right after the PC resumes from sleep,
# Windows' available RAM sits at ~1-2 GiB for a while (Basalt: "other programs took ~11 GiB since the engine was
# ready") and climbs back to ~11 GiB afterwards. A resident Basalt engine that gets a request in that window crosses
# its 1 GiB hard floor and stops the request (01:58, 02:12 and 08:52 on 27 Nov, each right after a wake).
# Before a Basalt generation the broker reads the PC exporter's RAM (:9835, Available MBytes) and waits until at least
# RAM_SETTLE_MIB are free, at most RAM_SETTLE_MAX_S, then sends the request anyway. A good reading is trusted for
# RAM_OK_CACHE_S; an unreachable exporter never blocks (fail open). Normal free RAM with Inkling at 256k is ~11 GiB, so
# this only waits in the post-resume dip.
RAM_SETTLE_ENGINES = ('basalt', 'q4basalt', 'nemobasalt')
RAM_SETTLE_MIB = 3072      # 1 GiB above Basalt's 2 GiB guard
RAM_SETTLE_MAX_S = 90
RAM_OK_CACHE_S = 60
RAM_LOW_BYPASS_S = 600
_ram_ok = {'at': 0.0}


def pc_ram_free_mib():
    """Free RAM on the gaming PC in MiB from the GPU exporter (total - used, i.e. Available MBytes); None if unknown."""
    try:
        with urllib.request.urlopen(f'http://{PC}:9835/gpu', timeout=1.5) as resp:
            d = json.loads(resp.read())
        used, total = d.get('ram_used_mib'), d.get('ram_total_mib')
        if isinstance(used, (int, float)) and isinstance(total, (int, float)) and total > 0:
            return total - used
    except Exception:
        pass
    return None


def ram_settle(engine, woke=None, sleep=time.sleep, read=None):
    """Wait (bounded) for the PC's free RAM before a Basalt request; returns seconds waited, or None when no wait.
    Flash ('basalt') and Qwen4 ('q4basalt') hold their resident expert copy in RAM on purpose (free RAM sits well under
    the threshold in normal use), so they are only checked right after the broker woke the PC (`woke` not None);
    Inkling ('inkbasalt') keeps ~11 GiB free and is checked always (27 Nov 2026: a normal Basalt Flash request waited
    the full 90 s)."""
    if engine in ('basalt', 'q4basalt', 'nemobasalt') and woke is None:
        return None
    if engine not in RAM_SETTLE_ENGINES or time.time() - _ram_ok['at'] < RAM_OK_CACHE_S:
        return None
    read = read or pc_ram_free_mib
    t0 = time.time()
    free = read()
    if free is None or free >= RAM_SETTLE_MIB:
        _ram_ok['at'] = time.time()
        return None
    log(f'ram settle: {free:.0f} MiB free on the PC, waiting for {RAM_SETTLE_MIB} before {engine}')
    while time.time() - t0 < RAM_SETTLE_MAX_S:
        sleep(2)
        free = read()
        if free is None or free >= RAM_SETTLE_MIB:
            break
    waited = time.time() - t0
    log(f'ram settle: {"exporter unreachable" if free is None else f"{free:.0f} MiB free"}, sending after {waited:.0f} s')
    # Still low after the full wait = not a resume dip (e.g. a big app open): don't make every request wait 90 s;
    # skip the check for RAM_LOW_BYPASS_S and let Basalt's own guard handle it.
    _ram_ok['at'] = time.time() + (0 if free is None or free >= RAM_SETTLE_MIB else RAM_LOW_BYPASS_S - RAM_OK_CACHE_S)
    return waited


def maybe_cancel_sleep():
    """A generation request cancels a sleep countdown it is about to run into (Part B's, or the dashboard's Sleep).
    At most once per 60 s, never delaying the request: the cancel forced-command SSH runs in a thread. Cheap when no
    countdown is running. (Part B will only call this path when _sleep_requested_at is recent; for dashboard-initiated
    sleeps, cancelling once a minute while requests arrive is the accepted simplification.)"""
    if time.time() - _cancel['at'] < 60:
        return
    _cancel['at'] = time.time()
    threading.Thread(target=lambda: pc_net.sleep_pc(command='cancel'), daemon=True).start()


def drain(engine, timeout=DRAIN_TIMEOUT):
    """Wait until no other engine has a reply streaming; True when drained, False when the timeout passed first."""
    deadline = time.time() + timeout
    with _inflight_cv:
        while any(n for e, n in _inflight.items() if e != engine):
            left = deadline - time.time()
            if left <= 0:
                return False
            _inflight_cv.wait(min(left, 1.0))
    return True


def release(engine):
    with _inflight_cv:
        _inflight[engine] = max(0, _inflight[engine] - 1)
        _inflight_cv.notify_all()


class JobActive(RuntimeError):
    """A GPU test job holds the lease: nothing may load an engine now. Carries the live job's id and time left."""
    def __init__(self, job_id='unknown', remaining_s=0.0):
        self.job_id, self.remaining_s = job_id, remaining_s
        minutes = max(1, int(round(remaining_s / 60))) if remaining_s > 0 else 0
        self.message = f'GPU busy: test job {job_id} running, ~{minutes} min left'
        super().__init__(self.message)


def _raise_if_job_active():
    """Call with _switch_lock held. A job lease may have been granted after this request's own gate was passed."""
    with _lease_cv:
        key = _lease.get('key')
        if is_job_key(key):
            job = current_job()
            raise JobActive((job or {}).get('id', key[4:]), job_remaining_s(job) if job else 0.0)


def ensure(engine, hold=False, model=None):
    """Give the GPU to `engine` ('llama', 'kvllama', 'basalt' or 'inkbasalt'); serialised so concurrent requests cannot
    interleave a switch. Waits for other engines' streaming replies to finish, unloads every other engine, then loads a
    Basalt server if needed. With hold=True the caller is counted as streaming on `engine` (call release() when done),
    counted under the switch lock so no other swap can slip in between. Returns what it did, '+'-joined, or None."""
    did = []
    with _switch_lock:
        _raise_if_job_active()  # re-checked under the switch lock: a job grant may have landed since the gate
        if not drain(engine):
            log(f'{engine} request: other engine still streaming after {DRAIN_TIMEOUT} s, switching anyway')
        with ai_monitor.gpu_switch():
            did = _switch(engine, model)
        if hold:
            with _inflight_cv:
                _inflight[engine] += 1
    return '+'.join(did) or None


def _switch(engine, model=None):
    """Unload every other engine, then load a Basalt server if needed (callers hold the switch locks). `model` picks
    which of the :8090 models a cold start loads."""
    did = []
    for other, port in BASALT.items():
        if other != engine and basalt_loaded(other):
            log(f'{engine} request: unloading {other}')
            did.append('unload-' + other)
            ai_monitor.basalt_post('/unload', port=port)
            if not ai_monitor.wait_basalt(False, timeout=120, port=port):
                raise RuntimeError(f'{other} did not unload')
    for other, busy_fn, unload_fn in (
        ('llama', lambda: llama_busy(), lambda: ai_monitor.unload_llama()),
        ('kvllama', lambda: kvllama_busy(), lambda: ai_monitor.unload_kvllama()),
    ):
        if other != engine and busy_fn():
            log(f'{engine} request: unloading {other}-server models')
            did.append('unload-' + other)
            unload_fn()
    if engine in BASALT and not basalt_loaded(engine):
        # The forward() gate already refuses paused requests before the queue; this is the same rule at the
        # switch itself, so no paused request can swap the GPU even if a pause lands while it is in flight.
        if (ai_monitor.pause_state() or {}).get('paused') is True:
            raise ManualPaused()
        if game_running():
            raise GamePaused()
        log(f'{engine} request: loading it')
        did.append('load-' + engine)
        load_basalt(engine, model)
    return did


class JobRefused(RuntimeError):
    pass


def job_refusal():
    """Why a job may not take the GPU now, or None. Checked while the switch lock is held."""
    if (ai_monitor.pause_state() or {}).get('paused') is True:
        return 'Local AI is paused from the dashboard (gaming mode)'
    if game_running():
        return 'A game is running on the gaming PC'
    return None


def unload_all(check=job_refusal):
    """Unload every Basalt and llama engine, then confirm each one is unloaded. Under _switch_lock no new reply can
    start; every in-flight reply is drained first, and the optional check runs before AND after that wait (it can
    take minutes), so Pause AI or a game cannot slip in between the refusal check and the unload."""
    with _switch_lock:
        if check is not None:
            reason = check()
            if reason:
                raise JobRefused(reason)
        if not drain(None):
            raise RuntimeError(f'replies are still streaming after {DRAIN_TIMEOUT} s; not unloading under them')
        if check is not None:
            reason = check()
            if reason:
                raise JobRefused(reason)
        with ai_monitor.gpu_switch():
            did = _switch(None)
        for engine in BASALT:
            if basalt_loaded(engine):
                raise RuntimeError(f'{engine} still reports loaded')
        for name, busy_fn in (('llama', llama_busy), ('kvllama', kvllama_busy)):
            deadline = time.time() + 120
            while busy_fn():
                if time.time() >= deadline:
                    raise RuntimeError(f'{name} still reports a loaded model')
                time.sleep(0.5)
        return did


def refuse_job_grant(key, reason, token=None):
    """Drop a refused job and every waiter entry; never requeue it. A token prevents an old worker from dropping
    a newer lease that happens to reuse the same job id."""
    with _lease_cv:
        if token is not None:
            job = current_job() if _lease.get('key') == key else None
            if job is None or job.get('prepare_token') != token:
                return
        now = time.time()
        _queue[:] = [q for q in _queue if q.get('key') != key]
        remember_job_refusal(key, reason, now)
        if _lease.get('key') == key:
            _lease.update(engine=None, key=None, client=None, since=0.0, last_req=0.0, release_at=float('inf'),
                          state=None, entered=False, busy=0, tool_since=None, job=None)
        lease_update(now, locked=True)  # hand over to the other waiters
        _lease_cv.notify_all()
    log(f'queue: job grant refused for {key}: {reason}')


def _prepare_job_worker(key, token):
    """Run the blocking unload outside the long-poll HTTP request."""
    try:
        with _lease_cv:
            if _job_prepare_workers.get(key) != token:
                return
        prepare_job(key, token=token)
    except Exception as exc:
        with _lease_cv:
            if _job_prepare_workers.get(key) != token:
                return
        refuse_job_grant(key, f'preparation worker failed: {exc}', token=token)
    finally:
        with _lease_cv:
            if _job_prepare_workers.get(key) == token:
                del _job_prepare_workers[key]
            _lease_cv.notify_all()


def prepare_job(key, wait_s=None, token=None):
    """Unload and verify every engine, then publish readiness. Single-flight and token-scoped: overlapping polls
    wait for one grant; an old worker cannot complete a newer lease with the same job id."""
    deadline = time.time() + (JOB_WAIT_S if wait_s is None else wait_s)
    claimed_token = token
    with _lease_cv:
        while True:
            now = time.time()
            lease_update(now, locked=True)  # also expires an unclaimed or stale grant
            reason = job_refusal_for(key, now)
            if reason is not None:
                return {'state': 'refused', 'reason': reason}
            job = current_job() if _lease.get('key') == key else None
            if job is None:
                entry = next((q for q in _queue if q.get('key') == key), None)
                return {'state': 'queued', 'position': 1 + _queue.index(entry) if entry is not None else 1}
            if job.get('ready'):
                if token is not None and job.get('prepare_token') != token:
                    return {'state': 'queued', 'position': 0}
                return {'state': 'granted', 'position': 0}
            if not job.get('preparing'):
                if token is not None and job.get('prepare_token') not in (None, token):
                    return {'state': 'queued', 'position': 0}
                claimed_token = token or job.get('prepare_token') or uuid.uuid4().hex
                _lease['job']['prepare_token'] = claimed_token
                _lease['job']['preparing'] = True
                _lease['job']['preparing_at'] = now
                break
            claimed_token = job.get('prepare_token')
            if claimed_token is None:
                claimed_token = uuid.uuid4().hex
                _lease['job']['prepare_token'] = claimed_token
            if token is not None and claimed_token != token:
                return {'state': 'queued', 'position': 0}
            if now >= deadline:
                return {'state': 'queued', 'position': 0}
            _lease_cv.wait(min(JOB_POLL_S, max(0.001, deadline - now)))

    def still_ours():
        # Lock order is switch -> lease, the same as ensure().
        with _lease_cv:
            job = current_job() if _lease.get('key') == key else None
            if job is None:
                return 'the job lease is no longer held'
            if claimed_token is not None and job.get('prepare_token') != claimed_token:
                return 'the job grant changed while its engines were unloading'
            return None

    try:
        unload_all(check=lambda: job_refusal() or still_ours())
    except JobRefused as exc:
        reason = str(exc)
    except Exception as exc:
        reason = f'could not unload every engine: {exc}'
    else:
        with _lease_cv:
            job = current_job() if _lease.get('key') == key else None
            if job is not None and (claimed_token is None or job.get('prepare_token') == claimed_token):
                ready_at = time.time()
                _lease['since'] = ready_at
                _lease['last_req'] = ready_at
                _lease['job']['since'] = ready_at  # the job timeout starts when it can actually run
                _lease['job']['preparing'] = False
                _lease['job'].pop('preparing_at', None)
                if not _lease['job'].get('ready'):
                    _lease['job']['ready'] = True
                    _lease_cv.notify_all()
                    log(f'queue: GPU job {key} granted; every engine unloaded')
                return {'state': 'granted', 'position': 0}
            reason = 'the job lease was released or changed while its engines were unloading'
    refuse_job_grant(key, reason, token=claimed_token)
    return {'state': 'refused', 'reason': reason}


def load_basalt(engine, model, sleep=time.sleep):
    """Load a Basalt server; a load cut off by the server restarting (7 Dec 2026: the PC's resume task restarts Qwen4
    right after a wake, 9 s into the broker's load: connection reset, 'switch failed') waits for the new server to
    answer and asks again, up to LOAD_ATTEMPTS times. The load call itself blocks until the model is in."""
    port = BASALT[engine]
    for attempt in range(1, LOAD_ATTEMPTS + 1):
        try:
            if (engine == 'basalt' and model == FLASH_MODEL) or (engine == 'q4basalt' and model in QWEN4_MODELS) or (engine == 'nemobasalt' and model in NEMO_MODELS):
                # Cold start: name the model, because a bare /load takes the last one this server used.
                ai_monitor.basalt_post('/v1/load', port=port, body={'model': model})
            else:
                ai_monitor.basalt_post('/load', port=port)
            if ai_monitor.wait_basalt(True, port=port):
                return
            raise RuntimeError(f'{engine} did not load')
        except Exception as exc:
            if attempt == LOAD_ATTEMPTS:
                raise
            log(f'{engine} load attempt {attempt} failed ({exc.__class__.__name__}: {exc}); waiting for the server, '
                'then asking again')
            until = time.time() + LOAD_RESTART_WAIT_S
            sleep(2)  # let a dying server go before the first probe
            while time.time() < until:
                try:
                    ai_monitor.basalt(port)
                    break
                except Exception:
                    sleep(1)


def basalt_names(max_age=60.0):
    """{'basalt': model id, 'inkbasalt': model id, 'q4basalt': model id} as each Basalt server reports it
    ('' when it isn't running)."""
    with _names_lock:
        if time.time() - _names['at'] > max_age:
            for engine, port in BASALT.items():
                try:
                    _names[engine] = ai_monitor.basalt(port).get('model') or ''
                except Exception:
                    pass  # keep the last known name: a restarting server is still the same model
            _names['at'] = time.time()
        return {e: _names[e] for e in BASALT}


def route(model, names=None):
    """The engine for a request's `model` on the unified port: a Basalt server's own model id, else any Flash-Next
    name, else kvllama for KV_MODELS (the 27B family), else llama-server, whose router knows its own
    models and answers unknown ones itself."""
    m = (model or '').strip().lower()
    names = basalt_names() if names is None else names
    for engine in ('basalt', 'q4basalt', 'nemobasalt', 'glimmerexl3'):
        if names.get(engine) and m == names[engine].lower():
            return engine
    if 'basalt' in m:  # the opt-in Basalt Flash (any Flash-Next name routes to it too)
        return 'basalt'
    if 'flash-next' in m:
        return 'basalt'
    if m in KV_MODELS:
        return 'kvllama'
    if m in QWEN4_MODELS:
        return 'q4basalt'
    if m in NEMO_MODELS:
        return 'nemobasalt'
    if m in GLIMMER_MODELS:
        return 'glimmerexl3'
    return 'llama'


LLAMA_EFFORT = {'off': 'none', 'none': 'none', 'minimal': 'low', 'low': 'low',
                'medium': 'medium', 'high': 'xhigh', 'xhigh': 'xhigh', 'max': 'xhigh'}


# Ryan, 11 Nov 2026: the Qwen 27B models (27B, 27B Long, Cold Fusion, Cold Fusion Fast) never run without reasoning.
# Without it they repeated one tool call 80-96 times in a row; every turn with thinking on was fine. So a request that
# asks for no thinking (reasoning_effort none/off, or enable_thinking false) gets medium instead. Gemma is not touched:
# its template has no levels and it is used for chat.
ALWAYS_THINK_PREFIX = 'qwen3.8-27b'


def llama_body(body):
    """Map reasoning_effort to the levels the 27B / Cold Fusion templates accept (low, medium, xhigh, or none)
    and mirror it into chat_template_kwargs so Cold Fusion never 500s on 'high'/'minimal'/'max'/'off'.
    For the Qwen 27B family, 'no thinking' in any form becomes medium (ALWAYS_THINK_PREFIX)."""
    if not body:
        return body
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if not isinstance(data, dict):
        return body
    always = str(data.get('model') or '').strip().lower().startswith(ALWAYS_THINK_PREFIX)
    kwargs = data.get('chat_template_kwargs')
    kwargs = dict(kwargs) if isinstance(kwargs, dict) else {}
    raw = data.get('reasoning_effort')
    effort = LLAMA_EFFORT.get(raw.strip().lower()) if isinstance(raw, str) else None
    if always:
        if effort == 'none' or kwargs.get('enable_thinking') is False or kwargs.get('reasoning_effort') in ('none', 'off'):
            effort = 'medium'
            kwargs.pop('enable_thinking', None)
            kwargs['reasoning_effort'] = 'medium'
        if effort is None:
            if 'chat_template_kwargs' in data and kwargs != data.get('chat_template_kwargs'):
                data['chat_template_kwargs'] = kwargs
                return json.dumps(data).encode()
            return body
    elif not effort:
        return body
    data['reasoning_effort'] = effort
    if effort == 'none':
        kwargs.setdefault('enable_thinking', False)
    else:
        kwargs.setdefault('reasoning_effort', effort)
    data['chat_template_kwargs'] = kwargs
    return json.dumps(data).encode()


# Basalt never runs without reasoning either. Every 'no thinking' field is
# removed (not rewritten), so Basalt uses its own launch config: thinking on, budget 8192. Other engines are untouched.
ALWAYS_THINK_ENGINES = ('basalt',)
_NO_THINK = ('none', 'off')


def basalt_body(body):
    """Drop reasoning_effort none/off, enable_thinking false (top level or in chat_template_kwargs), thinking false and
    reasoning {effort: none} from a Basalt request; any other body is returned unchanged, byte for byte."""
    if not body:
        return body
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if not isinstance(data, dict):
        return body
    changed = False
    raw = data.get('reasoning_effort')
    if isinstance(raw, str) and raw.strip().lower() in _NO_THINK:
        data.pop('reasoning_effort'); changed = True
    for key in ('enable_thinking', 'thinking'):
        if data.get(key) is False:
            data.pop(key); changed = True
    reasoning = data.get('reasoning')
    if isinstance(reasoning, dict) and str(reasoning.get('effort') or '').strip().lower() in _NO_THINK:
        data.pop('reasoning'); changed = True
    kwargs = data.get('chat_template_kwargs')
    if isinstance(kwargs, dict):
        kw = dict(kwargs)
        if kw.get('enable_thinking') is False:
            kw.pop('enable_thinking')
        if str(kw.get('reasoning_effort') or '').strip().lower() in _NO_THINK:
            kw.pop('reasoning_effort')
        if kw != kwargs:
            data['chat_template_kwargs'] = kw; changed = True
    return json.dumps(data).encode() if changed else body


def rewrite_flash_model(body):
    """Rewrite a basalt-routed body's `model` to FLASH_MODEL (Flash Smart): Basalt answers 404 to a name it does not
    serve, so the retired IQ3 id, any 'flash-next' name and any other name routed to :8090 must go before the request
    gets there. Only `model` changes; a body already naming Flash Smart is returned byte for byte."""
    if not body:
        return body
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if isinstance(data, dict) and isinstance(data.get('model'), str) and data['model'] != FLASH_MODEL:
        data['model'] = FLASH_MODEL
        return json.dumps(data).encode()
    return body


def rewrite_kv_model(body):
    """Rewrite legacy 'qwen3.8-27b-long' to 'qwen3.8-27b' for kvllama (:8092 only serves 'qwen3.8-27b')."""
    if not body:
        return body
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if isinstance(data, dict) and isinstance(data.get('model'), str) and data['model'].strip().lower() == 'qwen3.8-27b-long':
        data['model'] = 'qwen3.8-27b'
        return json.dumps(data).encode()
    return body


# Thinking-loop trim (8 Dec 2026, Ryan: "How can we stop loops permanently. I should be able to work thru a few
# compactions without everything degenerating"). Qwen4 keeps every earlier turn's thinking in its prompt
# (preserve_thinking, on by default), so a turn whose thinking degenerated primes the same thing in every later request.
# Two kinds seen: filler loops ("OK. / Here. / Let me write it.", Pocket chat 86458, 7 Dec: 20 in a row) and an inline
# tic that grew turn by turn ("Hmm, \u2713 hmm: hmm, hmm, hmm", chat 89848, 8 Dec, across five of Ryan's messages).
# Replay of 86458 (/mnt/share/ai/basalt-main-qwen4-20261208, levers.py): history with a looped turn loops 8/8; with the
# looped thinking taken out 0/8; presence_penalty 1.0 (Basalt's default 64-token window) 5/8; effort high 8/8.
# So the broker cuts a degenerated thinking block in an EARLIER assistant turn back to the reasoning before it went
# bad. Tests, on the last 4,000 chars of a block of 3,000+ chars: (a) half or more of the lines are short and occur 3+
# times; (b) under half of the 4-word sequences are distinct; (c) one word outside a short function-word list is 30%+
# of the words. Over every Pocket thinking block (~5,400, all models) these flag the 20 loops of 86458, the 10 worst
# turns of 89848 and one Inkling block where no bad region is found (so it is left alone). The milder early turns of
# 89848's tic are not caught: no statistic separates them from hex dumps or code-heavy reasoning.
# Deterministic, so the cached prompt prefix holds after the first cut. Off: THINK_TRIM = False.
THINK_TRIM = True
THINK_FIELDS = ('reasoning_content', 'reasoning')
FILLER_TAIL, FILLER_SHORT, FILLER_SHARE = 4000, 40, 0.5
RUN_WINDOW, RUN_SHARE = 12, 0.75
INLINE_UNIQ, INLINE_TOP, INLINE_WIN, INLINE_STEP = 0.5, 0.3, 1500, 250
_WORD = re.compile(r"[A-Za-z']+|[\u2713\u2717]")
_FUNCTION_WORDS = frozenset('the a an to of and or in on at for is it i me my we you be this that with as by from but not '
                            'if so then let s t can do no yes ok'.split())


def _filler_lines(text):
    """Non-empty stripped lines of text and how often each occurs."""
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    counts = {}
    for l in lines:
        counts[l] = counts.get(l, 0) + 1
    return lines, counts


def _filler_tail(text):
    lines, counts = _filler_lines(text[-FILLER_TAIL:])
    if len(lines) < 10:
        return False
    return sum(1 for l in lines if len(l) <= FILLER_SHORT and counts[l] >= 3) / len(lines) >= FILLER_SHARE


def _inline_bad(text):
    """(b) or (c) on this stretch of text; False when it has under 200 words."""
    w = [t.lower() for t in _WORD.findall(text)]
    if len(w) < 200:
        return False
    grams = [tuple(w[i:i + 4]) for i in range(len(w) - 3)]
    if len(set(grams)) / len(grams) < INLINE_UNIQ:
        return True
    counts = {}
    for t in w:
        if t not in _FUNCTION_WORDS:
            counts[t] = counts.get(t, 0) + 1
    return bool(counts) and max(counts.values()) / len(w) >= INLINE_TOP


def thinking_looped(text):
    """True when the tail of a thinking block degenerated (filler loop or inline repetition)."""
    if not isinstance(text, str) or len(text) < 3000:   # shorter: a 2k code block of '...' lines tripped (a)
        return False
    return _filler_tail(text) or _inline_bad(text[-FILLER_TAIL:])


def trim_thinking(text):
    """text cut where it went bad: when it holds a run of filler lines (RUN_WINDOW non-empty lines, RUN_SHARE of them
    short lines occurring 3+ times in the block), at the first such short repeated line; else at the line start before
    the first INLINE_WIN-char window that fails (b)/(c). The text unchanged when neither is found."""
    raw = text.split('\n')
    _, counts = _filler_lines(text)
    idx = [i for i, l in enumerate(raw) if l.strip()]
    rep = [len(raw[i].strip()) <= FILLER_SHORT and counts[raw[i].strip()] >= 3 for i in idx]
    for k in range(0, max(len(idx) - RUN_WINDOW + 1, 0)):
        if rep[k] and sum(rep[k:k + RUN_WINDOW]) >= RUN_SHARE * RUN_WINDOW:
            # a dense run proves the loop; cut at its first short repeated line, which comes well before the run: these
            # loops creep in ('Let me write it.' between real lines for thousands of chars). Replay of 86458 turns 96/98
            # (cutab.py, new build): cut at the run 2/8 loops, cut here 0/8, thinking dropped 0/8 but 3/8 then skipped
            # thinking altogether.
            return '\n'.join(raw[:idx[rep.index(True)]]).rstrip()
    for at in range(0, max(len(text) - INLINE_WIN, 0) + 1, INLINE_STEP):
        if _inline_bad(text[at:at + INLINE_WIN]):
            return text[:text.rfind('\n', 0, at) + 1].rstrip() if at else ''
    return text


def _thinking_text(v):
    """A reasoning field as text: a string, or a list of {'text': ...} parts joined (Basalt accepts both)."""
    if isinstance(v, str):
        return v
    if isinstance(v, list) and all(isinstance(p, dict) and isinstance(p.get('text'), str) for p in v):
        return ''.join(p['text'] for p in v)
    return None


def trim_looped_thinking(body):
    """(body, n): earlier assistant turns' degenerated thinking cut back (see above); n = turns changed. A block cut to
    nothing loses the field (renders as empty thinking). The last message is never touched (it may be a prefill the
    client continues). Anything unparsable passes unchanged."""
    if not THINK_TRIM or not body:
        return body, 0
    try:
        data = json.loads(body)
    except ValueError:
        return body, 0
    msgs = data.get('messages') if isinstance(data, dict) else None
    if not isinstance(msgs, list) or len(msgs) < 2:
        return body, 0
    n = 0
    for m in msgs[:-1]:
        if not isinstance(m, dict) or m.get('role') != 'assistant':
            continue
        for f in THINK_FIELDS:
            text = _thinking_text(m.get(f))
            if not thinking_looped(text):
                continue
            cut = trim_thinking(text)
            if cut == text:   # flagged but no bad region found (one Inkling block): leave it, don't count it
                continue
            if cut:
                m[f] = cut
            else:
                m.pop(f)
            n += 1
    return (json.dumps(data).encode(), n) if n else (body, 0)


# Loop guard (11 Nov 2026). Three agent sessions (9 and 11 Nov) repeated one tool call with the same result 55-80
# times in a row. Replaying every recorded pi / Pi Pocket session: normal work never repeats a step (same calls, same
# arguments, same results) more than twice. So the 3rd identical step gets a note on its tool result, and the 6th
# is refused before any GPU swap, which ends the client's turn. Every client goes through here, so one guard covers
# pi, Pi Pocket, Paseo and Open WebUI. The note sits on the last message only: the cached prompt prefix is untouched.
LOOP_NUDGE_AT = 3
LOOP_STOP_AT = 6
LOOP_NOTE = ('\n\n[Homelab broker: you have now made exactly this tool call and got exactly this result {n} times in '
             'a row. Repeating it will not change the answer. Do not call it again: use what you already have, '
             'try a different approach, or tell Ryan what is blocking you.]')


def _tool_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(p.get('text') or '' for p in content if isinstance(p, dict))
    return ''


def _tool_args(raw):
    if isinstance(raw, str):
        try:
            return json.dumps(json.loads(raw), sort_keys=True)
        except ValueError:
            return raw
    return json.dumps(raw, sort_keys=True)


def loop_run(messages):
    """How many identical tool steps end this conversation. A step is one assistant message with tool calls plus
    the tool results after it; two steps are identical when the calls (name + arguments) and the results match.
    0 unless the last message is a tool result (a new message from Ryan ends any run)."""
    if not isinstance(messages, list) or not messages or not isinstance(messages[-1], dict) \
            or messages[-1].get('role') != 'tool':
        return 0
    steps, i = [], len(messages) - 1
    while i >= 0:
        results = []
        while i >= 0 and isinstance(messages[i], dict) and messages[i].get('role') == 'tool':
            results.insert(0, _tool_text(messages[i].get('content')))
            i -= 1
        m = messages[i] if i >= 0 else None
        calls = m.get('tool_calls') if isinstance(m, dict) and m.get('role') == 'assistant' else None
        if not results or not isinstance(calls, list) or not calls:
            break
        sig = tuple(sorted(((c.get('function') or {}).get('name'), _tool_args((c.get('function') or {}).get('arguments')))
                           for c in calls if isinstance(c, dict)))
        steps.append((sig, tuple(results)))
        if steps[-1] != steps[0]:
            steps.pop()
            break
        i -= 1
    return len(steps)


def loop_guard(body):
    """(body, run): the request with a note on its last tool result once a loop starts, and how long the run is.
    Never raises: a body it cannot read goes through unchanged."""
    try:
        data = json.loads(body)
        messages = data.get('messages') if isinstance(data, dict) else None
        run = loop_run(messages)
        if run < LOOP_NUDGE_AT or run >= LOOP_STOP_AT:
            return body, run
        last, note = messages[-1], LOOP_NOTE.format(n=run)
        if isinstance(last.get('content'), list):
            last['content'] = list(last['content']) + [{'type': 'text', 'text': note.strip()}]
        else:
            last['content'] = _tool_text(last.get('content')) + note
        return json.dumps(data).encode(), run
    except Exception:
        return body, 0


def llama_ids(max_age=60.0):
    """llama-server's model ids (cached); [] when it can't be asked, so a request then goes through and llama answers."""
    if time.time() - _llama_ids['at'] > max_age:
        try:
            _llama_ids['ids'] = [m['id'] for m in ai_monitor.fetch(f'http://{PC}:8080/v1/models', llama_token())
                                 .get('data', []) if isinstance(m, dict) and m.get('id')]
            _llama_ids['at'] = time.time()
        except Exception:
            return _llama_ids['ids']
    return _llama_ids['ids']


def llama_token():
    return json.loads(ai_monitor.CONFIG.read_text())['token']


def _llama_models(port, label):
    try:
        items = [m for m in ai_monitor.fetch(f'http://{PC}:{port}/v1/models', llama_token()).get('data', [])
                 if isinstance(m, dict) and m.get('id') and m['id'].strip().lower() != 'qwen3.8-27b-long']
        # llama-server's entries pass through whole: their `status` (loaded/unloaded) is what the approver judges read
        return [dict(m, owned_by=m.get('owned_by') or 'llama-server') for m in items]
    except Exception as exc:
        log(f'models: {label} list unavailable ({exc.__class__.__name__})')
        return []


def all_models():
    """OpenAI /v1/models for every engine: kvllama (:8092), llama (:8080), plus the four Basalt servers
    (Flash :8090, Inkling :8093, Qwen4 :8095, NemoChonk :8096)."""
    data, seen = [], set()
    for m in (_llama_models(LLAMA['kvllama'], 'kvllama-server')
              + _llama_models(LLAMA['llama'], 'llama-server')):
        if m['id'] not in seen:
            seen.add(m['id'])
            data.append(m)
    for engine, name in basalt_names().items():
        # /health names only the loaded (or first) model, and it can still report the retired IQ3 id until the Basalt
        # config changes. :8090 therefore always lists the Flash id it serves now, and never the retired one.
        if engine == 'basalt' and name:
            name = FLASH_MODEL
        if name and name not in seen:
                seen.add(name)
                data.append({'id': name, 'object': 'model', 'owned_by': engine, 'created': 0})
    return {'object': 'list', 'data': data}


def remember(row):
    """One history row per generation request (Local AI page). Never lets a history problem touch the request."""
    try:
        ai_history.record(row)
    except Exception as exc:
        log(f'history not recorded: {exc.__class__.__name__}')


def refuse(method, path, headers):
    """(code, message) for a request the broker must not forward, else None. A web page on any LAN device could
    otherwise send a simple cross-site POST here and force a GPU swap (code review, 30 Oct 2026)."""
    host = headers.get('Host', '').rsplit(':', 1)[0].strip('[]').lower()
    if host not in HOSTS | PAGES:
        return 421, 'Unknown host name'
    origin = headers.get('Origin')
    if origin is not None and not (host in PAGES and origin.lower() in ('https://' + host, 'http://' + host)):
        return 403, 'Browser requests from other sites are not accepted'
    length = headers.get('Content-Length')
    if length is not None and not (length.isascii() and length.isdigit()):
        return 400, 'Bad Content-Length'
    if needs_gpu(method, path) and headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
        return 415, 'Generation requests must be JSON'
    return None


class Handler(http.server.BaseHTTPRequestHandler):
    # HTTP/1.0 responses end when the connection closes, so streamed (SSE) bodies need no re-chunking.
    protocol_version = 'HTTP/1.0'
    timeout = 120  # a client that stops sending its request is dropped instead of holding a thread

    def log_message(self, *args):
        pass

    def fail(self, code, message, retry_after=None):
        raw = json.dumps({'error': {'message': message, 'type': 'gpu_broker'}}).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        if retry_after is not None:
            self.send_header('Retry-After', str(retry_after))
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def reply_json(self, payload, code=200):
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def forward(self):
        """Every way out of a request that ran under the lease (reply, error, refusal, early return) reports to
        lease_finish, so a failed request can never keep its lease 'working' (see lease_finish)."""
        self._lease_counted, self._lease_run = False, None  # _lease_run: [key, ok, tail] once the lease is granted
        self._queue_error = None
        try:
            return self._forward()
        finally:
            run = self._lease_run
            if run:
                lease_finish(time.time(), run[0], self._lease_counted, run[1], run[2])

    def _forward(self):
        engine, (host, port) = self.server.engine, self.server.upstream
        if not client_allowed(self.client_address[0]):
            return self.fail(403, 'This machine may not use the GPU broker')
        problem = refuse(self.command, self.path, self.headers)
        if problem:
            return self.fail(*problem)
        length = int(self.headers.get('Content-Length') or 0)
        if length > MAX_BODY:
            return self.fail(413, 'Request too large')
        body = self.rfile.read(length) if length else None
        generate = needs_gpu(self.command, self.path)
        # Queue status and lease release (never GPU work, never queued themselves). Same host/origin rules as
        # everything else here (refuse()); release additionally needs the dashboard action header.
        qpath = self.path.split('?', 1)[0].rstrip('/')
        if self.command == 'GET' and qpath == '/queue/status':
            return self.reply_json(lease_snapshot())
        if self.command == 'POST' and qpath == '/queue/job':
            return self.queue_job(body)
        if self.command == 'POST' and qpath == '/queue/job/release':
            return self.queue_job_release(body)
        if self.command == 'POST' and qpath == '/queue/release':
            return self.queue_release(body)
        if self.command == 'POST' and qpath == '/queue/tool':
            return self.queue_tool(body)
        extra = {}
        if engine == 'auto':
            path = self.path.split('?', 1)[0].rstrip('/')
            if self.command == 'GET' and path in ('/v1/models', '/models'):
                return self.reply_json(all_models())
            if self.command == 'GET' and path in ('', '/health', '/v1'):
                return self.reply_json({'status': 'ok', 'service': 'gpu_broker', 'models': '/v1/models'})
            if not generate:
                return self.fail(404, 'This URL only lists models (/v1/models) and generates; use /v1/chat/completions')
            try:
                model = json.loads(body or b'{}').get('model')
            except (ValueError, AttributeError):
                return self.fail(400, 'Request body is not a JSON object')
            if not isinstance(model, str) or not model.strip():
                return self.fail(400, 'Name a model (GET /v1/models lists them)')
            engine = route(model)
            if engine == 'llama':
                known = llama_ids()
                if known and model not in known:  # refuse before any swap: an unknown name must not unload a Basalt server
                    return self.fail(404, f'Unknown model {model!r}; GET /v1/models lists the available ones')
            host, port = self.server.upstream[0], self.server.ports[engine]
            if engine in LLAMA:
                extra['Authorization'] = 'Bearer ' + llama_token()
        if generate and body:
            body, run = loop_guard(body)
            if run >= LOOP_STOP_AT:
                model = ai_history.model_of(body)
                log(f'loop guard: {model} repeated one tool step {run} times; turn refused')
                remember(dict(ts=time.time(), engine=engine, model=model, ok=0, status=409, swap='loop', wall_s=0.0))
                return self.fail(409, f'Loop guard: the same tool call returned the same result {run} times in a row, '
                                      'so this turn was stopped. Send a new message to go on.')
            if run >= LOOP_NUDGE_AT:
                log(f'loop guard: {ai_history.model_of(body)} repeated one tool step {run} times; note added')
        if generate and body:
            body, trimmed = trim_looped_thinking(body)
            if trimmed:
                log(f'thinking trim: {ai_history.model_of(body)} {trimmed} looped thinking block(s) in history cut back')
        # Basalt only serves one Flash name: rewrite before the history row is made and before any engine swap, so
        # the row and the /v1/load both name the model that actually runs (spec flash-smart-dashboard, A2).
        if generate and engine == 'basalt':
            body = rewrite_flash_model(body)
        if generate and engine == 'kvllama':
            body = rewrite_kv_model(body)
        # Inkling (Basalt) takes every effort level natively (none/minimal/low/medium/high/xhigh/max) and still thinks
        # briefly at none, so its body passes unchanged; llama_body() is for llama-server / Qwen 27B.
        if generate and engine in ('llama', 'kvllama'):
            body = llama_body(body)
        if generate and engine in ALWAYS_THINK_ENGINES:
            body = basalt_body(body)
        # A Basalt chat page has its own Load button; it must free the GPU of llama models first, like a request.
        load = engine in BASALT and self.command == 'POST' and self.path.split('?', 1)[0].rstrip('/') == '/load'
        t0, held = time.time(), False
        row = dict(ts=t0, engine=engine, model=ai_history.model_of(body) if generate and body else None, ok=0,
                   status=None, client=client_ip(self.client_address[0]), queued_s=None)
        # Manual pause (gaming mode): refuse every GPU request at once - no wake, no queue wait, no swap - and
        # record it like the game pause does, so the history shows the refusal.
        if (generate or load) and (ai_monitor.pause_state() or {}).get('paused') is True:
            if generate:
                remember(dict(row, status=503, swap='paused', wall_s=time.time() - t0))
            return self.fail(503, 'Local AI is paused from the dashboard (gaming mode). Resume it on Local AI.')
        # Session queue: park behind the lease holder instead of swapping the engine away. Pass-through clients
        # (PASS_THROUGH) and status reads take no part; the holder's own requests ride straight through (this
        # covers side requests too: compaction summaries and retries carry the same session key).
        lease_key = None
        waited = None
        job_busy = job_lease_active() if QUEUE_ENABLED else False
        pass_client = is_pass_through(self.client_address[0])
        # Ordinary generation keeps the old queue rule. While a job holds the lease, every GPU work request
        # (including a Basalt /load) waits; pass-through clients get their own bounded wait instead of bypassing it.
        if (generate or load) and QUEUE_ENABLED and ((generate and not pass_client) or job_busy):
            if pass_client and job_busy:
                lease_key = 'fb:job-pass-' + uuid.uuid4().hex
            else:
                lease_key = session_key(self.headers, body, client_ip(self.client_address[0]))
            if is_job_key(lease_key):
                return self.fail(403, 'job:<id> lease keys are reserved for GPU jobs')
            try:
                streaming = bool(json.loads(body or b'{}').get('stream'))
            except Exception:
                streaming = False
            # Do not commit an SSE response before a pass-through grant: its bounded wait can still end in 503.
            wait_streaming = streaming and not (pass_client and job_busy)
            granted, waited = self.lease_wait(lease_key, wait_streaming, engine,
                                               pass_through=pass_client and job_busy)
            if not granted:
                if waited is None:  # ghost: the waiter left the line itself (hung up); nothing reached the GPU
                    log(f'queue: {lease_key[:24]} ({client_ip(self.client_address[0])}) queued request abandoned')
                    return
                if generate:
                    remember(dict(ts=time.time(), engine=engine, model=ai_history.model_of(body) if body else None,
                                ok=0, status=503, swap='queued', queued_s=waited, wall_s=waited,
                                client=client_ip(self.client_address[0])))
                message = self._queue_error or (
                    f'The GPU is held by another session; this non-streaming request waited its '
                    f'{QUEUE_HOLD_S} s queue hold and may try again')
                return self.fail(503, message, max(10, int(QUEUE_HOLD_S)))
        if lease_key:
            self._lease_run = [lease_key, False, b'']
        if waited is not None:
            row['queued_s'] = waited
        # A granted but already-committed stream must stay non-silent: undici drops a stream quiet for 300 s, and
        # waking the PC plus the engine swap can exceed that. Comments keep flowing until the first real chunk goes.
        sse_hold = threading.Event() if getattr(self, '_sse_committed', False) else None
        if sse_hold:
            def sse_keep():
                while not sse_hold.wait(QUEUE_KEEPALIVE_S):
                    try:
                        self.wfile.write(b': waiting, engine starting\n\n')
                        self.wfile.flush()
                    except OSError:
                        return  # client hung up; the drain loop's own write will end the request
            threading.Thread(target=sse_keep, daemon=True).start()
        if generate or load:
            try:
                woke = ensure_awake(engine)
            except WakeTimeout as exc:
                log(f'wake: failed after {time.time() - t0:.0f} s ({exc})')
                if generate:
                    remember(dict(row, status=503, swap='wake-failed', wall_s=time.time() - t0))
                return self.fail(503, f'The gaming PC did not wake up within {WAKE_TIMEOUT} s. Try again, or wake it '
                                      'from the dashboard.')
            if woke is None:
                maybe_cancel_sleep()  # the PC is up; a sleep countdown must not cut this request's work
            try:
                row['swap'] = ensure(engine, hold=generate, model=row['model'])
                held = generate
            except ManualPaused:
                if generate:
                    remember(dict(row, status=503, swap='paused', wall_s=time.time() - t0))
                return self.fail(503, 'Local AI is paused from the dashboard (gaming mode). Resume it on Local AI.')
            except JobActive as exc:
                # a GPU test job took the lease after this request's gate: never load an engine under it
                if generate:
                    remember(dict(row, status=503, swap='job', wall_s=time.time() - t0))
                return self.fail(503, exc.message, 30)
            except GamePaused:
                if generate:
                    remember(dict(row, status=503, swap='game', wall_s=time.time() - t0))
                return self.fail(503, 'A game is running on the gaming PC, so its GPU is paused. Try again after the game.')
            except Exception as exc:
                log(f'switch failed: {exc}')
                if generate:
                    remember(dict(row, status=503, swap='failed', wall_s=time.time() - t0))
                return self.fail(503, 'The gaming PC could not switch its GPU to this engine. Try again shortly.')
            if generate:
                ram_settle(engine, woke)  # Basalt only: wait out the post-resume RAM dip (bounded, fail open)
            if woke is not None:
                row['swap'] = f'wake+{row["swap"]}' if row['swap'] else 'wake'
                row['swap_s'] = time.time() - t0
            else:
                row['swap_s'] = time.time() - t0 if row['swap'] else None
        t1, tail, first = time.time(), b'', None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        if extra:  # the unified port's own credentials replace whatever key the client sent
            headers = {k: v for k, v in headers.items() if k.lower() not in ('authorization', 'x-api-key')}
            headers.update(extra)
        conn = http.client.HTTPConnection(host, port, timeout=ai_monitor.SWITCH_TIMEOUT)
        started = sse = False
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            upstream = conn.getresponse()
            started = True
            sse = 'text/event-stream' in (upstream.getheader('Content-Type') or '')
            confirm_awake()  # any upstream answer (any engine, any status) proves the PC is up for the next 15 s
            if not getattr(self, '_sse_committed', False):
                self.send_response(upstream.status, upstream.reason)
                for k, v in upstream.getheaders():
                    if k.lower() not in HOP or (k.lower() == 'content-length' and not upstream.chunked):
                        self.send_header(k, v)
                self.end_headers()
            elif not 200 <= upstream.status < 300:
                # 200 + SSE headers went out while parked (queue), but the upstream refused after the grant:
                # status can no longer be sent, so tell the client in-body - one data: error event plus [DONE].
                detail = upstream.read()[:200].decode('utf-8', 'replace').strip()
                try:
                    msg = json.loads(detail).get('error', {}).get('message') or detail
                except (ValueError, AttributeError):
                    msg = detail or upstream.reason or 'engine refused'
                try:
                    self.wfile.write(('data: %s\n\ndata: [DONE]\n\n' % json.dumps(
                        {'error': {'message': 'the GPU refused this queued request after its turn: %s' % msg}})).encode())
                    self.wfile.flush()
                except OSError:
                    pass  # client already gone
            row['status'] = upstream.status
            while True:
                chunk = upstream.read1(65536)
                if not chunk:
                    break
                if generate:
                    first = first or time.time()
                    tail = (tail + chunk)[-ai_history.TAIL:]
                if sse_hold:
                    sse_hold.set()  # real output started: stop the comments
                self.wfile.write(chunk)
                self.wfile.flush()
            row['ok'] = int(200 <= upstream.status < 300)
        except (ConnectionError, OSError) as exc:
            if not started:
                forget_awake()  # the awake stamp was the only reason not to probe: distrust it, wake on the next request
                try:
                    self.fail(502, 'The gaming PC did not answer.')
                except OSError:
                    pass
            log(f'{self.command} {self.path} ({engine}): {exc.__class__.__name__}')
        finally:
            conn.close()
            if sse_hold:
                sse_hold.set()  # no chunk ever came (or the stream ended): the comment thread must not outlive it
            if held:
                release(engine)
            if generate:
                if self._lease_run:
                    # done/waiting signal for the lease from the reply's own tail (finish_reason / ask tool call);
                    # forward() reports it (or the failure) through lease_finish once this request has ended.
                    self._lease_run[1:] = [bool(row.get('ok')), tail]
                hist = row
                if row.get('ok') and sse and not stream_finished(tail):
                    # the lease keeps the real result (a cut stream is not a finished turn); the history says failed
                    hist = dict(row, ok=0)
                    log(f'{self.command} {self.path} ({engine}): stream ended without a finish (engine cut it)')
                remember(dict(hist, ttfb_s=first - t1 if first else None, wall_s=time.time() - t0, **(ai_history.timings(tail) if hist['ok'] else {})))

    do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = forward

    def queue_job(self, body):
        """POST /queue/job: enqueue one GPU job and long-poll for its grant. Only Proxmox may use this endpoint."""
        if self.headers.get('X-Dashboard-Action', '') != '1':
            return self.fail(401, 'X-Dashboard-Action: 1 required')
        if client_ip(self.client_address[0]) != '192.168.0.3':
            return self.fail(403, 'GPU job leases may only be submitted by Proxmox')
        if not QUEUE_ENABLED:
            return self.reply_json({'state': 'refused', 'reason': 'queue disabled'})
        try:
            data = json.loads(body) if body else {}
        except (ValueError, AttributeError):
            return self.fail(400, 'body must be a JSON object')
        if not isinstance(data, dict):
            return self.fail(400, 'body must be a JSON object')
        job_id = data.get('id')
        session_key_value = data.get('session_key')
        timeout_s = data.get('timeout_s', 1800)
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
            return self.fail(400, 'id must be 1..128 letters, digits, dot, underscore or dash')
        if not isinstance(session_key_value, str) or not session_key_value or len(session_key_value) > 200:
            return self.fail(400, 'session_key must be a non-empty string of at most 200 characters')
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 1 <= timeout_s <= 10800:
            return self.fail(400, 'timeout_s must be between 1 and 10800 seconds')
        key = 'job:' + job_id
        deadline = time.time() + JOB_WAIT_S
        while True:
            with _lease_cv:
                now = time.time()
                lease_update(now, locked=True)
                refused = job_refusal_for(key, now)
                if refused is not None:  # an earlier or overlapping poll already got this refusal: same answer
                    payload = {'state': 'refused', 'reason': refused}
                    break
                if _lease.get('key') != key:
                    entry = next((q for q in _queue if q.get('key') == key), None)
                    if entry is None:
                        entry = {'key': key, 'client': '192.168.0.3', 'first': now,
                                 'job': {'id': job_id, 'session_key': session_key_value, 'since': now,
                                         'timeout_s': int(timeout_s), 'ready': False}}
                        queue_add(entry)
                        lease_update(now, locked=True)
                if _lease.get('key') == key:
                    job = current_job()
                    if job is None:
                        payload = {'state': 'refused', 'reason': 'invalid job lease state'}
                        break
                    if job.get('ready'):
                        payload = {'state': 'granted', 'position': 0}
                        break
                    if key not in _job_prepare_workers:
                        token = uuid.uuid4().hex
                        _job_prepare_workers[key] = token
                        _lease['job']['prepare_token'] = token
                        threading.Thread(target=_prepare_job_worker, args=(key, token), daemon=True).start()
                    # The unload can take longer than JOB_WAIT_S. Keep the HTTP poll bounded; the worker continues
                    # and a later poll sees ready/refused without starting another unload.
                    if now >= deadline:
                        payload = {'state': 'queued', 'position': 0}
                        break
                    _lease_cv.wait(min(JOB_POLL_S, max(0, deadline - now)))
                    continue
                position = 1 + next((i for i, q in enumerate(_queue) if q.get('key') == key), 0)
                if now >= deadline:
                    payload = {'state': 'queued', 'position': position}
                    break
                _lease_cv.wait(min(JOB_POLL_S, max(0, deadline - now)))
        return self.reply_json(payload)

    def queue_job_release(self, body):
        """POST /queue/job/release: release only the named job lease, then hand over as usual."""
        if self.headers.get('X-Dashboard-Action', '') != '1':
            return self.fail(401, 'X-Dashboard-Action: 1 required')
        if client_ip(self.client_address[0]) != '192.168.0.3':
            return self.fail(403, 'GPU job leases may only be released by Proxmox')
        try:
            data = json.loads(body) if body else {}
        except (ValueError, AttributeError):
            return self.fail(400, 'body must be a JSON object')
        job_id = data.get('id') if isinstance(data, dict) else None
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
            return self.fail(400, 'id must be a valid job id')
        if not QUEUE_ENABLED:
            return self.reply_json({'released': False, 'reason': 'queue disabled'})
        key = 'job:' + job_id
        with _lease_cv:
            now = time.time()
            lease_update(now, locked=True)
            job = current_job() if _lease.get('key') == key else None
            if _lease.get('key') == key and job is not None:
                old = _lease['key']
                if job.get('preparing'):
                    remember_job_refusal(key, 'job released while preparation was running', now)
                _queue[:] = [q for q in _queue if q.get('key') != key]
                _lease.update(engine=None, key=None, client=None, since=0.0, last_req=0.0, release_at=float('inf'),
                              state=None, entered=False, busy=0, tool_since=None, job=None)
                lease_update(now, locked=True)
                payload = {'released': True, 'was': old, 'now_holder': _lease.get('key')}
                new = _lease.get('key')
                log(f'queue: GPU job lease released: {old} -> {new or "free"}')
                _lease_cv.notify_all()
            elif any(q.get('key') == key for q in _queue):
                _queue[:] = [q for q in _queue if q.get('key') != key]
                remember_job_refusal(key, 'job cancelled while queued', now)
                lease_update(now, locked=True)
                payload = {'released': True, 'was': key, 'now_holder': _lease.get('key'), 'queued': True}
                log(f'queue: GPU job removed while queued: {key}')
                _lease_cv.notify_all()
            else:
                payload = {'released': False, 'reason': 'not the job holder'}
        return self.reply_json(payload)

    def queue_release(self, body):
        """POST /queue/release: drop the current lease. Needs X-Dashboard-Action: 1 plus the host/origin rules
        refuse() already enforces (same guard as the dashboard's other actions). With {"session": key} it releases
        only that holder; with an empty body it releases a holder already waiting (ask open) or done (turn ended),
        never one mid-turn: the rh-queue drop-in calls it at run.ended, when the broker has already marked the
        holder done from its reply tail."""
        if self.headers.get('X-Dashboard-Action', '') != '1':
            return self.fail(401, 'X-Dashboard-Action: 1 required')
        try:
            want = (json.loads(body) if body else {}).get('session')
        except (ValueError, AttributeError):
            return self.fail(400, 'body must be JSON ({"session": key}) or empty')
        if not QUEUE_ENABLED:
            return self.reply_json(dict(released=False, reason='queue disabled'))
        with _lease_cv:
            if not _lease['key']:
                return self.reply_json(dict(released=False, reason='no holder'))
            if is_job_key(_lease['key']):
                return self.fail(409, 'GPU job leases must be released through /queue/job/release')
            if want is not None and want != _lease['key']:
                return self.reply_json(dict(released=False, reason='not the holder'))
            if want is None and _lease['state'] == 'working':
                return self.fail(409, 'holder is mid-turn (working): send its session id to force, or let the '
                                      'done/idle rules release it')
            old = _lease['key']
            _lease.update(engine=None, key=None, client=None, since=0.0, last_req=0.0, release_at=float('inf'), state=None,
                          entered=False, busy=0, tool_since=None)
            lease_update(time.time(), locked=True)  # hand the freed lease to the queue head at once
            _lease_cv.notify_all()
            new = _lease['key']
        log(f'queue: lease released by action: {old[:24]} -> {new[:24] if new else "free"}')
        return self.reply_json(dict(released=True, was=old, now_holder=new))

    def queue_tool(self, body):
        """POST /queue/tool {"session": key, "running": true|false}: the rh-queue drop-in reports that the holder's own
        tool call started (true) or its last one ended (false). Same guard as /queue/release. Only the holder's report
        counts. Either edge restarts the idle clock: a long command that just ended is not idle, and the reply that
        follows it lands within seconds."""
        if self.headers.get('X-Dashboard-Action', '') != '1':
            return self.fail(401, 'X-Dashboard-Action: 1 required')
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = None
        want = data.get('session') if isinstance(data, dict) else None
        running = data.get('running') if isinstance(data, dict) else None
        if not isinstance(want, str) or not want or not isinstance(running, bool):
            return self.fail(400, 'body must be JSON {"session": key, "running": true|false}')
        if not QUEUE_ENABLED:
            return self.reply_json(dict(holder=False, reason='queue disabled'))
        with _lease_cv:
            now = time.time()
            if want != _lease['key'] or is_job_key(want):
                return self.reply_json(dict(holder=False))
            _lease['last_req'] = max(_lease['last_req'], now)
            if running:
                if _lease.get('tool_since') is None:
                    _lease['tool_since'] = now
            else:
                _lease['tool_since'] = None
            lease_update(now, locked=True)
            _lease_cv.notify_all()
        return self.reply_json(dict(holder=True, running=running))

    def lease_wait(self, key, streaming, engine=None, pass_through=False):
        """Park until this session may run: (True, waited_s), or (False, waited_s) for a non-streaming caller past
        QUEUE_HOLD_S (its entry keeps its place only until that session could plausibly return: expire=now+QUEUE_HOLD_S,
        past that the next tick drops it as a ghost), or (False, None) when the client hung up (its entry is removed
        the same tick - dead waiters must not block the line). A queued streaming caller commits 200 + SSE headers
        at once, then sends `: queued, position N` comments every QUEUE_KEEPALIVE_S until granted (measured: undici
        drops a stream silent for 300 s; 15 s comments keep pi-family clients alive). The holder (and its side
        requests: same session key) returns immediately; a lease granted to this very request clears entered.
        All socket writes happen OUTSIDE _lease_cv (decide under the lock, write after releasing it): a client
        whose receive buffer is full can block wfile.write for minutes, and that must never stall other sessions'
        grants - a blocked waiter costs the line at most GRANTED_UNUSED_S (the unused rule), not the block."""
        t0 = time.time()
        first_tick = True
        while True:
            with _lease_cv:
                lease_update(time.time(), locked=True)
                if _lease['key'] == key:
                    _lease['last_req'] = time.time()
                    _lease['entered'] = False  # the request for a queue-head grant actually landed
                    _lease['engine'] = engine
                    # a new request from the holder: its turn is on again, so an old done/ask grace no longer applies
                    _lease['state'], _lease['release_at'] = 'working', float('inf')
                    _lease['busy'] = _lease.get('busy', 0) + 1
                    self._lease_counted = True
                    return True, max(0.0, time.time() - t0)
                if pass_through:
                    waiting = next((q for q in _queue if q.get('key') == key), None)
                    if waiting is not None and time.time() >= waiting.get('pass_deadline', float('inf')):
                        _queue.remove(waiting)
                        self._queue_error = job_busy_message(waiting.get('job_id', 'unknown'))
                        _lease_cv.notify_all()
                        return False, time.time() - t0
                if not _lease['key']:
                    lease_grant(key, client_ip(self.client_address[0]), time.time())
                    _lease['engine'] = engine
                    _lease['busy'] = 1
                    self._lease_counted = True
                    _lease_cv.notify_all()
                    return True, max(0.0, time.time() - t0)
                rider = side_rider(key, client_ip(self.client_address[0]), engine)
                if rider and not _inflight.get(engine):
                    # The holder's own conversation's side job (Pocket compaction sends no session header): it
                    # runs in the next gap between the holder's requests, on the engine already loaded. The lease
                    # stays with the holder, so its turn is never interrupted and no queue position is taken.
                    stale = next((q for q in _queue if q['key'] == key), None)
                    if stale is not None:
                        _queue.remove(stale)
                    log(f"queue: side request {key[:24]} rides with holder {_lease['key'][:24]} on {engine}")
                    return True, max(0.0, time.time() - t0)
                entry = next((q for q in _queue if q['key'] == key), None)
                if entry is None:
                    entry = {'key': key, 'client': client_ip(self.client_address[0]), 'first': time.time()}
                    if pass_through:
                        job = current_job()
                        remaining = job_remaining_s(job) if job is not None else 0.0
                        job_id = job.get('id', 'unknown') if job is not None else 'unknown'
                        entry.update(pass_through=True, job_id=job_id,
                                     pass_deadline=time.time() + remaining + 60)
                    queue_add(entry)
                    # Joining can itself free the lease (the holder's turn already ended, or it sits idle): the
                    # check above ran before this entry existed. Without this a newcomer slept one full keepalive
                    # tick (15 s) behind a holder that was already done (7 Dec 2026, measured live).
                    lease_update(time.time(), locked=True)
                    if _lease['key'] == key:
                        continue  # granted on joining: the holder branch takes it on the next pass
                entry.pop('expire', None)  # a retry inside QUEUE_HOLD_S: the place is kept, the ghost clock stops
                if not streaming and not pass_through and time.time() - t0 >= QUEUE_HOLD_S:
                    entry['expire'] = time.time() + QUEUE_HOLD_S
                    return False, time.time() - t0  # the caller records the wait; the place is kept for QUEUE_HOLD_S
                pos = 1 + next((i for i, q in enumerate(_queue) if q['key'] == key), 0)
            # lock released: any socket I/O for this tick happens here (a blocked client never holds the lease lock)
            # Probe the connection first (both modes): a closed client does not always show up in a write -
            # the kernel keeps accepting data over a half-closed connection - but a zero-wait read sees the EOF
            # (b'') or the reset. The request body is already consumed, so live bytes mean a misbehaving client;
            # either way the waiter left the line, and its entry goes with it (a non-streaming abandonment would
            # otherwise sit in the queue for a full QUEUE_HOLD_S).
            prev_timeout = self.connection.gettimeout()
            self.connection.settimeout(0)
            try:
                probe = self.connection.recv(1)
                gone = True  # a successful zero-wait read is either b'' (EOF from a clean shutdown)
                # or live bytes (a misbehaving client): either way the waiter left the line; only the
                # EAGAIN-style excepts below mean the connection is still open and quiet.
            except (BlockingIOError, socket.timeout):
                gone = False  # open connection, no data: the normal parked case
            except OSError:
                gone = True  # reset/broken pipe: the peer is gone
            finally:
                # The socket MUST be blocking again: a granted queued request streams its whole reply over it,
                # and on a non-blocking socket sendall raises BlockingIOError as soon as the client's receive
                # buffer fills - a slow reader would kill the reply mid-stream.
                self.connection.settimeout(prev_timeout)
            if gone:
                with _lease_cv:
                    dead = next((q for q in _queue if q['key'] == key), None)
                    if dead is not None:
                        _queue.remove(dead)
                    _lease_cv.notify_all()
                log(f'queue: {key[:24]} ({client_ip(self.client_address[0])}) left the line while queued; entry dropped')
                return False, None
            if streaming:
                try:
                    if first_tick and not getattr(self, '_sse_committed', False):
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.send_header('Cache-Control', 'no-store')
                        self.end_headers()
                        self._sse_committed = True
                    elif not first_tick:
                        self.wfile.write((': queued, position %d\n\n' % pos).encode())
                        self.wfile.flush()
                except OSError:
                    with _lease_cv:  # the write itself failed: the same drop-and-leave-the-line handling
                        dead = next((q for q in _queue if q['key'] == key), None)
                        if dead is not None:
                            _queue.remove(dead)
                        _lease_cv.notify_all()
                    log(f'queue: {key[:24]} ({client_ip(self.client_address[0])}) left the line while queued; entry dropped')
                    return False, None
            first_tick = False
            with _lease_cv:
                if _lease['key'] == key or not _lease['key']:
                    continue  # the grant landed while this tick was doing socket I/O: do not sleep through it
                if side_rider(key, client_ip(self.client_address[0]), engine):
                    _lease_cv.wait(RIDER_POLL_S)  # watching for a gap between the holder's requests
                else:
                    _lease_cv.wait(min(QUEUE_KEEPALIVE_S, JOB_POLL_S) if pass_through else QUEUE_KEEPALIVE_S)

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, engine, upstream):
        self.engine, self.upstream = engine, upstream
        self.ports = {**LLAMA, **BASALT}  # the unified port's upstream per engine (tests point these at a fake PC)
        super().__init__(address, Handler)


def main():
    ai_history.initialize()
    servers = [Server(('0.0.0.0', port), engine, (PC, port)) for port, engine in PORTS.items()]
    servers.append(Server(('0.0.0.0', UNIFIED_PORT), 'auto', (PC, 0)))
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    log('gpu broker on ' + ', '.join(f':{p} -> {PC}:{p} ({e})' for p, e in PORTS.items())
        + f', :{UNIFIED_PORT} (any model, routed by name)')
    servers[0].serve_forever()


if __name__ == '__main__':
    sys.exit(main())
