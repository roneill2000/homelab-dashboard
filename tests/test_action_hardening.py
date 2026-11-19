"""Spec 18 Nov 2026 (red team RT-24/RT-34): one body cap for every state-changing endpoint, a
loopback Host accepted only from a loopback socket, and strictly typed pihole-toggle bodies.
Everything runs against a fixture handler; nothing here touches a live service."""
import io
import json
import unittest
from types import SimpleNamespace

import qwen_proxy
from backend_patch import patch_actions, patch_action_hardening

# Same shape as tests/test_action_guard.py's fixture, plus a call log so a test can prove the
# action never ran when the request was refused.
FIXTURE = '''
import json

def set_pihole_cluster_blocking(enable_bool, timer_sec=300):
    payload = {"blocking": bool(enable_bool), "timer": None if enable_bool else int(timer_sec)}
    return payload

class DashboardHandler(object):
    def do_POST(self):
        if self.path == "/api/action/pihole-toggle":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.body if length > 0 else "{}"
            try:
                req_data = json.loads(raw)
            except Exception:
                req_data = {}
            enable = bool(req_data.get("enable", True))
            timer = int(req_data.get("timer", 300))
            self.calls.append("pihole")
            self.send_response(200)
            self.result = set_pihole_cluster_blocking(enable, timer)
        elif self.path == "/api/action/syslog-clear":
            self.calls.append("syslog-clear")
            self.send_response(200)
            self.result = "cleared"

    def do_GET(self):
        if self.path.startswith("/api/telemetry"):
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
'''

OK = {'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Origin': 'http://192.168.0.2'}


class PatchedFixtureTests(unittest.TestCase):
    """Shared plumbing: the patched core server, where the cap runs before any action route,
    behind the same-origin 403."""

    def setUp(self):
        self.source = patch_action_hardening(patch_actions(FIXTURE))
        self.ns = {}
        exec(compile(self.source, '<fixture>', 'exec'), self.ns)

    def post(self, path, headers, body='{}', peer='192.168.0.2'):
        h = self.ns['DashboardHandler']()
        codes = []
        h.path, h.body, h.result, h.calls, h.wfile = path, body, None, [], io.BytesIO()
        h.headers = {'Content-Length': str(len(body)), **headers}
        h.client_address = (peer, 0)
        h.send_response, h.send_header, h.end_headers = codes.append, lambda *a: None, lambda: None
        h.do_POST()
        return codes, h.result, h.calls


class BodyCapTests(PatchedFixtureTests):
    """Requirement 1, through the full do_POST: oversize is 413 and the action never runs."""

    def test_oversize_body_is_413_without_the_action_running(self):
        # The fake actions record every call; a refused request must leave the log empty.
        codes, result, calls = self.post('/api/action/syslog-clear', OK, 'x' * 2048)  # no-body route: 1 KiB
        self.assertEqual((codes, result, calls), ([413], None, []))
        codes, result, calls = self.post('/api/action/pihole-toggle', OK, 'x' * (16384 + 1))  # default 16 KiB
        self.assertEqual((codes, result, calls), ([413], None, []))
        # Exactly at the cap still runs (a pihole-toggle body is a few dozen bytes; the cap is headroom).
        body = json.dumps({'enable': True, 'timer': 300, 'unknown_field': 'x' * 16000})
        self.assertLessEqual(len(body), 16384)
        codes, result, calls = self.post('/api/action/pihole-toggle', OK, body)
        self.assertEqual((codes, result, calls), ([200], {'blocking': True, 'timer': None}, ['pihole']))

    def test_missing_or_garbage_content_length_is_400_before_the_action(self):
        base = dict(OK)
        for extra in ({}, {'Content-Length': 'x'}, {'Content-Length': '-1'}):
            codes, result, calls = self.post('/api/action/syslog-clear', {**base, **extra}, 'x' * 10,
                                             peer='192.168.0.2')
            if not extra:
                # post() always sets a real Content-Length; drop it to make the header missing.
                h = self.ns['DashboardHandler']()
                codes = []
                h.path, h.body, h.result, h.calls, h.wfile = '/api/action/syslog-clear', '', None, [], io.BytesIO()
                h.headers = dict(base)
                h.client_address = ('192.168.0.2', 0)
                h.send_response, h.send_header, h.end_headers = codes.append, lambda *a: None, lambda: None
                h.do_POST()
                result, calls = h.result, h.calls
            self.assertEqual((codes, result, calls), ([400], None, []), extra)

    def test_cross_site_refusal_stays_a_403_even_with_a_huge_body(self):
        codes, result, calls = self.post('/api/action/syslog-clear',
                                         {'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Origin': 'http://evil.example'},
                                         'x' * 2048)
        self.assertEqual((codes, result, calls), ([403], None, []))


