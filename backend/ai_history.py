"""Local AI request history: what each generation request through the GPU broker cost (model swap, wait for the first
output, prompt reading and writing speed). gpu_broker.py writes one row per request; the dashboard reads a summary
for the Local AI page. Speeds come from the engines' own `timings`; nothing is estimated. Kept 90 days."""
import json
import os
import sqlite3
import statistics
import time

DB = os.environ.get('HOMELAB_METRICS_DB', '/var/lib/homelab-dashboard/metrics.sqlite3')
RETENTION = 90 * 86400
TAIL = 256 * 1024  # bytes of each response kept to find the final timings
COLS = ('ts', 'engine', 'model', 'ok', 'status', 'swap', 'swap_s', 'ttfb_s', 'wall_s',
        'prompt_n', 'cache_n', 'prompt_tps', 'gen_n', 'gen_tps', 'draft_n', 'draft_ok',
        'client', 'queued_s')  # client IP + s spent queued behind the GPU lease (14 Nov 2026 session queue)
MIN_PROMPT = 500  # prompt speed is only meaningful for prompts at least this long


def connect(path=None):
    db = sqlite3.connect(path or DB, timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    return db


def initialize(connect=connect):
    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS ai_requests (ts REAL, engine TEXT, model TEXT, ok INTEGER, status INTEGER, '
                   'swap TEXT, swap_s REAL, ttfb_s REAL, wall_s REAL, prompt_n INTEGER, cache_n INTEGER, prompt_tps REAL, '
                   'gen_n INTEGER, gen_tps REAL, draft_n INTEGER, draft_ok INTEGER, client TEXT, queued_s REAL)')
        have = {r[1] for r in db.execute('PRAGMA table_info(ai_requests)')}  # old databases (written before the
        for col, typ in (('client', 'TEXT'), ('queued_s', 'REAL')):          # session queue) gain both columns in place
            if col not in have:
                db.execute(f'ALTER TABLE ai_requests ADD COLUMN {col} {typ}')
        db.execute('CREATE INDEX IF NOT EXISTS ai_requests_ts ON ai_requests(ts)')


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v >= 0 else None


def model_of(body):
    try:
        m = json.loads(body).get('model')
        return m[:80] if isinstance(m, str) else None
    except Exception:
        return None


def timings(tail):
    """Speeds from the end of a response: a plain JSON body, or the last SSE `data:` chunk that carries `timings`
    (llama-server and the Basalt servers both send them), falling back to OpenAI-style `usage` token counts."""
    text = (tail or b'').decode('utf-8', 'replace')
    found = []
    if text.strip().startswith('{'):
        found.append(text.strip())
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith('data:') and line[5:].strip().startswith('{'):
            found.append(line[5:].strip())
    usage = None
    for raw in found:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        t = obj.get('timings')
        if isinstance(t, dict):
            return dict(prompt_n=number(t.get('prompt_n')), cache_n=number(t.get('cache_n')), prompt_tps=number(t.get('prompt_per_second')),
                        gen_n=number(t.get('predicted_n')), gen_tps=number(t.get('predicted_per_second')),
                        draft_n=number(t.get('draft_n')), draft_ok=number(t.get('draft_n_accepted')))
        if usage is None and isinstance(obj.get('usage'), dict):
            usage = obj['usage']
    if usage:
        return dict(prompt_n=number(usage.get('prompt_tokens')), gen_n=number(usage.get('completion_tokens')))
    return {}


def record(row, connect=connect, now=None):
    now = now or time.time()
    with connect() as db:
        db.execute(f'INSERT INTO ai_requests ({",".join(COLS)}) VALUES ({",".join("?" for _ in COLS)})', [row.get(c) for c in COLS])
        db.execute('DELETE FROM ai_requests WHERE ts<?', (now - RETENTION,))


def median(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 2) if xs else None


def recent(limit=12, hours=24, model=None, connect=connect):
    """The newest recorded requests of the last `hours`, NEWEST FIRST (Basalt's own request list order), optionally
    one model's only, as the Engine monitor's request list for an engine that has no request list of its own
    (21 Nov 2026). Reads the dashboard's own log only: nothing is asked of an engine, the broker or the gaming PC.
    Fixed 21 Nov 2026: it read `ts<?` (rows OLDER than the window) oldest first, mixing every engine's requests."""
    limit = max(1, min(int(limit), 100))
    where, args = 'ts>?', [time.time() - hours * 3600]
    if model:
        where += ' AND model=?'; args.append(model)
    with connect() as db:
        rows = db.execute(f'SELECT {",".join(COLS)} FROM ai_requests WHERE {where} ORDER BY ts DESC LIMIT ?',
                          (*args, limit)).fetchall()
    return [dict(zip(COLS, r)) for r in rows]


SESSION_GAP = 600       # requests to one model with no gap longer than this form one session (Ryan, 18 Nov 2026)
SESSION_ITEMS = 15      # newest requests kept per session in the snapshot (the session's totals count all of them)
SESSIONS_MAX = 12       # sessions sent to the page (newest first); it shows 8 and pages through the rest
# Per-item fields AiHistoryPanel actually reads (19 Nov 2026 payload trim): everything else the panel
# cannot show is dropped from the snapshot. The database keeps all columns; only the page payload shrinks.
ITEM_KEYS = ('ts', 'ok', 'status', 'swap', 'swap_s', 'wall_s', 'prompt_n', 'prompt_tps', 'gen_n', 'gen_tps')


def sessions_of(rows, gap=SESSION_GAP, items=SESSION_ITEMS, limit=SESSIONS_MAX):
    """Group requests (oldest first) into sessions: same model, no gap longer than `gap` seconds. Newest first."""
    groups = []
    for r in rows:
        g = groups[-1] if groups else None
        if g and g['model'] == r['model'] and r['ts'] - g['end'] <= gap:
            g['rows'].append(r); g['end'] = r['ts']
        else:
            groups.append(dict(model=r['model'], engine=r['engine'], start=r['ts'], end=r['ts'], rows=[r]))
    out = []
    for g in reversed(groups[-limit:]):
        rs, ok = g['rows'], [r for r in g['rows'] if r['ok']]
        reads = [r['prompt_n'] for r in ok if r['prompt_n']]
        out.append(dict(model=g['model'], engine=g['engine'], start=g['start'], end=g['end'], requests=len(rs),
                        failed=len(rs) - len(ok), gen_tps=median(r['gen_tps'] for r in ok),
                        prompt_max=max(reads) if reads else None, swaps=sum(1 for r in rs if r['swap'] and r['swap'] != 'loop'),
                        loops=sum(1 for r in rs if r['swap'] == 'loop'), wall_s=round(sum(r['wall_s'] or 0 for r in rs), 1),
                        items=[{k: r.get(k) for k in ITEM_KEYS} for r in reversed(rs[-items:])]))
    return out


def snapshot(connect=connect, now=None):
    # Trimmed on 19 Nov 2026 (Spec 1, Part D): no `daily` series and no `history_since` (the page shows neither),
    # and per-request items carry only the fields AiHistoryPanel renders. `engines` keeps the 7-day summary.
    now = now or time.time()
    with connect() as db:
        rows = [dict(zip(COLS, r)) for r in db.execute(f'SELECT {",".join(COLS)} FROM ai_requests WHERE ts>=? ORDER BY ts', (now - 14 * 86400,))]
    week = [r for r in rows if r['ts'] >= now - 7 * 86400]
    engines = {}
    for e in sorted({r['engine'] for r in week}):
        rs = [r for r in week if r['engine'] == e]
        ok = [r for r in rs if r['ok']]
        swaps = [r['swap_s'] for r in rs if r['swap']]
        drafts = [r for r in ok if r['draft_n']]
        # `models` is the distinct model ids behind the engine this week. The basalt engine served the retired
        # IQ3 id before 30 Nov 2026 and Flash Smart after it, and the card has to say which it mixed (spec C3).
        engines[e] = dict(requests=len(rs), failed=len(rs) - len(ok), models=sorted({r['model'] for r in rs if r['model']}), gen_tps=median(r['gen_tps'] for r in ok),
                          prompt_tps=median(r['prompt_tps'] for r in ok if (r['prompt_n'] or 0) >= MIN_PROMPT),
                          ttfb_s=median(r['ttfb_s'] for r in ok), swaps=len(swaps), swap_s=median(swaps),
                          draft_pct=round(100 * sum(r['draft_ok'] or 0 for r in drafts) / sum(r['draft_n'] for r in drafts), 1) if drafts else None)
    return dict(sessions=sessions_of([r for r in rows if r['ts'] >= now - 86400 * 2]), engines=engines, min_prompt=MIN_PROMPT)
