"""Real-world Local AI usage per engine, from Basalt's own cumulative counters.

Each Basalt server (Flash :8090, Inkling :8093, Qwen4 :8095) keeps a `totals` block in its GET /metrics JSON: the
requests since the server started, prompt tokens, reused (prompt-cache-hit) tokens, newly written tokens and the
milliseconds spent reading prompts and decoding. This module reads that block gently - at most once per engine per
TELEMETRY_INTERVAL seconds, and only while the gaming PC is awake - stores a snapshot in the dashboard's own
metrics.sqlite3, and answers from the database alone afterwards, so no page load ever touches the PC. A sleeping PC
costs nothing: the last snapshot stays, labelled with its own age, and the page says so.

Nothing here asks an engine to do work: a `totals` read is the same status read ai_monitor already makes for the
live speed, on a 5-minute cadence instead of a 2-second one. Kept 14 days, enough for a 7-day delta."""
import json
import os
import sqlite3
import time
import urllib.request

DB = os.environ.get('HOMELAB_METRICS_DB', '/var/lib/homelab-dashboard/metrics.sqlite3')
RETENTION = 14 * 86400
TELEMETRY_INTERVAL = 300.0        # seconds between reads of one engine's /metrics
FETCH_TIMEOUT = 3.0               # a sleeping PC must not hold the collector loop longer than this
LIMIT = 262145                    # bytes; a metrics page larger than this is not ours
# engine id (the one ai_requests and the Engine monitor use) -> Basalt port, page key.
ENGINES = (('basalt', 8090, 'flash'), ('inkbasalt', 8093, 'ink'), ('q4basalt', 8095, 'qwen4'), ('nemobasalt', 8096, 'nemo'))
COLS = ('ts', 'engine', 'model', 'since', 'requests', 'prompt', 'reused', 'written', 'prompt_ms', 'decode_ms')
STALE_AFTER = TELEMETRY_INTERVAL * 3   # a snapshot older than this has no live engine behind it


