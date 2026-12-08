"""SPEC 2026-12-08 round 2: the Search Router stats extension and the same-origin-proxied actions.
patch_search_router_stats upgrades a deployed first-round sanitize (cache_entries + recent), and
patch_search_router_actions inserts the search-cache-clear / search-breaker-reset / search-test
routes after the /api/action/ guards. Both must be idempotent."""
import json
import threading
import unittest
from unittest.mock import patch

from backend_patch import (patch_search_router, patch_search_router_stats, patch_search_router_actions,
                           patch_search_router_capped)

ROUTER_FIXTURE = '''
import time, threading, json
from concurrent.futures import ThreadPoolExecutor
TELEMETRY = {'updated_at': 0}
def _dashboard_observed(path, payload=None, online=True):
    keys = path.split('.')
    previous = TELEMETRY
    for key in keys:
        previous = previous.get(key, {})
    if not isinstance(previous, dict):
        previous = {}
    result = dict(previous if payload is None else payload)
    stamp = int(time.time())
    result.update(online=bool(online), last_attempt_at=stamp,
                  last_success_at=stamp if online else previous.get('last_success_at'),
                  error=None if online else 'Source poll failed')
    return result
def poll_proxmox():
    TELEMETRY['pve'] = {'online': True}
def update_all():
    with ThreadPoolExecutor(max_workers=7) as pool:
        futs = [
            pool.submit(_dashboard_search_router),
            pool.submit(poll_proxmox)
        ]
        for f in futs:
            try:
                f.result(timeout=4.5)
            except Exception:
                pass
'''

OLD_STATS = '''
import time, threading, json
TELEMETRY = {}
def _dashboard_search_router_sanitize(data):
    out = {'online': True}
    out['tripped_breakers'] = tripped
    return out
'''

ACTION_FIXTURE = '''
import json
class FakeHandler:
    sent = None
    def _dashboard_send(self, body, ct, cc, status=200, etag=None):
        self.sent = (status, json.loads(body.decode()))
    def do_POST(self):
        if self.path == "/noop":
            pass
        else:
            self.send_response(404)
            self.end_headers()
class DashboardHandler(FakeHandler):
    pass
'''

STATS = {
    'service': 'search-router',
    'today': {'_cache_miss': 21, 'tier0': 21, '_cache_hit': 74, 'exa': 1},
    'month': {'_cache_miss': 21, 'tier0': 21, '_cache_hit': 74, 'exa': 1},
    'tripped_breakers': [],
    'providers_configured': ['exa'],
    'cache_entries': 9,
    'capped': [{'provider': 'brave', 'reason': 'HTTP 402 (credit exhausted)'}],
    'recent': [
        {'ts': 1796766049.2, 'query': 'proxmox lxc backup', 'cache': 'hit', 'tier': 'cache', 'results': 8},
        {'ts': 1796766000.0, 'query': 'q', 'cache': 'miss', 'tier': 'api:exa', 'results': 10},
    ],
}


class _FakeResponse:
    def __init__(self, body, headers=None):
        self.body = body if isinstance(body, bytes) else body.encode()
        self.headers = headers or {}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SearchRouterStatsTests(unittest.TestCase):
    def context(self, source):
        namespace = {'STATE_LOCK': threading.RLock()}
        exec(compile(source, '<fixture>', 'exec'), namespace)
        return namespace

    def test_fresh_install_keeps_fields_and_gets_marker_only(self):
        source = patch_search_router(ROUTER_FIXTURE)
        out = patch_search_router_stats(source)
        self.assertIn("out['cache_entries']", out)
        self.assertEqual(out.count("out['cache_entries']"), 1)
        self.assertIn('# HOMELAB_SEARCH_ROUTER_STATS_V1', out)
        self.assertEqual(patch_search_router_stats(out), out)

    def test_deployed_old_sanitize_is_upgraded(self):
        out = patch_search_router_stats(OLD_STATS)
        self.assertIn("out['cache_entries']", out)
        self.assertIn("out['recent'] = logs", out)
        self.assertEqual(patch_search_router_stats(out), out)

    def test_stats_fields_survive_the_whitelist(self):
        source = patch_search_router_stats(patch_search_router(ROUTER_FIXTURE))
        ns = self.context(source)
        with patch('urllib.request.urlopen',
                   return_value=_FakeResponse(json.dumps(STATS))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertEqual(sr['cache_entries'], 9)
        self.assertEqual(len(sr['recent']), 2)
        self.assertEqual(sr['recent'][0]['query'], 'proxmox lxc backup')
        self.assertEqual(sr['recent'][0]['cache'], 'hit')
        # Oversized or wrong-typed entries degrade, never crash.
        dirty = dict(STATS, cache_entries='9', recent=[{'query': 'x' * 500, 'results': '3'}, 'junk'])
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(dirty))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertIsNone(sr['cache_entries'])
        self.assertEqual(sr['recent'][0]['query'], 'x' * 120)
        self.assertEqual(sr['recent'][0]['results'], 0)

    def test_missing_sanitize_raises(self):
        with self.assertRaises(ValueError):
            patch_search_router_stats(ROUTER_FIXTURE)

    def test_capped_patch_is_idempotent_and_whitelists(self):
        source = patch_search_router_capped(patch_search_router_stats(patch_search_router(ROUTER_FIXTURE)))
        self.assertEqual(source.count("out['capped']"), 1)
        self.assertIn('# HOMELAB_SEARCH_ROUTER_CAPPED_V1', source)
        self.assertEqual(patch_search_router_capped(source), source)
        ns = self.context(source)
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(STATS))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertEqual(sr['capped'], [{'provider': 'brave', 'reason': 'HTTP 402 (credit exhausted)'}])
        # Junk in the capped list is dropped, never crashes.
        dirty = dict(STATS, capped=['brave', {'provider': 'x' * 90, 'reason': 5}, 7])
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(dirty))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertEqual(sr['capped'], [{'provider': 'x' * 32, 'reason': '5'}])

    def test_capped_patch_needs_the_sanitize_anchor(self):
        with self.assertRaises(ValueError):
            patch_search_router_capped(ROUTER_FIXTURE)


