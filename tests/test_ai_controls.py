"""Local AI controls (SPEC 2026-11-19): the pause state file, unload_all_engines, the broker's pause gate and
lease-snapshot fields, and the two dashboard action routes. Every external call is mocked."""
import contextlib
import http.server
import io
import json
import tempfile
import unittest
import urllib.error
from http import client
from pathlib import Path
from unittest.mock import patch

import ai_monitor
import gpu_broker as g
import qwen_proxy
import update_proxy as proxy
from test_gpu_broker_queue import StubEngine, _serve


class PauseFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / 'ai-paused.json'
        self.orig = ai_monitor.PAUSE_FILE
        ai_monitor.PAUSE_FILE = self.file
        self.addCleanup(setattr, ai_monitor, 'PAUSE_FILE', self.orig)

    def test_roundtrip_atomic_and_0600(self):
        self.assertIsNone(ai_monitor.pause_state())
        state = ai_monitor.set_manual_pause(True)
        self.assertTrue(state['paused'])
        self.assertIsInstance(state['since'], int)
        self.assertEqual(state['reason'], 'manual')
        on = ai_monitor.pause_state()
        self.assertEqual((on['paused'], on['reason']), (True, 'manual'))
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.file.with_name(self.file.name + '.tmp').exists())
        ai_monitor.set_manual_pause(False)
        off = ai_monitor.pause_state()
        self.assertIs(off['paused'], False)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_invalid_file_is_none(self):
        self.file.write_text('not json')
        self.assertIsNone(ai_monitor.pause_state())
        self.file.write_text('{"paused": "yes"}')
        self.assertIsNone(ai_monitor.pause_state())
        self.file.write_text('{"paused": true, "since": "x", "reason": 5}')
        self.assertEqual(ai_monitor.pause_state(), dict(paused=True, since=None, reason=None))

    def test_pause_snapshot_fields(self):
        with patch.object(ai_monitor, 'game_paused_cached', return_value=True):
            ai_monitor.set_manual_pause(True)
            snap = ai_monitor.pause_snapshot()
        self.assertEqual(snap['manual_paused'], True)
        self.assertIsInstance(snap['manual_pause_since'], int)
        self.assertTrue(snap['game_paused'])
        with patch.object(ai_monitor, 'game_paused_cached', return_value=False):
            ai_monitor.set_manual_pause(False)
            snap = ai_monitor.pause_snapshot()
        self.assertEqual(snap, dict(manual_paused=False, manual_pause_since=None, game_paused=False))


class GameProbeCacheTests(unittest.TestCase):
    def test_stale_value_never_blocks_the_reader(self):
        import threading, time
        # Another test's summary read may still have a real background probe in flight: let it finish first.
        self.assertTrue(ai_monitor._game_probe_lock.acquire(timeout=10))
        ai_monitor._game_probe_lock.release()
        self.addCleanup(ai_monitor._game_cached.update, dict(ai_monitor._game_cached))
        ai_monitor._game_cached.update(at=0.0, value=False)
        gate, calls = threading.Event(), []
        def slow_probe():
            calls.append(1)
            gate.wait(5)
            return True
        with patch.object(ai_monitor, 'game_running', slow_probe):
            t0 = time.time()
            self.assertFalse(ai_monitor.game_paused_cached())   # last value, at once
            self.assertFalse(ai_monitor.game_paused_cached())   # second reader: no second probe
            self.assertLess(time.time() - t0, 0.5)
            gate.set()
            for _ in range(100):
                if ai_monitor._game_probe_lock.acquire(blocking=False):
                    ai_monitor._game_probe_lock.release()
                    break
                time.sleep(0.02)
            self.assertTrue(ai_monitor.game_paused_cached())    # refreshed in the background
        self.assertEqual(len(calls), 1)