class LoopbackHostTests(PatchedFixtureTests):
    """Requirement 2, through the full do_POST: Host localhost/127.0.0.1 only from a loopback peer."""

    def test_loopback_host_from_a_lan_peer_never_runs_the_action(self):
        for host in ('localhost', '127.0.0.1'):
            codes, result, calls = self.post('/api/action/pihole-toggle', dict(OK, Host=host),
                                             '{"enable": false}', peer='192.168.0.50')
            self.assertEqual((codes, result, calls), ([403], None, []), host)

    def test_loopback_host_from_loopback_is_allowed(self):
        codes, result, calls = self.post('/api/action/pihole-toggle', {'Host': 'localhost', 'X-Dashboard-Action': '1'},
                                         '{"enable": false}', peer='127.0.0.1')
        self.assertEqual((codes, calls), ([200], ['pihole']))
        codes, result, calls = self.post('/api/action/pihole-toggle', {'Host': '127.0.0.1', 'X-Dashboard-Action': '1'},
                                         '{"enable": false}', peer='::1')
        self.assertEqual((codes, result, calls), ([200], {'blocking': False, 'timer': 300}, ['pihole']))

    def test_lan_host_from_a_lan_peer_is_unchanged(self):
        codes, result, calls = self.post('/api/action/syslog-clear', OK, '{}', peer='192.168.0.50')
        self.assertEqual((codes, result, calls), ([200], 'cleared', ['syslog-clear']))


class CapTableTests(unittest.TestCase):
    """The one cap, per path: every endpoint that reads a body keeps its existing stricter cap
    where it has one; the default is 16 KiB; no-body routes get 1 KiB."""

    def probe(self, path, content_length):
        codes = []
        headers = {} if content_length is None else {'Content-Length': str(content_length)}
        h = SimpleNamespace(path=path, headers=headers, wfile=io.BytesIO(),
                            send_response=codes.append, send_header=lambda *a: None, end_headers=lambda: None)
        return qwen_proxy.check_action_body(h), codes

    def test_boundaries(self):
        caps = {'/api/qwen': 32768,                    # Ask/chat keeps its existing 32 KiB cap
                '/api/downloads': 8192, '/api/debrid': 8192, '/api/action/download': 8192,
                '/api/updates': 256, '/api/action/maintenance': 256,
                '/api/action/sleep-pc': 256, '/api/action/ai-engine': 256,
                '/api/action/nightly-fine': 4096, '/api/action/nightly-fine-remove': 4096,
                '/api/action/syslog-clear': 1024, '/api/action/wake-pc': 1024,
                '/api/action/pihole-toggle': 16384, '/api/action/anything-else': 16384}
        for path, limit in caps.items():
            self.assertEqual(self.probe(path, limit), (True, []), path)
            self.assertEqual(self.probe(path, limit + 1), (False, [413]), path)

    def test_missing_or_garbage_length(self):
        for content_length in (None, 'x', '3.5', '-1'):
            self.assertEqual(self.probe('/api/action/maintenance', content_length), (False, [400]), content_length)
        self.assertEqual(self.probe('/api/action/maintenance', 0), (True, []))  # a declared empty body


