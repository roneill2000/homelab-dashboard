#!/usr/bin/env python3
"""Weekly Basalt trial summary: what the GPU broker's request history says about the trial models.

Read-only. Opens the dashboard's metrics database (path and column list in backend/ai_history.py; the live
file is /var/lib/homelab-dashboard/metrics.sqlite3 on LXC 104) with sqlite mode=ro and prints one line per
model for the last N days (default 7): requests, median and p10 decode tok/s, median prompt-read time,
409 and 5xx counts, and turns that ended at the 8192 output cap. No network, no writes. Run it against a
COPY of the database, never the live file: the broker keeps writing it (WAL) while this runs.

    python3 scripts/basalt-week.py [--days 7] [path-to-copy]
"""
import argparse
import datetime
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'backend'))
import ai_history  # the database path (DB), the column list (COLS) and median() in one place

# Model alias -> label, exactly as the clients name them in the request body. qwen3.8-27b runs under two
# engines (kvllama and llama); both rows count.
MODELS = (('qwen3.8-flash-smart-basalt', 'Flash Smart'),
          ('qwen3.8-flash-basalt', 'Flash IQ3 (retired 30 Nov 2026)'),
          ('qwen3.8-27b', 'Qwen 27B'))
CAP_N = 8190  # output tokens at the 8192 cap (gen_n = predicted_n from the engine's timings/usage)


def connect(path):
    """Read-only: this summary must never block the broker's writer or touch the data."""
    return sqlite3.connect(f'file:{path}?mode=ro', uri=True)


def percentile(xs, pct):
    """Linear interpolation between order statistics; [] -> None."""
    xs = sorted(xs)
    if not xs:
        return None
    if len(xs) == 1:
        return round(xs[0], 2)
    k = (len(xs) - 1) * pct / 100.0
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def summarize(db, models=MODELS, days=7, now=None):
    """One summary dict per model over the last `days` days."""
    now = now or time.time()
    since = now - days * 86400
    out = []
    for model, label in models:
        rs = [dict(zip(ai_history.COLS, r)) for r in db.execute(
            f'SELECT {",".join(ai_history.COLS)} FROM ai_requests WHERE model=? AND ts>=? ORDER BY ts', (model, since))]
        ok = [r for r in rs if r['ok']]
        decode = [r['gen_tps'] for r in ok if r['gen_tps'] is not None]
        # Prompt read in seconds, from the engine's own timings (prompt_n / prompt_tps). ttfb_s is not it:
        # the Basalt servers send their first stream chunk before the prompt is read, so ttfb_s there
        # is connection time (~0.03 s median), not reading.
        reads = [r['prompt_n'] / r['prompt_tps'] for r in ok if r['prompt_n'] and r['prompt_tps']]
        out.append({'model': model, 'label': label, 'requests': len(rs),
                    'decode_med': ai_history.median(decode), 'decode_p10': percentile(decode, 10),
                    'read_med': ai_history.median(reads),
                    'e409': sum(1 for r in rs if r['status'] == 409),
                    'e5xx': sum(1 for r in rs if isinstance(r['status'], int) and 500 <= r['status'] < 600),
                    'capped': sum(1 for r in ok if (r['gen_n'] or 0) >= CAP_N)})
    return out


def render(week, days, now=None):
    """The plain table."""
    now = now or time.time()
    plural = 's' if days != 1 else ''
    lines = [f'Basalt trial, last {days} day{plural} '
             f'({datetime.date.fromtimestamp(now - days * 86400)} .. {datetime.date.fromtimestamp(now)})', '',
             f'{"model":26} {"requests":>8} {"decode med":>10} {"decode p10":>10} '
             f'{"prompt read med s":>17} {"409":>4} {"5xx":>4} {"at 8192 cap":>11}']
    for r in week:
        num = lambda v, fmt='%.1f': fmt % v if v is not None else '-'
        lines.append(f"{r['model']:26} {r['requests']:>8} {num(r['decode_med']):>10} {num(r['decode_p10']):>10} "
                     f"{num(r['read_med']):>17} {r['e409']:>4} {r['e5xx']:>4} {r['capped']:>11}")
    lines += ['', 'decode = gen_tps tok/s; prompt read = prompt_n / prompt_tps (engine-reported timings); both '
                 'over ok requests; 409/5xx over all requests; at 8192 cap = ok requests with gen_n >= 8190.']
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('path', nargs='?', default=ai_history.DB,
                    help=f'database to read (default {ai_history.DB}); pass a copy, not the live file')
    ap.add_argument('--days', type=int, default=7)
    args = ap.parse_args(argv)
    if args.days < 1:
        ap.error('--days must be at least 1')
    db = connect(args.path)
    try:
        print(render(summarize(db, days=args.days), args.days))
    finally:
        db.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