class UnloadAllEnginesTests(unittest.TestCase):
    def test_unloads_every_loaded_engine_under_the_lock(self):
        calls = []
        @contextlib.contextmanager
        def fake_lock():
            calls.append('lock-begin')
            yield
            calls.append('lock-end')
        with patch.object(ai_monitor, 'unload_llama', side_effect=lambda: calls.append('llama')), \
             patch.object(ai_monitor, 'unload_kvllama', side_effect=lambda: calls.append('kvllama')), \
             patch.object(ai_monitor, 'basalt', side_effect=lambda port: {'loaded': port == 8090}), \
             patch.object(ai_monitor, 'basalt_post', side_effect=lambda p, port=8090: calls.append(p + str(port))), \
             patch.object(ai_monitor, 'wait_basalt', return_value=True), \
             patch.object(ai_monitor, 'gpu_switch', fake_lock):
            result = ai_monitor.unload_all_engines()
        self.assertEqual(result, dict(llama='unloaded', kvllama='unloaded', q4basalt='not-loaded', basalt='unloaded', nemobasalt='not-loaded', glimmerexl3='not-loaded'))
        self.assertEqual(calls[0], 'lock-begin')
        self.assertEqual(calls[-1], 'lock-end')
        self.assertIn('/unload8090', calls)

    def test_unloads_q4basalt_on_8095_when_it_holds_the_gpu(self):
        calls = []
        @contextlib.contextmanager
        def fake_lock():
            yield
        with patch.object(ai_monitor, 'unload_llama', side_effect=lambda: calls.append('llama')), \
             patch.object(ai_monitor, 'unload_kvllama', side_effect=lambda: calls.append('kvllama')), \
             patch.object(ai_monitor, 'basalt', side_effect=lambda port: {'loaded': port == 8095}), \
             patch.object(ai_monitor, 'basalt_post', side_effect=lambda p, port=8090: calls.append(p + str(port))), \
             patch.object(ai_monitor, 'wait_basalt', return_value=True), \
             patch.object(ai_monitor, 'gpu_switch', fake_lock):
            result = ai_monitor.unload_all_engines()
        self.assertEqual(result, dict(llama='unloaded', kvllama='unloaded', q4basalt='unloaded', basalt='not-loaded', nemobasalt='not-loaded', glimmerexl3='not-loaded'))
        self.assertIn('/unload8095', calls)

    def test_unreachable_engines_are_reported_not_raised(self):
        @contextlib.contextmanager
        def fake_lock():
            yield
        with patch.object(ai_monitor, 'unload_llama', side_effect=ConnectionRefusedError), \
             patch.object(ai_monitor, 'unload_kvllama', side_effect=ValueError('bad model list')), \
             patch.object(ai_monitor, 'basalt', side_effect=OSError('no server')), \
             patch.object(ai_monitor, 'gpu_switch', fake_lock):
            result = ai_monitor.unload_all_engines()
        self.assertEqual(result, dict(llama='unreachable', kvllama='failed', q4basalt='unreachable', basalt='unreachable', nemobasalt='unreachable', glimmerexl3='unreachable'))


