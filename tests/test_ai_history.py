import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import ai_history as h

T = {'prompt_n': 2857, 'cache_n': 0, 'prompt_per_second': 209.9, 'predicted_n': 165, 'predicted_per_second': 52.2,
     'draft_n': 132, 'draft_n_accepted': 97}


class AiHistoryTests(unittest.TestCase):
    def test_timings_from_json_body_and_sse_stream(self):
        body = json.dumps({'choices': [{'message': {'content': 'hi'}}], 'timings': T}).encode()
        self.assertEqual(h.timings(body)['prompt_tps'], 209.9)
        sse = b''.join(b'data: ' + json.dumps(c).encode() + b'\n\n' for c in
                       [{'choices': [{'delta': {'content': 'a'}}]}, {'choices': [{'delta': {}}], 'timings': T}, {'choices': [], 'usage': {'prompt_tokens': 1}}])
        t = h.timings(sse + b'data: [DONE]\n\n')
        self.assertEqual((t['gen_n'], t['gen_tps'], t['draft_ok']), (165, 52.2, 97))

    def test_usage_fallback_truncated_and_garbage(self):
        self.assertEqual(h.timings(b'data: {"usage": {"prompt_tokens": 12, "completion_tokens": 3}}\n'), {'prompt_n': 12, 'gen_n': 3})
        self.assertEqual(h.timings(b'ens": 3}}\n\ndata: [DONE]'), {})
        self.assertEqual(h.timings(b''), {})
        self.assertEqual(h.timings(b'{"timings": {"prompt_per_second": -1, "predicted_n": true}}'), dict(prompt_n=None, cache_n=None, prompt_tps=None, gen_n=None, gen_tps=None, draft_n=None, draft_ok=None))

    def test_model_name(self):
        self.assertEqual(h.model_of(b'{"model": "qwen3.8-27b", "messages": []}'), 'qwen3.8-27b')
        self.assertIsNone(h.model_of(b'not json')); self.assertIsNone(h.model_of(b'{"model": 5}'))

    def test_sessions_group_by_model_and_gap(self):
        mk = lambda ts, model, ok=1, swap=None, prompt_n=100: dict(ts=ts, engine='kvllama', model=model, ok=ok, status=200 if ok else 500,
                                                                   swap=swap, swap_s=4.0 if swap else None, wall_s=2.0, prompt_n=prompt_n, gen_tps=40.0)
        rows = [mk(0, 'a'), mk(300, 'a', swap='unload-llama', prompt_n=41000), mk(800, 'a', ok=0),   # one session: gaps 300, 500
                mk(1500, 'a'),                                                                   # gap 700 > 600: new session
                mk(1600, 'b'), mk(1700, 'a', swap='loop')]                                       # model change: new sessions
        s = h.sessions_of(rows)
        self.assertEqual([(g['model'], g['requests']) for g in s], [('a', 1), ('b', 1), ('a', 1), ('a', 3)])
        first = s[-1]
        self.assertEqual((first['failed'], first['swaps'], first['prompt_max'], first['start'], first['end']), (1, 1, 41000, 0, 800))
        self.assertEqual([r['ts'] for r in first['items']], [800, 300, 0])  # newest first
        self.assertEqual((s[0]['loops'], s[0]['swaps']), (1, 0))
        self.assertEqual(len(h.sessions_of([mk(i * 10, 'a') for i in range(100)], items=5)[0]['items']), 5)
        # Default payload caps: at most 12 sessions, at most 15 items per session (totals still count all requests).
        self.assertEqual((h.SESSIONS_MAX, h.SESSION_ITEMS), (12, 15))
        many_sessions = h.sessions_of([mk(i * 1000, f'm{i}') for i in range(20)])
        self.assertEqual(len(many_sessions), 12)
        self.assertEqual(many_sessions[0]['model'], 'm19')
        big_session = h.sessions_of([mk(i * 10, 'a') for i in range(30)])[0]
        self.assertEqual((big_session['requests'], len(big_session['items'])), (30, 15))

    def test_summary_medians_swaps_and_short_prompts(self):
        with tempfile.TemporaryDirectory() as folder:
            connect = lambda: sqlite3.connect(Path(folder) / 'm.db')
            h.initialize(connect)
            now = 1_800_000_000
            rows = [dict(ts=now - 60, engine='basalt', model='qwen3.8-flash-basalt', ok=1, status=200, swap='unload-kvllama+load-basalt', swap_s=40.0, ttfb_s=14.0, wall_s=20,
                         prompt_n=2857, prompt_tps=210.0, gen_n=165, gen_tps=60.0, draft_n=100, draft_ok=80),
                    dict(ts=now - 30, engine='basalt', model='qwen3.8-flash-basalt', ok=1, status=200, ttfb_s=1.0, wall_s=3, prompt_n=40, prompt_tps=30.0, gen_n=50, gen_tps=90.0, draft_n=50, draft_ok=40),
                    dict(ts=now - 20, engine='llama', model='qwen3.8-27b', ok=0, status=503, swap='game', wall_s=0.1),
                    dict(ts=now - 10 * 86400, engine='llama', model='old', ok=1, status=200, gen_tps=50.0)]
            for r in rows:
                h.record(r, connect, now)
            s = h.snapshot(connect, now)
            st = s['engines']['basalt']
            self.assertEqual((st['requests'], st['failed'], st['swaps'], st['swap_s']), (2, 0, 1, 40.0))
            self.assertEqual(st['gen_tps'], 75.0); self.assertEqual(st['prompt_tps'], 210.0)  # the 40-token prompt is left out
            self.assertEqual(st['draft_pct'], 80.0)
            self.assertEqual(s['engines']['llama']['failed'], 1)  # the 10-day-old row is outside the 7-day summary
            self.assertNotIn('recent', s)
            self.assertEqual(s['sessions'][0]['model'], 'qwen3.8-27b')
            later = now + h.RETENTION + 86400
            h.record(dict(ts=later, engine='llama', ok=1), connect, later)  # retention prunes the old rows
            self.assertEqual(connect().execute('SELECT COUNT(*) FROM ai_requests').fetchone()[0], 1)

    def test_engine_models_lists_every_served_id(self):
        # Spec 2 (part C2): one engine (basalt) serves two models, so the 7-day summary keeps every id it served.
        # The page tells a row apart by id, and the week card uses the list for its "includes Flash IQ3" note.
        with tempfile.TemporaryDirectory() as folder:
            connect = lambda: sqlite3.connect(Path(folder) / 'm.db')
            h.initialize(connect)
            now = 1_800_000_000
            for ts, model in ((now - 60, 'qwen3.8-flash-smart-basalt'), (now - 30, 'qwen3.8-flash-basalt'),
                              (now - 20, 'qwen3.8-flash-smart-basalt')):
                h.record(dict(ts=ts, engine='basalt', model=model, ok=1, status=200, prompt_n=900, prompt_tps=300.0,
                               gen_n=200, gen_tps=36.0), connect, now)
            h.record(dict(ts=now - 10, engine='basalt', ok=1, status=502), connect, now)  # a row with no model
            st = h.snapshot(connect, now)['engines']['basalt']
            self.assertEqual(sorted(st['models']), ['qwen3.8-flash-basalt', 'qwen3.8-flash-smart-basalt'])
            self.assertNotIn('', st['models'])

    def test_snapshot_trims_daily_history_since_and_item_fields(self):
        # Spec 1, Part D: the page shows neither the daily series nor history_since, and each request row
        # carries only the fields AiHistoryPanel renders. The DB keeps every column; only the payload shrinks.
        with tempfile.TemporaryDirectory() as folder:
            connect = lambda: sqlite3.connect(Path(folder) / 'm.db')
            h.initialize(connect)
            now = 1_800_000_000
            h.record(dict(ts=now - 60, engine='basalt', model='qwen3.8-flash-basalt', ok=1, status=200, swap='unload-kvllama+load-basalt',
                          swap_s=40.0, ttfb_s=14.0, wall_s=20, prompt_n=2857, cache_n=0, prompt_tps=210.0, gen_n=165,
                          gen_tps=60.0, draft_n=100, draft_ok=80, client='192.168.0.21', queued_s=3.5), connect, now)
            s = h.snapshot(connect, now)
            self.assertNotIn('daily', s)
            self.assertNotIn('history_since', s)
            self.assertEqual(set(s), {'sessions', 'engines', 'min_prompt'})
            item = s['sessions'][0]['items'][0]
            self.assertEqual(set(item), set(h.ITEM_KEYS))
            self.assertEqual((item['ts'], item['swap_s'], item['prompt_tps']), (now - 60, 40.0, 210.0))
            for gone in ('engine', 'model', 'cache_n', 'draft_n', 'draft_ok', 'client', 'queued_s', 'ttfb_s'):
                self.assertNotIn(gone, item)
            # The engine summary still uses the full columns it needs (drafts, ttfb).
            self.assertEqual((s['engines']['basalt']['draft_pct'], s['engines']['basalt']['ttfb_s']), (80.0, 14.0))


    def test_recent_is_the_last_hours_newest_first_and_one_model(self):
        """The Engine monitor's request list (21 Nov 2026 fix: it returned rows OLDER than the window, oldest first)."""
        with tempfile.TemporaryDirectory() as folder:
            connect = lambda: sqlite3.connect(Path(folder) / 'm.db')
            h.initialize(connect)
            now = __import__('time').time()
            for ts, model in ((now - 3 * 86400, 'a'), (now - 300, 'a'), (now - 200, 'b'), (now - 100, 'a')):
                h.record(dict(ts=ts, engine='llama', model=model, ok=1), connect, now)
            self.assertEqual([r['ts'] for r in h.recent(hours=24, connect=connect)], [now - 100, now - 200, now - 300])
            self.assertEqual([r['ts'] for r in h.recent(hours=24, model='a', connect=connect)], [now - 100, now - 300])
            self.assertEqual(len(h.recent(limit=1, hours=24, connect=connect)), 1)


if __name__ == '__main__':
    unittest.main()
