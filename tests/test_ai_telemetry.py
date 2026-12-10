"""backend/ai_telemetry.py: Basalt's cumulative `totals` counters on the Local AI page (SPEC 2026-12-10).
Every test works on a temp database and a fake page reader: no test touches the gaming PC or the network."""
import json
import sqlite3
import tempfile
import time
import unittest

import ai_telemetry as t


def metrics(requests=10, prompt=1000, reused=500, written=200, prompt_ms=2000.0, decode_ms=4000.0,
            since=1000.0, model='qwen3.8-flash-smart-basalt'):
    return json.dumps({'engine': {'model': model},
                       'totals': {'since': since, 'requests': requests, 'prompt': prompt, 'reused': reused,
                                  'written': written, 'prompt_ms': prompt_ms, 'decode_ms': decode_ms}}).encode()


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = self.tmp.name + '/m.sqlite3'
        self.connect = lambda: t.connect(self.db)
        t.initialize(self.connect)
        t._status.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def opener(self, payload, calls=None):
        def read(url, **kw):
            if calls is not None:
                calls.append(url)
            if isinstance(payload, Exception):
                raise payload
            return json.loads(payload)
        return read

    def test_parse_totals_sanitizes_and_rejects(self):
        got = t.parse_totals(json.loads(metrics()))
        self.assertEqual((got['requests'], got['prompt'], got['model']), (10, 1000, 'qwen3.8-flash-smart-basalt'))
        self.assertIsNone(t.parse_totals({}))
        self.assertIsNone(t.parse_totals({'totals': {}}))                       # no requests: nothing counted
        self.assertIsNone(t.parse_totals({'totals': {'requests': -3}}))         # negative counter: noise
        self.assertIsNone(t.parse_totals({'totals': {'requests': True}}))       # a bool is not a counter

    def test_derived_guards_every_denominator(self):
        d = t.derived(dict(requests=2, prompt=0, reused=0, written=0, prompt_ms=0, decode_ms=0))
        self.assertEqual((d['hit_pct'], d['decode_tps'], d['prefill_tps']), (None, None, None))   # zero prompts, zero ms
        d = t.derived(dict(requests=1, prompt=1000, reused=250, written=100, prompt_ms=2000.0, decode_ms=5000.0))
        self.assertEqual((d['hit_pct'], d['decode_tps'], d['prefill_tps']), (25.0, 20.0, 375.0))   # reading counts new tokens only

    def test_awake_collect_records_one_row_per_interval(self):
        calls = []
        t.collect(now=1000.0, connect=self.connect, opener=self.opener(metrics(), calls), awake=True)
        self.assertEqual(len(calls), 3)                                         # every engine read once
        t.collect(now=1000.0 + t.TELEMETRY_INTERVAL - 1, connect=self.connect,
                  opener=self.opener(metrics(), calls), awake=True)
        self.assertEqual(len(calls), 3)                                         # inside the interval: no second read
        t.collect(now=1000.0 + t.TELEMETRY_INTERVAL + 1, connect=self.connect,
                  opener=self.opener(metrics(), calls), awake=True)
        self.assertEqual(len(calls), 6)                                         # interval passed: one read each again
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ai_telemetry').fetchone()[0], 3)

    def test_asleep_pc_costs_nothing_and_snapshot_keeps_the_last(self):
        calls = []
        t.collect(now=1000.0, connect=self.connect, opener=self.opener(metrics(), calls), awake=True)
        snap = t.snapshot(self.connect, now=1000.0)['basalt']
        self.assertEqual((snap['requests'], snap['hit_pct'], snap['decode_tps']), (10, 50.0, 50.0))
        self.assertFalse(snap['stale'])
        t.collect(now=5000.0, connect=self.connect, opener=self.opener(metrics(), calls), awake=False)
        self.assertEqual(calls and len(calls), 3)                               # asleep: not one page was read
        snap = t.snapshot(self.connect, now=5000.0)['basalt']
        self.assertEqual(snap['at'], 1000.0)                                    # last known snapshot, aged
        self.assertTrue(snap['stale'])
        self.assertEqual(snap['requests'], 10)

    def test_failed_read_is_kept_silently_and_the_last_snapshot_survives(self):
        t.collect(now=1000.0, connect=self.connect, opener=self.opener(metrics(), calls=[]), awake=True)
        t.collect(now=2000.0, connect=self.connect, opener=self.opener(RuntimeError('asleep'), calls=[]), awake=True)
        self.assertIsNotNone(t._status['basalt']['error'])
        snap = t.snapshot(self.connect, now=2000.0)['basalt']
        self.assertEqual(snap['requests'], 10)                                  # the last good snapshot stays
        t.collect(now=3000.0, connect=self.connect, opener=self.opener(metrics(), calls=[]), awake=True)
        self.assertIsNone(t._status['basalt']['error'])                         # and clears on the next good read

    def test_repeated_totals_do_not_grow_the_table_but_a_restart_does(self):
        t.collect(now=1000.0, connect=self.connect, opener=self.opener(metrics(), calls=[]), awake=True)
        t.collect(now=2000.0, connect=self.connect, opener=self.opener(metrics(), calls=[]), awake=True)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ai_telemetry').fetchone()[0], 3)   # idle: no new rows
        t.collect(now=3000.0, connect=self.connect,
                  opener=self.opener(metrics(requests=1, since=2500.0), calls=[]), awake=True)    # engine restarted
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ai_telemetry WHERE engine=\'basalt\'').fetchone()[0], 2)

    def test_delta_over_the_window_and_across_a_restart(self):
        now = 200000.0
        day = now - 24 * 3600
        mk = lambda **kw: dict(ts=kw.pop('ts'), engine='basalt', model=None, **kw)
        base = dict(since=now - 48 * 3600, requests=100, prompt=10000, reused=5000, written=1000, prompt_ms=10000.0, decode_ms=20000.0)
        grown = dict(base, requests=120, prompt=12000, reused=7000, written=1500, prompt_ms=12000.0, decode_ms=25000.0)
        d = t.delta([mk(ts=day + 60, **base), mk(ts=now - 60, **grown)], day)
        self.assertEqual((d['requests'], d['prompt'], d['hit_pct'], d['decode_tps']), (20, 2000, 100.0, 100.0))
        # A restart inside the window: the counters began again within it, so the whole current total is the delta.
        after = dict(since=now - 3600, requests=5, prompt=500, reused=100, written=50, prompt_ms=500.0, decode_ms=1000.0)
        d = t.delta([mk(ts=day + 60, **base), mk(ts=now - 60, **after)], day)
        self.assertEqual((d['requests'], d['hit_pct']), (5, 20.0))
        # A restart just before the window: the baseline is the first snapshot of the current start.
        just_before = dict(base, since=day - 60)
        d = t.delta([mk(ts=day - 30, **base), mk(ts=day + 60, **just_before), mk(ts=now - 60, **grown)], day)
        self.assertEqual(d['requests'], 20)
        self.assertIsNone(t.delta([], day))
        self.assertIsNone(t.delta([mk(ts=day + 60, **base)], day - 1))   # no row of the current start in the window

    def test_snapshot_day_and_week_and_quiet_engines(self):
        # Only Flash (:8090) answers; Inkling and Qwen4 serve no totals, so they stay quiet.
        def read(url, **kw):
            return json.loads(metrics()) if ':8090' in url else json.dumps({'engine': {}})
        t.collect(now=1000.0, connect=self.connect, opener=read, awake=True)
        t.collect(now=1000.0 + 3600, connect=self.connect,
                  opener=lambda url, **kw: json.loads(metrics(requests=15, prompt=2000, reused=1500, written=300,
                                                              prompt_ms=4000.0, decode_ms=6000.0)) if ':8090' in url else json.dumps({'engine': {}}),
                  awake=True)
        snap = t.snapshot(self.connect, now=1000.0 + 7200)
        b = snap['basalt']
        self.assertEqual((b['requests'], b['hit_pct']), (15, 75.0))             # all-time is the newest snapshot
        self.assertEqual((b['day']['requests'], b['day']['decode_tps']), (15, 50.0))   # engine started inside the window
        self.assertEqual(b['week']['requests'], 15)
        self.assertEqual(snap['inkbasalt']['requests'], 0)                      # quiet: no totals, no row
        self.assertIsNone(snap['inkbasalt']['model'])


if __name__ == '__main__':
    unittest.main()