def connect(path=None):
    db = sqlite3.connect(path or DB, timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    return db


def initialize(connect=connect):
    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS ai_telemetry (ts REAL, engine TEXT, model TEXT, since REAL, '
                   'requests INTEGER, prompt INTEGER, reused INTEGER, written INTEGER, prompt_ms REAL, decode_ms REAL)')
        db.execute('CREATE INDEX IF NOT EXISTS ai_telemetry_engine_ts ON ai_telemetry(engine, ts)')


def number(v):
    """A usable counter value: a number at or above zero, nothing else (bools, strings, NaN and negatives are noise)."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v >= 0 else None


def parse_totals(payload):
    """One /metrics JSON body -> its `totals` block as sanitized counters, or None when the block is missing or
    empty. `since` is Basalt's own start timestamp for these counters: the baseline a restart resets them to."""
    totals = (payload or {}).get('totals')
    if not isinstance(totals, dict):
        return None
    out = {k: number(totals.get(k)) for k in ('since', 'requests', 'prompt', 'reused', 'written', 'prompt_ms', 'decode_ms')}
    if out['requests'] is None:
        return None
    model = ((payload or {}).get('engine') or {}).get('model')
    return dict(out, model=model[:80] if isinstance(model, str) else None)


def derived(t):
    """The figures the card shows, from raw counters. Every division guards its denominator: an engine that has
    served nothing (prompt 0, decode_ms 0) yields None figures, never a ZeroDivisionError or a fake 0%. The reading
    speed counts only newly-read tokens: a cache hit is not read again, so Basalt's `prompt_ms` covers
    prompt - reused alone."""
    prompt, reused, written = t.get('prompt') or 0, t.get('reused') or 0, t.get('written') or 0
    prompt_ms, decode_ms = t.get('prompt_ms') or 0, t.get('decode_ms') or 0
    fresh = max(0, prompt - reused)
    return dict(
        requests=int(t.get('requests') or 0), prompt=prompt, reused=reused, written=written,
        hit_pct=round(100.0 * reused / prompt, 1) if prompt > 0 else None,
        decode_tps=round(written / (decode_ms / 1000.0), 1) if decode_ms > 0 and written > 0 else None,
        prefill_tps=round(fresh / (prompt_ms / 1000.0), 1) if prompt_ms > 0 and fresh > 0 else None,
    )


def record(row, connect=connect, now=None):
    """Store one snapshot, unless it repeats the previous one for the engine (an idle engine would otherwise add
    an identical row every interval). `since` changes on a restart, so a repeated counter after a restart still
    records: the reset itself must stay visible in the history."""
    now = now or time.time()
    with connect() as db:
        last = db.execute('SELECT model, since, requests, prompt, written FROM ai_telemetry WHERE engine=? ORDER BY ts DESC LIMIT 1',
                          (row['engine'],)).fetchone()
        if last and all(last[i] == row.get(c) for i, c in enumerate(('model', 'since', 'requests', 'prompt', 'written'))):
            return False
        db.execute(f'INSERT INTO ai_telemetry ({",".join(COLS)}) VALUES ({",".join("?" for _ in COLS)})',
                   [now if c == 'ts' else row.get(c) for c in COLS])
        db.execute('DELETE FROM ai_telemetry WHERE ts<?', (now - RETENTION,))
        return True


def fetch_json(url, timeout=FETCH_TIMEOUT, limit=LIMIT):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('metrics page exceeds limit')
    return json.loads(raw.decode('utf-8', 'replace'))


_status = {}   # engine id -> {'error': str|None, 'at': float}: the last attempt, for the card's quiet labels


def collect(now=None, connect=connect, opener=None, awake=None):
    """One pass of the gentle poller, called from the dashboard's background collector loop. Reads at most one page
    per engine per TELEMETRY_INTERVAL, and no page at all when the PC is known to be asleep (`awake` False): a
    sleeping PC then costs nothing and the last snapshot simply ages. Fetch failures are kept silently in `_status`;
    the caller (the collector loop) never sees an exception."""
    now = now or time.time()
    read = opener or fetch_json
    for engine, port, _key in ENGINES:
        last_try = _status.setdefault(engine, {'error': None, 'at': 0.0}).get('at', 0.0)
        if now - last_try < TELEMETRY_INTERVAL:
            continue
        _status[engine]['at'] = now
        if awake is False:
            continue
        try:
            totals = parse_totals(read(f'http://192.168.0.12:{port}/metrics'))
            if totals is None:
                _status[engine]['error'] = 'no totals block'
                continue
            record(dict(totals, engine=engine), connect, now)
            _status[engine]['error'] = None
        except Exception as exc:
            _status[engine]['error'] = str(exc)[:120]


def delta(rows, start):
    """What the counters gained inside the window, as `derived` figures. `rows` are one engine's snapshots inside
    the window, oldest first; `start` is the window's first second. Basalt's `since` is the epoch its counters began:
    an engine that (re)started inside the window counted everything inside it, so its whole current total is the
    delta. When the oldest row belongs to an earlier start, the baseline is the oldest snapshot of the CURRENT start;
    a window with no current-start rows gives no delta at all."""
    if not rows:
        return None
    last, first = rows[-1], rows[0]
    if (last.get('since') or 0) >= start:
        return derived(last)
    if len(rows) < 2:
        return None   # a single snapshot of an earlier start: the window's gain has no baseline to measure from
    if first.get('since') != last.get('since'):
        same = [r for r in rows if r.get('since') == last.get('since')]
        if not same:
            return None
        first = same[0]
    gained = {k: max(0, (last.get(k) or 0) - (first.get(k) or 0))
              for k in ('requests', 'prompt', 'reused', 'written', 'prompt_ms', 'decode_ms')}
    return derived(gained)


def _window_rows(engine, hours, connect, now):
    with connect() as db:
        rows = [dict(zip(COLS, r)) for r in db.execute(
            f'SELECT {",".join(COLS)} FROM ai_telemetry WHERE engine=? AND ts>=? ORDER BY ts',
            (engine, now - hours * 3600))]
    return rows


def snapshot(connect=connect, now=None):
    """What the Local AI telemetry card reads, from the database alone: per engine the all-time figures (since the
    engine last started, as Basalt counts them) with their age, plus the 24 h and 7 d gains. An engine with no
    snapshot yet carries `requests: 0` so the card stays quiet about it."""
    now = now or time.time()
    engines = {}
    for engine, _port, key in ENGINES:
        rows = _window_rows(engine, RETENTION / 3600, connect, now)
        if not rows:
            err = (_status.get(engine) or {}).get('error')
            engines[engine] = dict(model=None, at=None, requests=0, error=err)
            continue
        last = rows[-1]
        day = delta(_window_rows(engine, 24, connect, now), now - 24 * 3600)
        week = delta(_window_rows(engine, 168, connect, now), now - 168 * 3600)
        engines[engine] = dict(model=last.get('model'), at=last['ts'], since=last.get('since'),
                               stale=now - last['ts'] > STALE_AFTER, error=(_status.get(engine) or {}).get('error'),
                               key=key, **derived(last), day=day, week=week)
    return engines