"""SPEC 2026-12-08: the search-router probe patch. The dashboard polls
http://192.168.0.13:8888/stats in update_all and stores a whitelisted snapshot in
TELEMETRY['search_router']; the /stats endpoint itself is never touched. The probe must
degrade to {'online': False} on an unreachable or malformed endpoint, and the patch must
be idempotent."""
import json
import threading
import unittest
from unittest.mock import patch

from backend_patch import patch_search_router

FIXTURE = '''
import time, threading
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
            pool.submit(poll_proxmox)
        ]
        for f in futs:
            try:
                f.result(timeout=4.5)
            except Exception:
                pass
    with STATE_LOCK:
        TELEMETRY["updated_at"] = int(time.time())
'''

STATS = {
    'service': 'search-router',
    'upstream': 'http://127.0.0.1:8889',
    'today': {'_cache_miss': 21, 'tier0': 21, '_cache_hit': 74, 'exa': 1},
    'month': {'_cache_miss': 21, 'tier0': 21, '_cache_hit': 74, 'exa': 1},
    'tripped_breakers': [{'provider': 'brave', 'until': '2026-12-09T18:50:44Z',
                          'reason': 'HTTP 402 (credit exhausted)'}],
    'providers_configured': ['exa', 'tavily', 'brave'],
    'cache_db': '/var/lib/search-router/cache.sqlite',
}


class _FakeResponse:
    def __init__(self, body):
        self.body = body.encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SearchRouterPatchTests(unittest.TestCase):
    def context(self, source=None):
        source = patch_search_router(FIXTURE) if source is None else source
        namespace = {'STATE_LOCK': threading.RLock()}
        exec(compile(source, '<fixture>', 'exec'), namespace)
        return source, namespace

    def test_patch_shapes_update_all_and_is_idempotent(self):
        source, _ = self.context()
        self.assertIn('pool.submit(_dashboard_search_router)', source)
        self.assertEqual(source.count('pool.submit(_dashboard_search_router)'), 1)
        self.assertIn('# HOMELAB_SEARCH_ROUTER_V1', source)
        compile(source, '<dashboard>', 'exec')
        self.assertEqual(patch_search_router(source), source)   # second run changes nothing

    def test_missing_update_all_raises(self):
        with self.assertRaises(ValueError):
            patch_search_router(FIXTURE.replace('def update_all', 'def update_all_renamed'))

    def test_online_snapshot_is_whitelisted(self):
        _, ns = self.context()
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(STATS))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertTrue(sr['online'])
        self.assertEqual(sr['today']['_cache_hit'], 74)
        self.assertEqual(sr['month']['tier0'], 21)
        self.assertEqual(sr['providers_configured'], ['exa', 'tavily', 'brave'])
        self.assertEqual(sr['tripped_breakers'][0]['provider'], 'brave')
        self.assertEqual(sr['tripped_breakers'][0]['reason'], 'HTTP 402 (credit exhausted)')
        # Keys, upstream URLs and paths stay out of telemetry.
        blob = json.dumps(sr)
        self.assertNotIn('127.0.0.1:8889', blob)
        self.assertNotIn('cache.sqlite', blob)
        self.assertNotIn('search-router', blob.replace('search_router', ''))

    def test_secret_like_fields_are_dropped(self):
        dirty = dict(STATS, today=dict(STATS['today'], api_key=123, token='sk-live-1'))
        _, ns = self.context()
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(dirty))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertNotIn('api_key', sr['today'])
        self.assertNotIn('token', sr['today'])

    def test_unreachable_endpoint_is_offline_without_breaking_other_slices(self):
        _, ns = self.context()
        ns['TELEMETRY']['pve'] = {'online': True}
        with patch('urllib.request.urlopen', side_effect=OSError('connection refused')):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertFalse(sr['online'])
        self.assertEqual(sr['error'], 'Source poll failed')
        self.assertTrue(sr['last_attempt_at'] > 0)
        self.assertIsNone(sr['last_success_at'])
        self.assertEqual(ns['TELEMETRY']['pve'], {'online': True})   # other telemetry untouched

    def test_malformed_json_is_offline(self):
        _, ns = self.context()
        with patch('urllib.request.urlopen', return_value=_FakeResponse('<html>not json</html>')):
            ns['_dashboard_search_router']()
        self.assertFalse(ns['TELEMETRY']['search_router']['online'])

    def test_non_dict_json_is_offline(self):
        _, ns = self.context()
        with patch('urllib.request.urlopen', return_value=_FakeResponse('[1, 2, 3]')):
            ns['_dashboard_search_router']()
        self.assertFalse(ns['TELEMETRY']['search_router']['online'])

    def test_online_follows_a_previous_offline_and_keeps_last_success(self):
        _, ns = self.context()
        with patch('urllib.request.urlopen', side_effect=OSError('down')):
            ns['_dashboard_search_router']()
        first_attempt = ns['TELEMETRY']['search_router']['last_attempt_at']
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(STATS))):
            ns['_dashboard_search_router']()
        sr = ns['TELEMETRY']['search_router']
        self.assertTrue(sr['online'])
        self.assertTrue(sr['last_success_at'] >= first_attempt)

    def test_update_all_runs_the_probe(self):
        _, ns = self.context()
        with patch('urllib.request.urlopen', return_value=_FakeResponse(json.dumps(STATS))) as urlopen:
            ns['update_all']()
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args[0][0].full_url, 'http://192.168.0.13:8888/stats')
        self.assertTrue(ns['TELEMETRY']['search_router']['online'])


if __name__ == '__main__':
    unittest.main()