class SameOriginLoopbackTests(unittest.TestCase):
    """Requirement 2, on same_origin itself: a loopback Host must come from a loopback socket."""

    def origin(self, host, peer):
        return SimpleNamespace(headers={'Host': host, 'X-Dashboard-Action': '1'}, client_address=(peer, 0))

    def test_loopback_host_from_a_lan_peer_is_refused(self):
        for host in ('localhost', '127.0.0.1', 'localhost:80', 'localhost:8080', '127.0.0.1:8080'):
            self.assertFalse(qwen_proxy.same_origin(self.origin(host, '192.168.0.50'), 'X-Dashboard-Action'), host)

    def test_loopback_host_from_loopback_is_allowed(self):
        for host, peer in (('localhost', '127.0.0.1'), ('127.0.0.1', '127.0.0.1'), ('localhost', '::1')):
            self.assertTrue(qwen_proxy.same_origin(self.origin(host, peer), 'X-Dashboard-Action'), (host, peer))

    def test_lan_hosts_are_unchanged(self):
        for host in ('192.168.0.2', '192.168.0.2:80', 'home.lan', 'homepage.lan'):
            self.assertTrue(qwen_proxy.same_origin(self.origin(host, '192.168.0.50'), 'X-Dashboard-Action'), host)
        self.assertFalse(qwen_proxy.same_origin(self.origin('evil.example', '192.168.0.50'), 'X-Dashboard-Action'))


class PiholeToggleBodyTests(PatchedFixtureTests):
    """Requirement 3: only the fields the handler reads (enable, timer), with type checks;
    unknown fields ignored, wrong types 400."""

    def test_strict_types(self):
        ok = qwen_proxy.pihole_toggle_body_ok
        self.assertTrue(ok({}))
        self.assertTrue(ok({'enable': False, 'timer': 600}))
        self.assertTrue(ok({'enable': True, 'timer': 1, 'unknown_field': 'ignored'}))
        for bad in ([1], '"on"', 3, None,
                    {'enable': 'yes'}, {'enable': 1},
                    {'timer': 'x'}, {'timer': 300.5}, {'timer': True}):
            self.assertFalse(ok(bad), bad)

    def test_wrong_types_are_400_and_the_action_never_runs(self):
        for body in ('[1]', '"on"', json.dumps({'enable': 'yes'}), json.dumps({'timer': 'x'}),
                     json.dumps({'enable': False, 'timer': True})):
            codes, result, calls = self.post('/api/action/pihole-toggle', OK, body)
            self.assertEqual((codes, result, calls), ([400], None, []), body)
        codes, result, calls = self.post('/api/action/pihole-toggle', OK, json.dumps({'enable': False, 'timer': 600}))
        self.assertEqual((codes, result, calls), ([200], {'blocking': False, 'timer': 600}, ['pihole']))
        # Malformed JSON must be a 400 and never fall back to toggling with defaults.
        for bad_json in ('{broken', 'not-json', '{"enable":'):
            codes, result, calls = self.post('/api/action/pihole-toggle', OK, bad_json)
            self.assertEqual((codes, result, calls), ([400], None, []), bad_json)
        # Empty body still parses as {} -> allowed default.
        codes, result, calls = self.post('/api/action/pihole-toggle', OK, '')
        self.assertEqual((codes, result, calls), ([200], {'blocking': True, 'timer': None}, ['pihole']))
        # A body of unknown fields only is ignored, not an error (spec: unknown fields ignored).
        codes, result, calls = self.post('/api/action/pihole-toggle', OK, json.dumps({'junk': 'junk'}))
        self.assertEqual((codes, result, calls), ([200], {'blocking': True, 'timer': None}, ['pihole']))


class PatchShapeTests(unittest.TestCase):
    def test_patch_is_idempotent_and_refuses_unknown_sources(self):
        source = patch_action_hardening(patch_actions(FIXTURE))
        self.assertEqual(patch_action_hardening(source), source)
        self.assertIn('# HOMELAB_ACTION_HARDEN_V1', source)
        self.assertNotIn('0 <= length <= 8192', source)  # the old per-request check is gone from the guard
        self.assertIn('qwen_proxy.check_action_body(self)', source)
        self.assertIn('qwen_proxy.pihole_toggle_body_ok(req_data)', source)
        with self.assertRaises(ValueError):
            patch_action_hardening('class DashboardHandler(object):\n    pass\n')


if __name__ == '__main__':
    unittest.main()
