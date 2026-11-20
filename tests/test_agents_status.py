"""Agents & pi-queue probe (SPEC 2026-11-19 Part 3): the pure parsers and the degraded status() with every
external call mocked - no pct, no systemctl, no files."""
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('agents_status', Path(__file__).resolve().parent.parent / 'scripts' / 'agents_status.py')
a = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(a)

QUEUE_TEXT = """SVC|active|0
JOB|running|20261119-090000-1|homelab/qwen3.8-flash-next-coder-iq1_m|1763500000|Build the dflash2 spec
JOB|running|20261119-090000-2|homelab/x|1763500100|A job | with | pipes
JOB|pending|20261119-090100-3|homelab/y|1763500200|second
JOB|done|20261118-220000-4|homelab/z|1763400000|yesterday
JOB|failed|20261118-220500-5|homelab/z|1763400300|broken
garbage line without a tag
JOB|done|notanumber|model|nope|bad mtime
"""

UNITS_TEXT = """pi-pocket.service loaded active running Pi Pocket web app for pi agents
paseo.service loaded active running Paseo daemon
pi-queue.service loaded inactive dead pi queue runner
sync-agent-context.timer loaded active waiting Hourly agent context sync
sync-agent-prompts.service loaded inactive dead Copy prompts
agy-coder.service loaded active running agy worker
some-unrelated.service loaded active running not an agent unit
homelab-dashboard.service loaded active running dashboard
"""

CHANGES_TEXT = """2026-11-13 06:00 | oldest entry | LXC 104 | bak
2026-11-14 07:00 | second | where
2026-11-15 08:00 | third | w2
2026-11-16 09:00 | fourth | w3
2026-11-17 10:00 | fifth | w4
2026-11-18 23:06 | newest entry | LXC 116 | bak2
not a change line
2026-11-19 10:00 | a very long what that goes on and on and must be capped | a very long where that also goes on and on and on
"""


class ParseQueueTests(unittest.TestCase):
    def test_parses_states_and_keeps_pipe_names_intact(self):
        q = a.parse_queue(QUEUE_TEXT)
        self.assertEqual(q['service'], 'active')
        self.assertFalse(q['paused'])
        self.assertEqual(len(q['running']), 2)
        self.assertEqual(q['running'][0], dict(id='20261119-090000-1', name='Build the dflash2 spec',
                                               model='homelab/qwen3.8-flash-next-coder-iq1_m', started_at=1763500000))
        self.assertEqual(q['running'][1]['name'], 'A job | with | pipes')  # last field: pipes inside survive
        self.assertEqual([j['id'] for j in q['pending']], ['20261119-090100-3'])
        self.assertEqual(q['done'][0]['finished_at'], 1763400000)
        self.assertEqual(q['failed'][0]['name'], 'broken')
        # malformed JOB line: mtime falls back to 0, nothing crashes
        self.assertEqual(q['done'][1]['finished_at'], 0)

    def test_paused_and_unknown_lines(self):
        q = a.parse_queue('SVC|inactive|1\nwhatever')
        self.assertTrue(q['paused'])
        self.assertEqual(q['service'], 'inactive')
        self.assertEqual(a.parse_queue('') , dict(paused=False, service='unknown', running=[], pending=[], done=[], failed=[]))


class QueueScriptShellTests(unittest.TestCase):
    """Runs the real QUEUE_SCRIPT under sh with a fake systemctl that behaves like the real one for a stopped
    unit (prints "inactive", exits 3). The old "|| echo unknown" fallback printed a second word, which split
    the SVC line and hid both the state and the PAUSED marker (a paused queue read as running/unknown)."""
    def test_inactive_paused_queue_reads_back(self):
        with tempfile.TemporaryDirectory() as d:
            q, b = Path(d) / 'queue', Path(d) / 'bin'
            for sub in ('running', 'pending', 'done', 'failed'):
                (q / sub).mkdir(parents=True)
            (q / 'PAUSED').touch()
            b.mkdir()
            (b / 'systemctl').write_text('#!/bin/sh\necho inactive\nexit 3\n')
            (b / 'systemctl').chmod(0o755)
            script = a.QUEUE_SCRIPT.replace("Q=%s\n" % a.QUEUE_DIR, "Q=%s\n" % q, 1)
            self.assertNotEqual(script, a.QUEUE_SCRIPT)
            out = subprocess.run(['sh', '-c', script], capture_output=True, text=True,
                                 env={'PATH': '%s:/usr/bin:/bin' % b}).stdout
            parsed = a.parse_queue(out)
            self.assertEqual((parsed['service'], parsed['paused']), ('inactive', True))