class BrokerPauseTests(unittest.TestCase):
    def setUp(self):
        StubEngine.seen = []
        self.tmp = tempfile.TemporaryDirectory()
        self.orig = ai_monitor.PAUSE_FILE
        ai_monitor.PAUSE_FILE = Path(self.tmp.name) / 'ai-paused.json'
        self.addCleanup(setattr, ai_monitor, 'PAUSE_FILE', self.orig)
        self.rows = []
        self.patches = [patch.object(g, 'QUEUE_ENABLED', False),
                        patch.object(g.pc_net, 'pc_awake', return_value=True),
                        patch.object(g.pc_net, 'sleep_pc', return_value={'ok': True}),
                        patch.object(g, 'ensure', lambda engine, hold=False, model=None: self.rows.append(('ensure', engine))),
                        patch.object(g, 'release', lambda engine: None),
                        patch.object(g.ai_history, 'record', lambda row: self.rows.append(dict(row)))]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.engine = _serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), StubEngine))
        self.broker = _serve(g.Server(('127.0.0.1', 0), 'llama', ('127.0.0.1', self.engine.server_address[1])))
        self.addCleanup(lambda: [s.shutdown() and s.server_close() for s in (self.broker, self.engine)])

    def conn(self):
        return client.HTTPConnection('127.0.0.1', self.broker.server_address[1], timeout=10)

    def chat(self):
        body = json.dumps({'model': 'm', 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
        return body, {'Content-Type': 'application/json'}

    def test_paused_generation_is_refused_without_wake_swap_or_queue(self):
        ai_monitor.set_manual_pause(True)
        with contextlib.closing(self.conn()) as c:
            c.request('POST', '/v1/chat/completions', body=self.chat()[0], headers=self.chat()[1])
            r = c.getresponse()
            status, raw = r.status, r.read()
        self.assertEqual(status, 503)
        self.assertIn(b'Local AI is paused from the dashboard (gaming mode). Resume it on Local AI.', raw)
        self.assertEqual(StubEngine.seen, [])  # the upstream engine was never touched
        self.assertNotIn('ensure', [x[0] for x in self.rows if isinstance(x, tuple)])
        history = [r for r in self.rows if isinstance(r, dict)]
        self.assertEqual([(r.get('swap'), r.get('status')) for r in history], [('paused', 503)])

    def test_resume_allows_the_request_through(self):
        ai_monitor.set_manual_pause(True)
        ai_monitor.set_manual_pause(False)
        with contextlib.closing(self.conn()) as c:
            c.request('POST', '/v1/chat/completions', body=self.chat()[0], headers=self.chat()[1])
            r = c.getresponse()
            r.read()
        self.assertEqual(StubEngine.seen, [None])  # reached the engine: the pause lifted

    def test_lease_snapshot_carries_the_pause_fields(self):
        ai_monitor.set_manual_pause(True)
        with patch.object(ai_monitor, 'game_paused_cached', return_value=True):
            snap = g.lease_snapshot()
        self.assertTrue(snap['manual_paused'])
        self.assertIsInstance(snap['manual_pause_since'], int)
        self.assertTrue(snap['game_paused'])
        ai_monitor.set_manual_pause(False)
        with patch.object(ai_monitor, 'game_paused_cached', return_value=False):
            snap = g.lease_snapshot()
        self.assertFalse(snap['manual_paused'])
        self.assertFalse(snap['game_paused'])
        self.assertIsNone(snap['manual_pause_since'])


class ActionHandler:
    """Minimal handler the proxy routes can answer into (same shape test_updates.py uses)."""

    def __init__(self, path, headers, body=b''):
        self.path = path
        self.headers = {'Content-Length': str(len(body)), **headers}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.client_address = ('127.0.0.1', 1234)
        self.codes = []
        self.send_response = self.codes.append
        self.send_header = lambda *a: None
        self.end_headers = lambda: None

    def payload(self):
        return json.loads(self.wfile.getvalue()) if self.wfile.getvalue() else None


GUARD = {'Host': '192.168.0.2', 'X-Dashboard-Action': '1'}


class AiPauseRouteTests(unittest.TestCase):
    def post(self, path, headers, body=b''):
        with patch.object(proxy, 'start_fleet_loop', return_value=False):
            proxy.handle(ActionHandler(path, headers, body), post=True)

    def test_guard_requires_the_action_header(self):
        h = ActionHandler('/api/action/ai-pause', {'Host': '192.168.0.2'}, b'{"paused": true}')
        with patch.object(proxy, 'start_fleet_loop', return_value=False):
            proxy.handle(h, post=True)
        self.assertEqual(h.codes, [403])

    def test_invalid_bodies_are_400(self):
        for body in (b'{"paused": "yes"}', b'{"pauseded": true}', b'nope', b''):
            h = ActionHandler('/api/action/ai-pause', GUARD, body)
            with patch.object(proxy, 'start_fleet_loop', return_value=False):
                proxy.handle(h, post=True)
            self.assertEqual(h.codes, [400], body)

    def test_pause_unloads_every_engine_and_reports_it(self):
        unloaded = dict(llama='unloaded', kvllama='unreachable', basalt='not-loaded', inkbasalt='unloaded')
        with tempfile.TemporaryDirectory() as d:
            orig = ai_monitor.PAUSE_FILE
            ai_monitor.PAUSE_FILE = Path(d) / 'paused.json'
            try:
                with patch.object(ai_monitor, 'unload_all_engines', return_value=unloaded) as u, \
                     patch.object(proxy, 'sleep_pc') as s:
                    h = ActionHandler('/api/action/ai-pause', GUARD, b'{"paused": true}')
                    proxy.handle(h, post=True)
                self.assertEqual(h.codes, [200])
                p = h.payload()
                self.assertEqual((p['ok'], p['paused']), (True, True))
                self.assertIsInstance(p['since'], int)
                self.assertEqual(p['unloaded'], unloaded)
                u.assert_called_once_with()
                self.assertTrue(ai_monitor.pause_state()['paused'])
            finally:
                ai_monitor.PAUSE_FILE = orig

    def test_resume_clears_the_file_and_says_nothing_about_unloads(self):
        with tempfile.TemporaryDirectory() as d:
            orig = ai_monitor.PAUSE_FILE
            ai_monitor.PAUSE_FILE = Path(d) / 'paused.json'
            try:
                ai_monitor.set_manual_pause(True)
                h = ActionHandler('/api/action/ai-pause', GUARD, b'{"paused": false}')
                with patch.object(proxy, 'start_fleet_loop', return_value=False), \
                     patch.object(ai_monitor, 'unload_all_engines') as u:
                    proxy.handle(h, post=True)
                self.assertEqual(h.codes, [200])
                self.assertEqual(h.payload(), dict(ok=True, paused=False))
                u.assert_not_called()
                self.assertIs(ai_monitor.pause_state()['paused'], False)
            finally:
                ai_monitor.PAUSE_FILE = orig

    def test_unload_all_requires_action_header(self):
        h = ActionHandler('/api/action/ai-unload', {'Host': '192.168.0.2'}, b'{}')
        with patch.object(proxy, 'start_fleet_loop', return_value=False):
            self.assertTrue(proxy.handle(h, post=True))
        self.assertEqual(h.codes, [403])

    def test_unload_all_unloads_engines_without_setting_pause(self):
        with tempfile.TemporaryDirectory() as d:
            orig = ai_monitor.PAUSE_FILE
            ai_monitor.PAUSE_FILE = Path(d) / 'paused.json'
            try:
                unloaded = {'llama': 'unloaded', 'kvllama': 'unloaded', 'basalt': 'not-loaded', 'inkbasalt': 'not-loaded', 'q4basalt': 'unloaded'}
                with patch.object(proxy, 'start_fleet_loop', return_value=False), \
                     patch.object(ai_monitor, 'unload_all_engines', return_value=unloaded) as u:
                    h = ActionHandler('/api/action/ai-unload', GUARD, b'{}')
                    proxy.handle(h, post=True)
                self.assertEqual(h.codes, [200])
                self.assertEqual(h.payload(), dict(ok=True, unloaded=unloaded))
                u.assert_called_once_with()
                self.assertIsNone(ai_monitor.pause_state())
            finally:
                ai_monitor.PAUSE_FILE = orig

    def test_unload_all_returns_503_when_unload_raises(self):
        with patch.object(proxy, 'start_fleet_loop', return_value=False), \
             patch.object(ai_monitor, 'unload_all_engines', side_effect=RuntimeError('boom')):
            h = ActionHandler('/api/action/ai-unload', GUARD, b'{}')
            proxy.handle(h, post=True)
        self.assertEqual(h.codes, [503])
        self.assertIs(h.payload()['ok'], False)


class QueueReleaseHelperTests(unittest.TestCase):
    class Resp:
        def __init__(self, status, raw):
            self.status = status
            self._raw = raw
        def read(self, n=-1):
            return self._raw
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def test_body_validation(self):
        for body in (b'nope', b'["x"]', b'{"session": 123}', b'{"session": ""}', b'{"session": "' + b'x' * 129 + b'"}',
                     b'{"force": "yes"}', b'{"force": true}'):
            code, _ = qwen_proxy.queue_release(body)
            self.assertEqual(code, 400, body)

    def test_forward_and_passthrough(self):
        with patch.object(qwen_proxy.urllib.request, 'urlopen',
                          return_value=self.Resp(200, b'{"released": true, "was": "A", "now_holder": "B"}')) as u:
            code, data = qwen_proxy.queue_release(b'')
        self.assertEqual((code, data), (200, dict(released=True, was='A', now_holder='B')))
        request = u.call_args[0][0]
        self.assertEqual(request.headers.get('X-dashboard-action'), '1')  # urllib capitalises keys
        self.assertEqual(request.data, b'{}')
        # 409 comes back as an HTTPError from urlopen: its code and JSON body pass through.
        err = urllib.error.HTTPError('http://127.0.0.1:8000/queue/release', 409, 'conflict', {},
                                     io.BytesIO(b'{"error": {"message": "holder is mid-turn"}}'))
        with patch.object(qwen_proxy.urllib.request, 'urlopen', side_effect=err) as u:
            code, data = qwen_proxy.queue_release(b'{"session": "A", "force": true}')
        self.assertEqual(code, 409)
        self.assertEqual(data['error']['message'], 'holder is mid-turn')
        self.assertEqual(u.call_args[0][0].data, json.dumps({'session': 'A'}).encode())
        with patch.object(qwen_proxy.urllib.request, 'urlopen', side_effect=OSError('refused')):
            code, data = qwen_proxy.queue_release(b'')
        self.assertEqual(code, 502)


class QueueReleaseRouteTests(unittest.TestCase):
    def handle(self, headers, body=b''):
        h = ActionHandler('/api/action/ai-queue-release', headers, body)
        with patch.object(proxy, 'start_fleet_loop', return_value=False):
            proxy.handle(h, post=True)
        return h

    def test_guard(self):
        h = self.handle({'Host': '192.168.0.2'})
        self.assertEqual(h.codes, [403])

    def test_passthrough_and_reject(self):
        with patch.object(qwen_proxy, 'queue_release', return_value=(200, dict(released=True))) as q:
            h = self.handle(GUARD)
        self.assertEqual(h.codes, [200])
        self.assertEqual(h.payload(), dict(released=True))
        q.assert_called_once_with(b'')
        with patch.object(qwen_proxy, 'queue_release', return_value=(400, dict(ok=False, error='force requires the session key to release.'))) as q:
            h = self.handle(GUARD, b'{"force": true}')
        self.assertEqual(h.codes, [400])
        q.assert_called_once_with(b'{"force": true}')


class AgentsRouteTests(unittest.TestCase):
    def setUp(self):
        proxy.AGENTS.update(at=0, body=None)
        self.addCleanup(lambda: proxy.AGENTS.update(at=0, body=None))

    def get(self, body=None):
        h = ActionHandler('/api/agents', {'Host': '192.168.0.2'})
        with patch.object(proxy, 'start_fleet_loop', return_value=False), patch.object(proxy, 'remote', return_value=body):
            proxy.handle(h, post=False)
        return h

    def test_success_stamps_ok_and_available(self):
        h = self.get(dict(observed_at=123, queue={}, units=[], recent_changes=[]))
        self.assertEqual(h.codes, [200])
        p = h.payload()
        self.assertEqual((p['ok'], p['available'], p['observed_at']), (True, True, 123))

    def test_nonzero_remote_degrades_to_unavailable(self):
        with patch.object(proxy, 'start_fleet_loop', return_value=False), \
             patch.object(proxy, 'remote', side_effect=RuntimeError('ssh exited 2')):
            h = ActionHandler('/api/agents', {'Host': '192.168.0.2'})
            proxy.handle(h, post=False)
        self.assertEqual(h.codes, [200])
        self.assertEqual(h.payload(), dict(ok=False, available=False))

    def test_shape_without_observed_at_is_unavailable(self):
        h = self.get(dict(error='Unsupported command.'))
        self.assertEqual(h.payload(), dict(ok=False, available=False))

    def test_thirty_second_cache(self):
        with patch.object(proxy, 'start_fleet_loop', return_value=False), \
             patch.object(proxy, 'remote', return_value=dict(observed_at=5)) as r:
            proxy.handle(ActionHandler('/api/agents', {'Host': '192.168.0.2'}), post=False)
            proxy.handle(ActionHandler('/api/agents', {'Host': '192.168.0.2'}), post=False)
        self.assertEqual(r.call_count, 1)
        proxy.AGENTS.update(at=0, body=None)


if __name__ == '__main__':
    unittest.main()
