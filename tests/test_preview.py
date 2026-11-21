"""Preview server (scripts/preview.py): the /api/agents fallback (SPEC 2026-11-19 Part 3), the
hashed static bundle routes (Part B) and the 256-byte gzip floor with q=0 refusal (Part C).
Every live-dashboard call is mocked, so the suite never reaches 192.168.0.2."""
import gzip
import http.client
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent


class _Resp:
    """Stand-in for one live-dashboard answer: body plus one content-type header."""
    def __init__(self, body, content_type='application/json'):
        self._body = body
        self.headers = {'Content-Type': content_type}
        self.status = 200

    def read(self, size=None):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _import_preview():
    """Import scripts/preview.py without binding 127.0.0.1:8799 or starting the collector loops."""
    if 'preview' in sys.modules:
        return sys.modules['preview']
    import http.server
    import storage_monitor

    class _NoopServer:
        def __init__(self, *args, **kwargs):
            pass

        def serve_forever(self):
            pass

    env_before = sys.modules['os'].environ.get('HOMELAB_METRICS_DB')
    with patch.object(storage_monitor, 'start', lambda: None), \
            patch.object(http.server, 'ThreadingHTTPServer', _NoopServer):
        import preview
    if env_before is None:
        del sys.modules['os'].environ['HOMELAB_METRICS_DB']
    else:
        sys.modules['os'].environ['HOMELAB_METRICS_DB'] = env_before
    return preview


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.preview = _import_preview()
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), cls.preview.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('GET', path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def _with_base(self, folder):
        original = self.preview.BASE
        self.preview.BASE = Path(folder)
        self.addCleanup(setattr, self.preview, 'BASE', original)

    # --- /api/agents (SPEC 2026-11-19 Part 3) ---

    def test_agents_falls_back_to_graceful_unavailable(self):
        with patch('urllib.request.urlopen', side_effect=urllib.error.URLError('live dashboard has no /api/agents yet')):
            status, headers, body = self._get('/api/agents')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'ok': False, 'available': False})
        self.assertIn('application/json', headers.get('content-type', ''))

    def test_agents_proxies_the_live_body(self):
        live = json.dumps({'ok': True, 'available': True, 'observed_at': 1}).encode()
        with patch('urllib.request.urlopen', return_value=_Resp(live)):
            status, headers, body = self._get('/api/agents')
        self.assertEqual(status, 200)
        self.assertEqual(body, live)

    # --- /api/ai/monitor (SPEC 2026-12-02 Part B) ---

    def test_ai_monitor_proxies_the_deployed_answer(self):
        live = json.dumps({'ok': True, 'model': 'basalt'}).encode()
        with patch('urllib.request.urlopen', return_value=_Resp(live)):
            status, headers, body = self._get('/api/ai/monitor')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), json.loads(live))

    def test_ai_monitor_refuses_the_html_shell_an_unpatched_dashboard_returns(self):
        """An unknown /api path on the live dashboard answers 200 with the HTML shell: that is not a payload."""
        def fake(url, timeout=None):
            if url.endswith('/api/ai/monitor'):
                return _Resp(b'<!doctype html><html><body>shell</body></html>', 'text/html')
            raise AssertionError(f'the preview must not reach {url} for a monitor read')
        with patch('urllib.request.urlopen', side_effect=fake), \
                patch.object(self.preview.ai_monitor, 'request_live', lambda seconds=None: None), \
                patch.object(self.preview.ai_monitor, 'monitor_collect', lambda: None), \
                patch.object(self.preview.ai_monitor, 'monitor_snapshot', lambda: {'engine': None, 'error': 'Waiting for the first reading'}):
            status, _, body = self._get('/api/ai/monitor')
        self.assertEqual(status, 200)
        self.assertNotIn(b'<!doctype', body)
        self.assertEqual(json.loads(body)['error'], 'Waiting for the first reading')

    def test_ai_monitor_builds_the_payload_locally_before_the_patch_is_deployed(self):
        """The live dashboard 404s /api/ai/monitor until the patch ships, so the preview runs the collector here."""
        calls = []
        def fake(url, timeout=None):
            if url.endswith('/api/ai/monitor'):
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
            raise AssertionError(f'the preview must not reach {url} for a monitor read')
        with patch('urllib.request.urlopen', side_effect=fake), \
                patch.object(self.preview.ai_monitor, 'request_live', lambda seconds=None: calls.append('watch')), \
                patch.object(self.preview.ai_monitor, 'monitor_collect', lambda: calls.append('collect')), \
                patch.object(self.preview.ai_monitor, 'monitor_snapshot', lambda: {'engine': 'basalt', 'model': 'm'}):
            status, headers, body = self._get('/api/ai/monitor')
        self.assertEqual(status, 200)
        self.assertIn('application/json', headers.get('content-type', ''))
        self.assertEqual(json.loads(body), {'engine': 'basalt', 'model': 'm'})
        self.assertEqual(calls, ['watch', 'collect'])   # the same 'someone is watching' gate, then one collect

    # --- hashed static bundles (SPEC 2026-11-19 Part B) ---

    def test_static_app_assets_served_and_allowlist_rejects_the_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            self._with_base(folder)
            static = Path(folder) / 'static'
            static.mkdir()
            (static / ('app.' + 'a' * 12 + '.js')).write_text('console.log(1)')
            (static / ('app.' + 'b' * 12 + '.css')).write_text('a{color:red}')
            status, headers, body = self._get('/static/app.' + 'a' * 12 + '.js')
            self.assertEqual(status, 200)
            self.assertEqual(body, b'console.log(1)')
            self.assertEqual(headers.get('content-type'), 'application/javascript; charset=utf-8')
            status, headers, body = self._get('/static/app.' + 'b' * 12 + '.css')
            self.assertEqual(status, 200)
            self.assertEqual(headers.get('content-type'), 'text/css; charset=utf-8')
            for bad in ('/static/app.' + 'a' * 13 + '.js',      # 13 hex chars: outside the allowlist
                        '/static/app..%2F..%2Fetc%2Fpasswd',     # traversal
                        '/static/app.' + 'c' * 12 + '.html',     # wrong extension
                        '/static/app.' + 'c' * 12 + '.js'):      # valid shape, not on disk
                status, _, _ = self._get(bad)
                self.assertEqual(status, 404, bad)

    # --- 256-byte gzip floor (SPEC 2026-11-19 Part C) ---

    def test_gzip_floor_and_quality_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            self._with_base(folder)
            page = b'<html><body>tiny</body></html>'
            (Path(folder) / 'index.html').write_bytes(page)
            status, headers, body = self._get('/', {'Accept-Encoding': 'gzip'})
            self.assertEqual(status, 200)
            self.assertIsNone(headers.get('content-encoding'))  # 30 B < 256 B: gzipped it would grow
            self.assertEqual(body, page)
            big = b'<html>' + b'x' * 300 + b'</html>'
            (Path(folder) / 'index.html').write_bytes(big)
            status, headers, body = self._get('/', {'Accept-Encoding': 'gzip'})
            self.assertEqual(status, 200)
            self.assertEqual(headers.get('content-encoding'), 'gzip')
            self.assertEqual(gzip.decompress(body), big)
            status, headers, body = self._get('/', {'Accept-Encoding': 'gzip;q=0'})
            self.assertIsNone(headers.get('content-encoding'))  # q=0 is a refusal, even for a big body
            self.assertEqual(body, big)


if __name__ == '__main__':
    unittest.main()