class SearchRouterActionTests(unittest.TestCase):
    def context(self):
        source = patch_search_router_actions(ACTION_FIXTURE)
        namespace = {}
        exec(compile(source, '<fixture>', 'exec'), namespace)
        return source, namespace

    def handler(self, ns, path, body=None):
        h = ns['DashboardHandler']()
        h.path = path
        raw = json.dumps(body).encode() if body is not None else b''
        h.headers = {'Content-Length': str(len(raw))}
        import io
        h.rfile = io.BytesIO(raw)
        return h

    def test_routes_are_inserted_and_idempotent(self):
        source, _ = self.context()
        for needle in ('/api/action/search-cache-clear', '/api/action/search-breaker-reset',
                       '/api/action/search-test'):
            self.assertEqual(source.count(needle), 1, needle)
        self.assertIn('def _dashboard_search_router_test(', source)
        self.assertIn('# HOMELAB_SEARCH_ROUTER_ACTIONS_V1', source)
        self.assertEqual(patch_search_router_actions(source), source)

    def test_cache_clear_forwards_and_reports(self):
        _, ns = self.context()
        h = self.handler(ns, '/api/action/search-cache-clear')
        with patch('urllib.request.urlopen',
                   return_value=_FakeResponse(json.dumps({'ok': True, 'cleared': 9}))):
            h.do_POST()
        status, body = h.sent
        self.assertEqual((status, body), (200, {'ok': True, 'result': {'ok': True, 'cleared': 9}}))

    def test_unreachable_router_is_502(self):
        _, ns = self.context()
        h = self.handler(ns, '/api/action/search-cache-clear')
        with patch('urllib.request.urlopen', side_effect=OSError('refused')):
            h.do_POST()
        status, body = h.sent
        self.assertEqual(status, 502)
        self.assertFalse(body['ok'])

    def test_breaker_reset_passes_provider(self):
        _, ns = self.context()
        seen = {}

        def fake_urlopen(request, timeout=None):
            seen['url'] = request.full_url
            seen['body'] = json.loads(request.data.decode())
            return _FakeResponse(json.dumps({'ok': True, 'provider': 'brave', 'reset': 1}))

        with patch('urllib.request.urlopen', side_effect=fake_urlopen):
            h = self.handler(ns, '/api/action/search-breaker-reset', {'provider': 'Brave'})
            h.do_POST()
        self.assertEqual(seen['url'], 'http://192.168.0.13:8888/breaker/reset')
        self.assertEqual(seen['body'], {'provider': 'brave'})
        self.assertEqual(h.sent[1]['result']['reset'], 1)

    def test_test_search_needs_a_query_and_returns_top3(self):
        _, ns = self.context()
        empty = self.handler(ns, '/api/action/search-test', {'query': '   '})
        empty.do_POST()
        status, body = empty.sent
        self.assertEqual(status, 400)
        self.assertFalse(body['ok'])
        results = [{'title': f'r{i}', 'url': f'https://e.com/{i}'} for i in range(5)]
        resp = _FakeResponse(json.dumps({'results': results}),
                             headers={'X-Search-Cache': 'MISS', 'X-Search-Tier': 'api:exa'})
        with patch('urllib.request.urlopen', return_value=resp):
            h = self.handler(ns, '/api/action/search-test', {'query': 'homelab'})
            h.do_POST()
        status, body = h.sent
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        self.assertEqual(body['cache'], 'MISS')
        self.assertEqual(body['tier'], 'api:exa')
        self.assertEqual(len(body['results']), 3)
        self.assertIsInstance(body['latency_ms'], int)


if __name__ == '__main__':
    unittest.main()