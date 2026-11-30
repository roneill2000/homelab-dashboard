import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

import ai_history as h

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('basalt_week', ROOT / 'scripts' / 'basalt-week.py')
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)

NOW = 1_799_900_000  # fixed "now": 20 Nov 2026 local, so the window is deterministic


def row(model, ts=None, ok=1, status=200, prompt_n=1200, prompt_tps=None, gen_tps=None, gen_n=100):
    # prompt read time = prompt_n / prompt_tps: the fixture times come out 2/3/4/6 s for tps 600/400/300/200
    return {'ts': NOW - (ts or 0), 'engine': 'basalt', 'model': model, 'ok': ok, 'status': status,
            'swap': None, 'swap_s': None, 'ttfb_s': None, 'wall_s': 1.0, 'prompt_n': prompt_n, 'cache_n': 0,
            'prompt_tps': prompt_tps, 'gen_n': gen_n, 'gen_tps': gen_tps, 'draft_n': None, 'draft_ok': None,
            'client': '192.168.0.21', 'queued_s': None}


def make_db(tmp, rows):
    path = str(Path(tmp) / 'metrics.sqlite3')
    db = sqlite3.connect(path)
    h.initialize(lambda: sqlite3.connect(path))
    for r in rows:
        db.execute(f'INSERT INTO ai_requests ({",".join(h.COLS)}) VALUES ({",".join("?" for _ in h.COLS)})',
                   [r.get(c) for c in h.COLS])
    db.commit()
    db.close()
    return path


class BasaltWeekTests(unittest.TestCase):
    def fixture(self, tmp):
        rows = [
            # Basalt Flash: decode [70..110], prompt reads [2,3,4,6] s, one 409, one 502, one at the cap
            row('qwen3.8-flash-basalt', ts=86400, gen_tps=100.0, prompt_tps=600.0),
            row('qwen3.8-flash-basalt', ts=82800, gen_tps=80.0, prompt_tps=400.0),
            row('qwen3.8-flash-basalt', ts=79200, gen_tps=90.0),                    # no prompt_tps: not in the median
            row('qwen3.8-flash-basalt', ts=75600, gen_tps=110.0, prompt_tps=200.0),
            row('qwen3.8-flash-basalt', ts=72000, gen_tps=70.0, prompt_tps=300.0),
            row('qwen3.8-flash-basalt', ts=68400, ok=0, status=409),
            row('qwen3.8-flash-basalt', ts=64800, ok=0, status=502),
            row('qwen3.8-flash-basalt', ts=61200, gen_n=8190),                      # at the cap
            row('qwen3.8-flash-basalt', ts=57600, gen_n=8189),                      # one below: not at the cap
            # Flash Smart, the model that replaced IQ3 on 30 Nov 2026 (spec 2, part D)
            row('qwen3.8-flash-smart-basalt', ts=86000, gen_tps=36.0, prompt_tps=370.0),
            # Qwen 27B: the same model under two engines both count; one old row falls outside the window
            row('qwen3.8-27b', ts=46800, gen_tps=50.0, prompt_tps=120.0),
            row('qwen3.8-27b', ts=43200, gen_tps=45.0, prompt_tps=240.0),
            row('qwen3.8-27b', ts=9 * 86400, gen_tps=10.0, prompt_tps=1200.0),
        ]
        return make_db(tmp, rows)

    def test_summary_counts_and_percentiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = b.connect(self.fixture(tmp))
            week = {r['model']: r for r in b.summarize(db, days=7, now=NOW)}
            ba = week['qwen3.8-flash-basalt']
            self.assertEqual(ba['requests'], 9)                 # 8 ok + one 409 + one 502 = 9 rows total
            self.assertEqual((ba['decode_med'], ba['decode_p10']), (90.0, 74.0))  # sorted 70..110: p10 = 70 + 10*0.4
            self.assertEqual(ba['read_med'], 3.5)               # median of 2,3,4,6
            self.assertEqual((ba['e409'], ba['e5xx'], ba['capped']), (1, 1, 1))
            b27 = week['qwen3.8-27b']
            self.assertEqual(b27['requests'], 2, 'both engines of qwen3.8-27b count; the 9-day-old row does not')
            self.assertEqual(b27['decode_med'], 47.5)
            smart = week['qwen3.8-flash-smart-basalt']   # the current Flash model gets its own line
            self.assertEqual((smart['requests'], smart['decode_med']), (1, 36.0))
            labels = {r['model']: r['label'] for r in b.summarize(db, days=7, now=NOW)}
            self.assertEqual(labels['qwen3.8-flash-smart-basalt'], 'Flash Smart')
            self.assertIn('retired', labels['qwen3.8-flash-basalt'], 'the old id stays, labelled retired')
            db.close()

    def test_empty_model_is_all_dashes_and_no_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_db(tmp, [row('gemma-4-26b-a4b', ts=3600, gen_tps=30.0)])
            db = b.connect(path)
            week = {r['model']: r for r in b.summarize(db, days=7, now=NOW)}
            ba = week['qwen3.8-flash-basalt']
            self.assertEqual(ba['requests'], 0)
            self.assertEqual((ba['decode_med'], ba['decode_p10'], ba['read_med']), (None, None, None))
            self.assertEqual((ba['e409'], ba['e5xx'], ba['capped']), (0, 0, 0))
            text = b.render(list(week.values()), 7, now=NOW)
            self.assertIn('qwen3.8-flash-basalt', text)
            self.assertIn('-', text)
            db.close()

    def test_connect_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = b.connect(self.fixture(tmp))
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('INSERT INTO ai_requests (ts) VALUES (1)')
            db.close()

    def test_days_window_and_arg_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = b.connect(self.fixture(tmp))
            week = {r['model']: r for r in b.summarize(db, days=1, now=NOW)}
            self.assertEqual(week['qwen3.8-flash-basalt']['requests'], 9, 'every offset fits a day (boundary included)')
            self.assertEqual(week['qwen3.8-27b']['requests'], 2, 'the 9-day-old row stays out')
            week30 = {r['model']: r for r in b.summarize(db, days=30, now=NOW)}
            self.assertEqual(week30['qwen3.8-27b']['requests'], 3)
            db.close()
        with self.assertRaises(SystemExit):
            b.main(['--days', '0'])

    def test_percentile_interpolates(self):
        self.assertIsNone(b.percentile([], 10))
        self.assertEqual(b.percentile([42.0], 10), 42.0)
        xs = [float(i) for i in range(1, 11)]  # 1..10
        self.assertEqual(b.percentile(xs, 10), 1.9)  # k = 9 * 0.1
        self.assertEqual(b.percentile(xs, 50), 5.5)
        self.assertEqual(b.percentile(xs, 90), 9.1)


if __name__ == '__main__':
    unittest.main()