class ParseUnitsTests(unittest.TestCase):
    def test_only_fleet_units_sorted_and_deduped(self):
        units = a.parse_units(UNITS_TEXT + '\n' + UNITS_TEXT)  # duplicated on purpose
        self.assertEqual([u['unit'] for u in units],
                         ['agy-coder.service', 'paseo.service', 'pi-pocket.service', 'pi-queue.service',
                          'sync-agent-context.timer', 'sync-agent-prompts.service'])
        self.assertEqual(units[0]['active'], 'active')
        self.assertEqual(units[0]['sub'], 'running')
        self.assertEqual(a.parse_units(''), [])


class ParseChangesTests(unittest.TestCase):
    def test_keeps_last_five_sanitised(self):
        out = a.parse_changes(CHANGES_TEXT)
        self.assertEqual(len(out), 5)
        self.assertEqual(out[0]['ts'], '2026-11-15 08:00')  # seven valid lines, newest five kept
        self.assertEqual(out[-1]['ts'], '2026-11-19 10:00')
        self.assertEqual(out[-1]['what'], out[-1]['what'][:a.FIELD_CAP])
        self.assertLessEqual(len(out[-1]['what']), a.FIELD_CAP)
        self.assertLessEqual(len(out[-1]['where']), a.FIELD_CAP)
        self.assertEqual(a.parse_changes(''), [])


class StatusTests(unittest.TestCase):
    def _run(self, queue_rc=0, queue_out=QUEUE_TEXT, local_rc=0, local_out=UNITS_TEXT, changes='x'):
        calls = []
        def fake_pct(command, timeout=12):
            calls.append(command)
            if command == a.QUEUE_SCRIPT:
                return queue_rc, queue_out
            return local_rc, local_out
        def fake_local(args, **kw):
            calls.append(tuple(args))
            return subprocess.CompletedProcess(args, local_rc, stdout=local_out, stderr='')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'changes.md').write_text(changes)
            orig = a.CHANGES_FILE
            a.CHANGES_FILE = Path(d) / 'changes.md'
            try:
                with patch.object(a, '_pct_exec', fake_pct), patch.object(a.subprocess, 'run', fake_local):
                    out = a.status()
            finally:
                a.CHANGES_FILE = orig
        return out, calls

    def test_full_shape(self):
        out, calls = self._run(changes='2026-11-18 23:06 | newest entry | LXC 116 | bak2\n')
        self.assertIsInstance(out['observed_at'], int)
        self.assertEqual(out['queue']['service'], 'active')
        self.assertEqual(len(out['queue']['running']), 2)
        self.assertEqual(out['units'][0]['unit'], 'agy-coder.service')
        self.assertEqual(out['recent_changes'][0]['what'], 'newest entry')
        self.assertEqual(len(calls), 3)  # one pct round-trip for the queue, one for the units, one local systemctl

    def test_dead_container_degrades(self):
        out, _ = self._run(queue_rc=1, queue_out='', changes='')
        self.assertEqual(out['queue']['service'], 'unreachable')
        self.assertEqual(out['queue']['running'], [])
        self.assertEqual(out['recent_changes'], [])

    def test_everything_degrades(self):
        def boom(*a, **kw):
            raise OSError('no pct')
        with tempfile.TemporaryDirectory() as d:
            orig = a.CHANGES_FILE
            a.CHANGES_FILE = Path(d) / 'missing.md'
            try:
                with patch.object(a, '_pct_exec', boom), patch.object(a.subprocess, 'run', boom):
                    out = a.status()
            finally:
                a.CHANGES_FILE = orig
        self.assertEqual(out['queue'], dict(paused=False, service='unreachable', running=[], pending=[], done=[], failed=[]))
        self.assertEqual(out['units'], [])
        self.assertEqual(out['recent_changes'], [])
        json.dumps(out)  # must stay serialisable


if __name__ == '__main__':
    unittest.main()
