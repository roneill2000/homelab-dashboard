import ast
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from backend_patch import patch_actions, patch_action_hardening, patch_nightly_fine
import qwen_proxy as real_qwen_proxy
from backend_patch import (patch_widget_more, patch_widget_basalt, patch_widget_dns, patch_widget_cloud, patch_backend,
                           patch_widget_model_label,
                           patch_compression, patch_fonts, patch_hardening, patch_widget, patch_ai_live, patch_ai_queue,
                           patch_inline_safe, patch_jellyfin_auth, patch_speedtest_latest_completed, patch_speedtest_time,
                           patch_gzip_json, patch_storage_sections, patch_audit_fixes, patch_ai_monitor,
                           patch_widget_basalt_flash, WIDGET_BASALT_ENGINES, WIDGET_BASALT_INK_ONLY, patch_widget_minecraft_stopped)

FIXTURE = '''
import time
TELEMETRY = {'pve': {}, 'unraid': {}, 'scrutiny': {}, 'media': {'radarr': {'online': True, 'movies': 99}}, 'pihole': {'primary': {}, 'secondary': {}}, 'services': {}}
SECRET = 'fixture-do-not-log-123'
def poll_proxmox():
    try:
        cpu_temp = 62
        nvme_temp = 39
        scratch_pct = 3.0
        try:
            sensors = fetch_sensors()
            for s in sensors:
                cpu_temp = round(float(s.get('value', 62)))
        except Exception:
            pass
        TELEMETRY['pve'] = {'online': True, 'cpu_temp': cpu_temp, 'nvme_temp': nvme_temp, 'scratch_pct': scratch_pct}
    except Exception:
        TELEMETRY['pve']['online'] = False

def poll_unraid_and_scrutiny():
    dev = {}
    TELEMETRY['scrutiny'] = {'online': True, 'drives': [{'healthy': dev.get('device_status', 0) == 0}]}

def poll_dns_and_speed():
    if dns_primary:
        TELEMETRY['pihole']['primary'] = {'online': True, 'blocking': dns_primary['blocking']}
        TELEMETRY['pihole']['blocking'] = dns_primary['blocking']
    else:
        TELEMETRY['pihole']['primary']['online'] = False
    if dns_secondary:
        TELEMETRY['pihole']['secondary'] = {'online': True, 'blocking': dns_secondary['blocking']}
    else:
        TELEMETRY['pihole']['secondary']['online'] = False

def poll_media_and_syslog():
    if media_ok:
        TELEMETRY['media']['radarr'] = {'online': True, 'movies': 3, 'queue': 0}
    else:
        TELEMETRY['media']['radarr']['online'] = False

def poll_network_and_matrix():
    TELEMETRY['services'] = {'router': True}

def action_handler():
    return SECRET
'''


class BackendPatchTests(unittest.TestCase):
    def context(self):
        source = patch_backend(FIXTURE)
        namespace = {'STATE_LOCK': threading.Lock(), 'fetch_sensors': lambda: [], 'media_ok': True}
        exec(compile(source, '<fixture>', 'exec'), namespace)
        return source, namespace

    def test_idempotence_and_unrelated_actions(self):
        source, ctx = self.context()
        self.assertEqual(patch_backend(source), source)
        self.assertTrue(patch_backend('#!/usr/bin/python3\n' + FIXTURE).startswith('#!/usr/bin/python3\n'))
        self.assertEqual(ctx['action_handler'](), 'fixture-do-not-log-123')
        original = ast.parse(FIXTURE)
        updated = ast.parse(source)
        action = lambda t: next(n for n in t.body if isinstance(n, ast.FunctionDef) and n.name == 'action_handler')
        self.assertEqual(ast.dump(action(original)), ast.dump(action(updated)))

    def test_absent_sensors_and_missing_health_are_unknown(self):
        _, ctx = self.context()
        ctx['poll_proxmox']()
        pve = ctx['TELEMETRY']['pve']
        self.assertIsNone(pve['cpu_temp'])
        self.assertIsNone(pve['nvme_temp'])
        self.assertIsNone(pve['scratch_pct'])
        ctx['fetch_sensors'] = lambda: [{'value': None}]
        ctx['poll_proxmox']()
        self.assertIsNone(ctx['TELEMETRY']['pve']['cpu_temp'])
        ctx['fetch_sensors'] = lambda: [{'value': '73.2'}]
        ctx['poll_proxmox']()
        self.assertEqual(ctx['TELEMETRY']['pve']['cpu_temp'], 73)
        ctx['poll_unraid_and_scrutiny']()
        self.assertIsNone(ctx['TELEMETRY']['scrutiny']['drives'][0]['healthy'])

    def test_failure_preserves_last_success_and_values(self):
        _, ctx = self.context()
        with patch('time.time', return_value=100):
            ctx['poll_media_and_syslog']()
        self.assertNotIn('radarr', ctx['TELEMETRY']['media'])
        first = ctx['TELEMETRY']['media']['readarr']
        self.assertEqual(first['books'], 3)
        self.assertEqual(first['last_success_at'], 100)
        ctx['media_ok'] = False
        with patch('time.time', return_value=200):
            ctx['poll_media_and_syslog']()
        latest = ctx['TELEMETRY']['media']['readarr']
        self.assertEqual(latest['books'], 3)
        self.assertEqual(latest['last_success_at'], 100)
        self.assertEqual(latest['last_attempt_at'], 200)
        self.assertFalse(latest['online'])
        self.assertEqual(latest['error'], 'Source poll failed')

    def test_dns_requires_consistent_available_nodes(self):
        _, ctx = self.context()
        ctx.update(dns_primary={'blocking': True}, dns_secondary={'blocking': False})
        ctx['poll_dns_and_speed']()
        dns = ctx['TELEMETRY']['pihole']
        self.assertIsNone(dns['blocking'])
        self.assertEqual(dns['status'], 'mixed')
        ctx['dns_secondary'] = {'blocking': True}
        with patch('time.time', return_value=100):
            ctx['poll_dns_and_speed']()
        self.assertTrue(ctx['TELEMETRY']['pihole']['blocking'])
        ctx['dns_secondary'] = None
        with patch('time.time', return_value=200):
            ctx['poll_dns_and_speed']()
        dns = ctx['TELEMETRY']['pihole']
        self.assertIsNone(dns['blocking'])
        self.assertFalse(dns['online'])
        self.assertEqual(dns['last_success_at'], 100)
        self.assertEqual(dns['secondary']['last_success_at'], 100)
        self.assertEqual(dns['status'], 'unknown')

    def test_source_shape_drift_fails_before_mutation(self):
        with self.assertRaises(ValueError):
            patch_backend('def poll_proxmox(): pass\n')


class JellyfinAuthTests(unittest.TestCase):
    def test_header_rewritten_once_and_idempotent(self):
        src = "def task_jellyfin():\n    jf_hdr = {'X-Emby-Token': '" + 'a' * 32 + "'}\n"
        out = patch_jellyfin_auth(src)
        self.assertIn("{'Authorization': 'MediaBrowser Token=\"" + 'a' * 32 + "\"'}", out)
        self.assertNotIn('X-Emby-Token', out)
        self.assertEqual(patch_jellyfin_auth(out), out)
        with self.assertRaises(ValueError):
            patch_jellyfin_auth('def task_jellyfin(): pass\n')


class SpeedtestTests(unittest.TestCase):
    SRC = ("def poll():\n    try:\n        st = fetch_json('http://192.168.0.14/api/v1/results/latest', headers={'Authorization': 'Bearer x', 'Accept': 'application/json'}).get('data', {})\n"
           "        return st.get('download_bits')\n    except Exception:\n        return 'unavailable'\n")

    def run_with(self, results):
        ns = {'fetch_json': lambda url, headers=None: {'data': results}}
        exec(compile(patch_speedtest_latest_completed(self.SRC), 't', 'exec'), ns)
        return ns['poll']()

    def test_skips_failed_and_never_invents_zero(self):
        self.assertEqual(self.run_with([{'status': 'failed'}, {'status': 'completed', 'download_bits': 2343}]), 2343)
        self.assertEqual(self.run_with([{'status': 'failed'}]), 'unavailable')
        out = patch_speedtest_latest_completed(self.SRC)
        self.assertEqual(patch_speedtest_latest_completed(out), out)


class SpeedtestTimeTests(unittest.TestCase):
    def test_tested_at_added_once(self):
        src = "x = {'server': st.get('data', {}).get('server', {}).get('name', 'Comcast')}\n"
        out = patch_speedtest_time(src)
        self.assertIn("'tested_at': st.get('created_at')", out)
        self.assertEqual(patch_speedtest_time(out), out)


class CompressionTests(unittest.TestCase):
    SRC = ('from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n'
           'PAGE = "<html>" + "x" * 5000 + "</html>"\n'
           'BUNDLE = b"var react = 1;" * 500\n'
           'class DashboardHandler(BaseHTTPRequestHandler):\n'
           '    def log_message(self, format, *args):\n'
           '        pass\n'
           '    def do_GET(self):\n'
           '        if self.path == "/static/react.js":\n'
           '            if True:\n'
           '                body = BUNDLE\n'
           '                self.send_response(200)\n'
           '                self.send_header("Content-Type", "application/javascript; charset=utf-8")\n'
           '                self.send_header("Cache-Control", "public, max-age=86400")\n'
           '                self.end_headers()\n'
           '                self.wfile.write(body)\n'
           '        else:\n'
           '            body = PAGE.encode("utf-8")\n'
           '            self.send_response(200)\n'
           '            self.send_header("Content-Type", "text/html; charset=utf-8")\n'
           '            self.send_header("Cache-Control", "no-cache")\n'
           '            self.end_headers()\n'
           '            self.wfile.write(body)\n')

    def serve(self):
        import http.client
        ns = {}
        exec(compile(patch_compression(self.SRC), 'compression', 'exec'), ns)
        server = ns['ThreadingHTTPServer'](('127.0.0.1', 0), ns['DashboardHandler'])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def get(path, **headers):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1])
            conn.request('GET', path, headers=headers)
            r = conn.getresponse()
            return r, r.read()
        return get

    def test_page_gzipped_only_when_accepted_and_never_cached(self):
        import gzip
        get = self.serve()
        r, body = get('/', **{'Accept-Encoding': 'gzip, deflate, br'})
        self.assertEqual(r.getheader('Content-Encoding'), 'gzip')
        self.assertEqual(r.getheader('Cache-Control'), 'no-cache')
        self.assertIsNone(r.getheader('ETag'))
        self.assertEqual(gzip.decompress(body).decode(), '<html>' + 'x' * 5000 + '</html>')
        r, body = get('/')
        self.assertIsNone(r.getheader('Content-Encoding'))
        self.assertTrue(body.startswith(b'<html>'))

    def test_bundle_revalidates_with_304(self):
        get = self.serve()
        r, _ = get('/static/react.js', **{'Accept-Encoding': 'gzip'})
        etag = r.getheader('ETag')
        self.assertTrue(etag.endswith('-gz"'))
        r, body = get('/static/react.js', **{'Accept-Encoding': 'gzip', 'If-None-Match': etag})
        self.assertEqual((r.status, body), (304, b''))
        r, body = get('/static/react.js', **{'If-None-Match': etag})
        self.assertEqual(r.status, 304)
        r, body = get('/static/react.js', **{'If-None-Match': '"stale"'})
        self.assertEqual((r.status, body[:13]), (200, b'var react = 1'))

    def test_idempotent_and_refuses_drifted_source(self):
        out = patch_compression(self.SRC)
        self.assertEqual(patch_compression(out), out)
        with self.assertRaises(ValueError):
            patch_compression('class DashboardHandler(BaseHTTPRequestHandler):\n    pass\n')


class InlineSafeTests(unittest.TestCase):
    PAGE = ('<!doctype html><html><head><title>x</title></head><body><script src="/static/react.js"></script>'
            '<script>/*__INITIAL_TELEMETRY_SLOT__*/</script><script>app()</script></body></html>')
    SRC = ('import json\n'
           'def render(INDEX_HTML, TELEMETRY):\n'
           '    if True:\n'
           '        if True:\n'
           '            initial_json = json.dumps(TELEMETRY)\n'
           '            rendered = INDEX_HTML.replace(\n'
           '                "/*__INITIAL_TELEMETRY_SLOT__*/",\n'
           '                f"window.__INITIAL_TELEMETRY__ = {initial_json};"\n'
           '            )\n'
           '            return rendered\n')

    def render(self, telemetry):
        ns = {}
        exec(compile(patch_inline_safe(self.SRC), 'inline', 'exec'), ns)
        return ns['render'](self.PAGE, telemetry)

    def test_hostile_log_line_cannot_close_the_script(self):
        import json, re
        msg = 'segfault at 0 </script><script>steal()</script> & \u2028 <!--'
        out = self.render({'syslog': {'latest_event': {'msg': msg}}})
        self.assertNotIn('steal()</script>', out)
        self.assertEqual(out.lower().count('</script'), 3)
        data = re.search(r'window.__INITIAL_TELEMETRY__ = (.*?);</script>', out).group(1)
        self.assertEqual(json.loads(data)['syslog']['latest_event']['msg'], msg)

    def test_every_page_script_gets_this_response_nonce_and_csp(self):
        import re
        out = self.render({})
        nonce = re.search(r"script-src 'nonce-([^']+)'", out).group(1)
        self.assertEqual(len(re.findall('<script nonce="' + re.escape(nonce) + '"', out)), 3)
        self.assertNotIn('<script>', out)
        self.assertLess(out.index('Content-Security-Policy'), out.index('<script'))
        self.assertNotEqual(nonce, re.search(r"nonce-([^']+)'", self.render({})).group(1))

    def test_idempotent_and_refuses_drifted_source(self):
        out = patch_inline_safe(self.SRC)
        self.assertEqual(patch_inline_safe(out), out)
        with self.assertRaises(ValueError):
            patch_inline_safe('def render(): pass\n')


class HardeningTests(unittest.TestCase):
    SRC = CompressionTests.SRC + ('    def do_POST(self):\n'
                                  '        self.send_response(204)\n'
                                  '        self.end_headers()\n')

    def serve(self):
        import http.client
        ns = {}
        exec(compile(patch_hardening(patch_compression(self.SRC)), 'hardening', 'exec'), ns)
        self.assertEqual(ns['DashboardHandler'].timeout, 60)
        server = ns['ThreadingHTTPServer'](('127.0.0.1', 0), ns['DashboardHandler'])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def req(method, path, host):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1])
            conn.putrequest(method, path, skip_host=True)
            conn.putheader('Host', host)
            conn.endheaders()
            r = conn.getresponse()
            return r, r.read()
        return req

    def test_page_cannot_be_framed(self):
        req = self.serve()
        r, _ = req('GET', '/', '192.168.0.2')
        self.assertEqual(r.getheader('X-Frame-Options'), 'DENY')
        self.assertEqual(r.getheader('Content-Security-Policy'), "frame-ancestors 'none'")

    def test_rebinding_hosts_refused_lan_names_allowed(self):
        req = self.serve()
        for host in ('192.168.0.2', '192.168.0.2:80', 'home.lan', 'homepage', 'localhost:8799', '127.0.0.1'):
            self.assertEqual(req('GET', '/', host)[0].status, 200, host)
        for host in ('evil.example', 'attacker.com:80', '8.8.8.8', 'home.lan.evil.example', '[abc', '[::1'):
            self.assertEqual(req('GET', '/', host)[0].status, 421, host)
            self.assertEqual(req('POST', '/api/action/x', host)[0].status, 421, host)

    def test_idempotent_and_refuses_drifted_source(self):
        once = patch_hardening(patch_compression(self.SRC))
        self.assertEqual(patch_hardening(once), once)
        with self.assertRaises(ValueError):
            patch_hardening('class DashboardHandler(BaseHTTPRequestHandler):\n    pass\n')


class FontsTests(unittest.TestCase):
    # The live backend imports os and re at module level; the injected routes rely on that.
    SRC = ('import os, re\n'
           'from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n'
           'class DashboardHandler(BaseHTTPRequestHandler):\n'
           '    def log_message(self, format, *args):\n'
           '        pass\n'
           '    def _dashboard_send(self, body, ctype, cache, etag=None):\n'
           '        self.send_response(200)\n'
           '        self.send_header("Content-Type", ctype)\n'
           '        self.send_header("Cache-Control", cache)\n'
           '        self.end_headers()\n'
           '        self.wfile.write(body)\n'
           '    def do_GET(self):\n'
           '        if self.path == "/x":\n'
           '            pass\n'
           '        elif self.path in ("/static/react.js", "/static/react-dom.js"):\n'
           '            self.send_error(404)\n'
           '        else:\n'
           '            self.send_error(404)\n')

    def serve(self, fonts_dir):
        import http.client, os
        os.environ['HOMELAB_FONTS_DIR'] = fonts_dir
        self.addCleanup(os.environ.pop, 'HOMELAB_FONTS_DIR', None)
        ns = {'_dashboard_etag': lambda b: '"e"'}
        exec(compile(patch_fonts(self.SRC), 'fonts', 'exec'), ns)
        server = ns['ThreadingHTTPServer'](('127.0.0.1', 0), ns['DashboardHandler'])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def get(path):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1])
            conn.request('GET', path)
            r = conn.getresponse()
            return r, r.read()
        return get

    def test_serves_allowlisted_woff2_and_refuses_everything_else(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as root:
            fonts = os.path.join(root, 'fonts'); os.mkdir(fonts)
            open(os.path.join(fonts, 'roboto-flex-latin-abc123.woff2'), 'wb').write(b'wOF2-font')
            open(os.path.join(root, 'secret.woff2'), 'wb').write(b'SECRET')
            get = self.serve(fonts)
            r, body = get('/static/fonts/roboto-flex-latin-abc123.woff2')
            self.assertEqual((r.status, body, r.getheader('Content-Type')), (200, b'wOF2-font', 'font/woff2'))
            self.assertIn('immutable', r.getheader('Cache-Control'))
            for bad in ('/static/fonts/../secret.woff2', '/static/fonts/..%2Fsecret.woff2', '/static/fonts/Roboto.woff2',
                        '/static/fonts/x.ttf', '/static/fonts/missing.woff2'):
                r, body = get(bad)
                self.assertEqual(r.status, 404, bad)
                self.assertNotIn(b'SECRET', body)

    def test_idempotent_and_refuses_drifted_source(self):
        out = patch_fonts(self.SRC)
        self.assertEqual(patch_fonts(out), out)
        with self.assertRaises(ValueError):
            patch_fonts('class DashboardHandler: pass\n')


class StaticRoutesShadowTests(unittest.TestCase):
    """Regression for the 19 Nov outage: an injected route did `import re, os` inside do_GET, which made `os` a
    local of the whole function, so the react.js branch (which uses os) raised UnboundLocalError and the page
    never loaded React. Shape mirrors the live handler: module-level imports, react.js branch using os."""
    SRC = ('import os, re\n'
           'from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n'
           'STATIC_DIR = os.environ["T_STATIC"]\n'
           'class DashboardHandler(BaseHTTPRequestHandler):\n'
           '    def log_message(self, format, *args):\n'
           '        pass\n'
           '    def _dashboard_send(self, body, ctype, cache, etag=None):\n'
           '        self.send_response(200)\n'
           '        self.send_header("Content-Type", ctype)\n'
           '        self.end_headers()\n'
           '        self.wfile.write(body)\n'
           '    def do_GET(self):\n'
           '        if self.path == "/x":\n'
           '            pass\n'
           '        elif self.path in ("/static/react.js", "/static/react-dom.js"):\n'
           '            fpath = os.path.join(STATIC_DIR, "react.js")\n'
           '            self._dashboard_send(open(fpath, "rb").read(), "application/javascript", "x")\n'
           '        else:\n'
           '            self.send_error(404)\n')

    def test_patched_handler_never_shadows_module_names(self):
        import http.client
        from backend_patch import patch_static_assets
        src = patch_static_assets(patch_fonts(self.SRC))
        tree = ast.parse(src)
        do_get = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'do_GET')
        local_imports = [a.asname or a.name for n in ast.walk(do_get) if isinstance(n, (ast.Import, ast.ImportFrom))
                         for a in n.names]
        self.assertEqual(local_imports, [], 'imports inside do_GET shadow module names for the whole function')
        with tempfile.TemporaryDirectory() as root:
            open(os.path.join(root, 'react.js'), 'wb').write(b'REACT')
            open(os.path.join(root, 'app.' + 'a' * 12 + '.js'), 'wb').write(b'BUNDLE')
            env = {'T_STATIC': root, 'HOMELAB_STATIC_DIR': root, 'HOMELAB_FONTS_DIR': root}
            with patch.dict(os.environ, env):
                ns = {'_dashboard_etag': lambda b: '"e"'}
                exec(compile(src, 'static', 'exec'), ns)
                server = ns['ThreadingHTTPServer'](('127.0.0.1', 0), ns['DashboardHandler'])
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.shutdown)
                for path, want in (('/static/react.js', b'REACT'), ('/static/app.' + 'a' * 12 + '.js', b'BUNDLE')):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1])
                    conn.request('GET', path)
                    r = conn.getresponse()
                    self.assertEqual((r.status, r.read()), (200, want), path)


class WidgetTests(unittest.TestCase):
    SRC = ('import json, threading\n'
           'STATE_LOCK = threading.Lock()\n'
           'TELEMETRY = {}\n'
           'class DashboardHandler(BaseHTTPRequestHandler):\n'
           '    def do_GET(self):\n'
           '        if self.path.startswith("/api/telemetry"):\n'
           '            pass\n')

    def summary(self, telemetry, ids, desktop=None, gpu=None, backup='OK', now=1000, ink=None, updates=None,
              flash=None, qwen4=None, nemo=None):
        import json, sys, types
        from unittest.mock import mock_open
        ai = types.ModuleType('ai_monitor')
        ai.snapshot = lambda: {'desktop': desktop or {'online': False}, 'ink': ink or {'online': False},
                               'flash': flash or {'online': False},
                               'qwen4': qwen4 or {'online': False},
                               'nemo': nemo or {'online': False}}
        ai._pc_gpu = {'latest': gpu}
        ai.pc_gpu_poll = lambda t: None
        sm = types.ModuleType('storage_monitor')
        sm.snapshot = lambda w: {'activity': {'recovery': {'backup': {'latest': {'status': backup}}}}}
        ns = {'BaseHTTPRequestHandler': object}
        src = patch_widget_more(patch_widget_minecraft_stopped(patch_widget_basalt_flash(patch_widget_basalt(
            patch_widget_dns(patch_widget(self.SRC))))))   # the same chain deploy.py runs
        exec(compile(src, 'widget', 'exec'), ns)
        ns['TELEMETRY'].update(telemetry)
        up = types.ModuleType('update_proxy'); up.status = (lambda: updates) if updates is not None else (lambda: (_ for _ in ()).throw(RuntimeError('ssh')))
        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), patch('builtins.open', mock_open(read_data=json.dumps(ids))):
            return ns['_dashboard_widget_summary'](now=now)

    def base(self, **over):
        t = {'updated_at': 990, 'services': {'router': True, 'kuma': True, 'last_success_at': 990},
             'pve': {'online': True, 'last_success_at': 990}, 'pihole': {'status': 'protected'},
             'media': {'sabnzbd': {'online': True, 'speed': '0.00 KB/s', 'queue': 0, 'last_success_at': 990}},
             'scrutiny': {'online': True, 'drives': [{'healthy': True}], 'last_success_at': 990},
             'syslog': {'online': True, 'errors_24h': 0, 'last_success_at': 990}}
        t.update(over)
        return t

    def test_quiet_day_pc_off_downloads_idle_no_problems(self):
        s = self.summary(self.base(), ['router', 'kuma', 'pve', 'files'])
        self.assertEqual((s['pc']['state'], s['headline'], s['downloads']['state'], s['problems'], s['status']),
                         ('off', 'PC asleep or off', 'idle', [], 'all_up'))
        self.assertEqual((s['services_up'], s['services_known']), (3, 3))

    def test_model_loaded_downloads_active_and_every_problem_source(self):
        t = self.base(media={'sabnzbd': {'online': True, 'speed': '42.1 MB/s', 'queue': 3, 'last_success_at': 990}},
                      scrutiny={'online': True, 'drives': [{'healthy': False}], 'last_success_at': 990},
                      syslog={'online': True, 'errors_24h': 2, 'last_success_at': 990}, pihole={'status': 'paused'})
        t['services'] = {**t['services'], 'kuma': False}
        desk = {'online': True, 'last_success_at': 995, 'models': [{'id': 'qwen', 'state': 'loaded'}], 'is_active': False}
        gpu = {'power_w': 164.2, 'temperature_c': 62, 'utilization_pct': 97, 'vram_used_mib': 15000, 'vram_total_mib': 16303, 'observed_at': 990}
        s = self.summary(t, ['router', 'kuma'], desktop=desk, gpu=gpu, backup='ERROR')
        self.assertEqual((s['pc']['state'], s['pc']['model'], s['pc']['gpu']['power_w']), ('model_loaded', 'qwen', 164.2))
        self.assertEqual((s['downloads']['state'], s['downloads']['speed'], s['downloads']['queue']), ('active', '42.1 MB/s', 3))
        self.assertEqual(s['problems'], ['1 service down', 'DNS blocking paused', 'Drive health warning', '2 log errors', 'Backup job failed'])
        self.assertEqual(s['status'], 'attention')

    def test_a_loaded_flash_smart_is_the_widget_pc_model_too(self):
        # B2 place 1: /api/widget builds pc.model from the model lists of the sources it knows. Flash Smart runs on
        # :8090, which llama-server's model list never shows, so without the 'flash' source the widget says the PC
        # holds nothing while Flash Smart is loaded.
        desk = {'online': True, 'last_success_at': 995, 'models': [{'id': 'gemma', 'state': 'unloaded'}],
                'is_active': False}
        loaded = {'id': 'qwen3.8-flash-smart-basalt', 'state': 'loaded', 'context_tokens': 131072}
        s = self.summary(self.base(), ['router', 'kuma'], desktop=desk,
                         flash={'online': True, 'last_success_at': 995, 'loaded': True, 'models': [loaded]})
        self.assertEqual((s['pc']['state'], s['pc']['model']),
                         ('model_loaded', 'qwen3.8-flash-smart-basalt'))
        # a stale flash source adds nothing, and Qwen4 alone still works
        s = self.summary(self.base(), ['router', 'kuma'], desktop=desk,
                         flash={'online': True, 'last_success_at': 900, 'models': [loaded]})
        self.assertIsNone(s['pc']['model'])
        s = self.summary(self.base(), ['router', 'kuma'], desktop=desk,
                         qwen4={'online': True, 'last_success_at': 995, 'models': [
                             {'id': 'qwen4-35b-a3b', 'state': 'loaded'}]})
        self.assertEqual(s['pc']['model'], 'qwen4-35b-a3b')

    def test_dns_state_for_the_quick_settings_tile(self):
        on = self.summary(self.base(pihole={'status': 'protected', 'blocking': True, 'timer': None}), ['router'])
        self.assertEqual(on['dns'], {'status': 'protected', 'blocking': True, 'seconds_left': None})
        paused = self.summary(self.base(pihole={'status': 'paused', 'blocking': False, 'timer': 241.6}), ['router'])
        self.assertEqual(paused['dns'], {'status': 'paused', 'blocking': False, 'seconds_left': 241})
        stale = self.summary(self.base(updated_at=900, pihole={'status': 'paused', 'blocking': False, 'timer': 60}), ['router'])
        self.assertEqual(stale['dns'], {'status': 'unknown', 'blocking': None, 'seconds_left': None})  # old data never shows as On
        src = patch_widget_dns(patch_widget(self.SRC))
        self.assertEqual(patch_widget_dns(src), src)  # idempotent

    def test_stale_readings_are_a_problem_never_zeros(self):
        s = self.summary(self.base(updated_at=900), ['router', 'pve'])
        self.assertEqual(s['problems'][0], 'No fresh readings')
        self.assertIsNone(s['services_up'])
        s = self.summary(self.base(media={'sabnzbd': {'online': True, 'queue': 0, 'last_success_at': 900}}), ['router'])
        self.assertEqual((s['downloads']['state'], s['downloads']['queue']), ('unknown', None))
        old_gpu = {'power_w': 100, 'observed_at': 800}
        s = self.summary(self.base(), ['router'], desktop={'online': True, 'last_success_at': 995, 'models': []}, gpu=old_gpu)
        self.assertEqual((s['pc']['state'], s['pc']['gpu']), ('idle', None))


    def test_status_first_blocks_storage_network_media_updates(self):
        t = self.base(unraid={'online': True, 'array_pct': 69.0, 'array_free_tb': 1.24, 'cache_pct': 22.1, 'last_success_at': 990},
                      speedtest={'online': True, 'dl': 2342.7, 'ul': 297.9, 'ping': 10.7, 'last_success_at': 990},
                      pihole={'status': 'protected', 'blocking': True, 'pct': 4.4, 'online': True, 'last_success_at': 990})
        t['media'] = {**t['media'], 'jellyfin': {'online': True, 'last_success_at': 990, 'now_playing': [
            {'title': 'Tomorrow', 'series': 'The Bear', 'season': 3, 'episode': 2, 'user': 'ryan', 'paused': False, 'progress': 0.4}]}}
        upd = {'items': [{'state': 'pending'}, {'state': 'current'}, {'state': 'pending'}], 'checked_at': 900}
        s = self.summary(t, ['router'], updates=upd)
        self.assertEqual(s['storage'], {'array_pct': 69.0, 'array_free_tb': 1.24, 'cache_pct': 22.1, 'drives_ok': True})
        self.assertEqual(s['network'], {'down_mbps': 2342.7, 'up_mbps': 297.9, 'ping_ms': 10.7, 'dns_blocked_pct': 4.4})
        self.assertEqual(s['media'], {'streams': 1, 'now_playing': {'title': 'The Bear', 'episode': 'S3E2', 'user': 'ryan', 'paused': False, 'progress': 0.4}})
        self.assertEqual(s['updates'], {'pending': 2, 'checked_at': 900})
        # Missing or stale sources are null, never zeros; an unreachable update runner leaves updates null.
        bare = self.summary(self.base(updated_at=900), ['router'])
        self.assertEqual((bare['storage'], bare['media'], bare['updates'], bare['network']['down_mbps']), (None, None, None, None))
        bad_drive = self.summary(self.base(unraid={'online': True, 'array_pct': 50, 'last_success_at': 990},
                                           scrutiny={'online': True, 'drives': [{'healthy': False}], 'last_success_at': 990}), ['router'])
        self.assertIs(bad_drive['storage']['drives_ok'], False)
        src = patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(self.SRC))))
        self.assertEqual(patch_widget_more(src), src)
        with self.assertRaises(ValueError):
            patch_widget_more('class DashboardHandler: pass\n')

    def test_loaded_nemobasalt_counts_as_the_pc_model(self):
        desk = {'online': True, 'last_success_at': 995, 'models': [{'id': 'qwen', 'state': 'unloaded'}], 'is_active': False}
        st = {'online': True, 'last_success_at': 995, 'loaded': True, 'model': 'nemochonk-nano-95b'}
        s = self.summary(self.base(), ['router'], desktop=desk, nemo=st)
        self.assertEqual((s['pc']['state'], s['pc']['model'], s['headline']), ('model_loaded', 'nemochonk-nano-95b', 'Model loaded'))
        # Unloaded, stale or unreachable NemoChonk leaves the PC idle; a PC that is off stays off.
        for bad in ({**st, 'loaded': False}, {**st, 'last_success_at': 900}, {**st, 'online': False}):
            self.assertEqual(self.summary(self.base(), ['router'], desktop=desk, nemo=bad)['pc']['state'], 'idle')
        self.assertEqual(self.summary(self.base(), ['router'], nemo=st)['pc']['state'], 'off')
        # A loaded llama model wins (never both), and the patch is idempotent and refuses drift.
        both = {**desk, 'models': [{'id': 'qwen', 'state': 'loaded'}]}
        self.assertEqual(self.summary(self.base(), ['router'], desktop=both, nemo=st)['pc']['model'], 'qwen')
        src = patch_widget_basalt(patch_widget(self.SRC))
        self.assertEqual(patch_widget_basalt(src), src)
        with self.assertRaises(ValueError):
            patch_widget_basalt('class DashboardHandler: pass\n')

    def test_model_label_and_ai_paused_from_model_names_json(self):
        import sys
        ai = types.ModuleType('ai_monitor')
        ai.snapshot = lambda: {'desktop': {'online': True, 'last_success_at': 995, 'models': [{'id': 'qwen3.8-27b', 'state': 'loaded'}], 'is_active': False}}
        ai._pc_gpu = {'latest': None}
        ai.pc_gpu_poll = lambda t: None
        ai.pause_snapshot = lambda: {'manual_paused': True, 'manual_pause_since': 900, 'game_paused': False}
        sm = types.ModuleType('storage_monitor')
        sm.snapshot = lambda w: {'activity': {'recovery': {'backup': {'latest': {'status': 'OK'}}}}}
        up = types.ModuleType('update_proxy')
        up.status = lambda: (_ for _ in ()).throw(RuntimeError('ssh'))
        ns = {'BaseHTTPRequestHandler': object}
        exec(compile(patch_widget_model_label(patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(self.SRC))))), 'widget', 'exec'), ns)
        ns['TELEMETRY'].update(self.base())

        def fake_open(path, *a, **k):
            if str(path).endswith('model-names.json'):
                return io.StringIO(json.dumps({'qwen3.8-27b': 'Qwen3.8 27B'}))
            return io.StringIO(json.dumps(['router']))

        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), patch('builtins.open', fake_open):
            s = ns['_dashboard_widget_summary'](now=1000)
        self.assertEqual((s['pc']['model'], s['pc']['model_label']), ('qwen3.8-27b', 'Qwen3.8 27B'))
        self.assertTrue(s['ai_paused'])
        # Unknown ids fall back to the id itself; a not-paused state is still read out.
        ai.pause_snapshot = lambda: {'manual_paused': False, 'manual_pause_since': None, 'game_paused': False}
        ai.snapshot = lambda: {'desktop': {'online': True, 'last_success_at': 995, 'models': [{'id': 'mystery-9', 'state': 'loaded'}], 'is_active': False}}
        ns['TELEMETRY'].update(self.base())
        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), patch('builtins.open', fake_open):
            s = ns['_dashboard_widget_summary'](now=1000)
        self.assertEqual(s['pc']['model_label'], 'mystery-9')
        self.assertFalse(s['ai_paused'])

    def test_model_label_patch_idempotent_and_refuses_drift(self):
        src = patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(self.SRC))))
        out = patch_widget_model_label(src)
        self.assertIn('model-names.json', out)
        self.assertIn("'ai_paused'", out)
        self.assertEqual(patch_widget_model_label(out), out)
        with self.assertRaises(ValueError):
            patch_widget_model_label('class DashboardHandler: pass\n')

    def test_upgrades_v1_in_place_idempotent_and_refuses_drift(self):
        v1 = self.SRC.replace('class DashboardHandler', '# HOMELAB_WIDGET_V1\ndef _dashboard_widget_summary(now=None):\n    return {}\n\nclass DashboardHandler')
        out = patch_widget(v1)
        self.assertNotIn('WIDGET_V1', out); self.assertIn('WIDGET_V2', out); self.assertIn("'pc': pc", out)
        self.assertEqual(patch_widget(out), out)
        with self.assertRaises(ValueError):
            patch_widget('class DashboardHandler(BaseHTTPRequestHandler):\n    pass\n')

class AiLiveTests(unittest.TestCase):
    def test_route_added_once_and_refuses_drift(self):
        src = 'class H:\n    def do_GET(self):\n        if self.path.startswith("/api/telemetry"):\n            pass\n'
        out = patch_ai_live(src)
        self.assertIn('"/api/ai/live"', out)
        self.assertEqual(patch_ai_live(out), out)
        with self.assertRaises(ValueError):
            patch_ai_live('class H: pass\n')


class AiQueueTests(unittest.TestCase):
    def test_route_added_once_idempotent_and_refuses_drift(self):
        src = 'class H:\n    def do_GET(self):\n        if self.path.startswith("/api/telemetry"):\n            pass\n'
        out = patch_ai_queue(src)
        self.assertIn('"/api/ai/queue"', out)
        self.assertIn('127.0.0.1:8000/queue/status', out)
        self.assertEqual(patch_ai_queue(out), out)
        # the regression this pins (14 Nov deploy): the marker comment joined the next line and commented out
        # the /api/telemetry route (the live API silently served the HTML shell). The route line must stay whole.
        self.assertIn('\n        if self.path.startswith("/api/telemetry"):\n', out)
        with self.assertRaises(ValueError):
            patch_ai_queue('class H: pass\n')

    def test_repairs_the_joined_marker_comment(self):
        # The 14 Nov deploy commented out the live telemetry route (marker joined that line). The patcher must
        # split it back on the next deploy instead of skipping (the marker guard would otherwise hide the damage).
        broken = ('class H:\n    def do_GET(self):\n'
                  '        if self.path == "/api/ai/queue":\n            pass\n'
                  '# HOMELAB_AI_QUEUE_V1        if self.path.startswith("/api/telemetry"):\n            pass\n')
        out = patch_ai_queue(broken)
        self.assertIn('\n        if self.path.startswith("/api/telemetry"):', out)
        self.assertIn('# HOMELAB_AI_QUEUE_V1\n', out)
        self.assertEqual(patch_ai_queue(out), out)

    def test_coexists_with_ai_live(self):
        src = 'class H:\n    def do_GET(self):\n        if self.path.startswith("/api/telemetry"):\n            pass\n'
        out = patch_ai_queue(patch_ai_live(src))
        self.assertIn('"/api/ai/live"', out)
        self.assertIn('"/api/ai/queue"', out)
        self.assertEqual(patch_ai_queue(patch_ai_live(out)), out)


class AiMonitorPatchTests(unittest.TestCase):
    """GET /api/ai/monitor (SPEC 2026-12-02 Part B.3): the route only says someone is watching and returns the
    payload the collector cached; it must never fetch on the request path."""

    SRC = ('class H:\n    def do_GET(self):\n        if self.path.startswith("/api/telemetry"):\n            pass\n')

    def test_route_added_once_and_refuses_drift(self):
        out = patch_ai_monitor(self.SRC)
        self.assertIn('if self.path == "/api/ai/monitor":', out)
        self.assertIn('ai_monitor.request_live()', out)          # the 'someone is watching' gate
        self.assertIn('ai_monitor.monitor_snapshot()', out)      # the cached payload, no read here
        self.assertIn('"no-store"', out)
        self.assertEqual(patch_ai_monitor(out), out)
        with self.assertRaises(ValueError):
            patch_ai_monitor('class H: pass\n')

    def test_the_telemetry_route_stays_whole(self):
        # 14 Nov 2026 lesson: a marker comment that joined the next line commented out /api/telemetry. The patcher
        # keeps the marker on its own line, and refuses a handler where the anchor is missing or ambiguous.
        out = patch_ai_monitor(self.SRC)
        self.assertIn('# HOMELAB_AI_MONITOR_V1\n        if self.path.startswith("/api/telemetry"):\n', out)
        twice = self.SRC + '    def do_POST(self):\n        if self.path.startswith("/api/telemetry"):\n            pass\n'
        with self.assertRaises(ValueError):
            patch_ai_monitor(twice)

    def test_coexists_with_ai_live_and_ai_queue(self):
        out = patch_ai_monitor(patch_ai_queue(patch_ai_live(self.SRC)))
        for path in ('"/api/ai/live"', '"/api/ai/queue"', '"/api/ai/monitor"'):
            self.assertIn(path, out)
        self.assertEqual(patch_ai_monitor(patch_ai_queue(patch_ai_live(out))), out)
        compile(out, '<patched>', 'exec')


if __name__ == '__main__':
    unittest.main()


class OpenCodeRemovalTests(unittest.TestCase):
    """OpenCode was removed and OpenHands retired 2 Nov 2026, Hermes retired 9 Nov 2026 (pi replaces them): a backend that
    earlier deploys gave 'opencode'/'openhands'/'hermes' checks and .19/.21 rows loses them; pi's row stays."""

    def test_patch_drops_retired_agents(self):
        src = ("def poll_network_and_matrix():\n"
               "    port_targets = {'router': ('192.168.0.1', 80), 'opencode': ('192.168.0.19', 4096), 'openhands': ('192.168.0.19', 4097), 'hermes': ('192.168.0.21', 8787), 'pi': ('192.168.0.21', 8790)}\n"
               "    known = {19: ('OpenHands', 'LXC 114', 'x', False), 21: ('Hermes', 'LXC 116', 'https://hermes.lan', False), 22: ('pi', 'LXC 116', 'https://pi.lan', False)}\n"
               "    for i in [2, 19, 21, 22]:\n"
               "        pass\n")
        from backend_patch import patch_opencode
        out = patch_opencode(src)
        for gone in ("'opencode'", "'openhands'", "OpenHands", "'hermes'", "Hermes"):
            self.assertNotIn(gone, out)
        self.assertIn("'searxng': ('192.168.0.13', 8888)", out)
        for probe in ("'audiobooks': ('192.168.0.4', 13378)", "'rdt': ('192.168.0.13', 6500)",
                      "'flaresolverr': ('192.168.0.13', 8191)", "'files': ('192.168.0.13', 6501)"):
            self.assertIn(probe, out)
        self.assertIn("22: ('pi', 'LXC 116', 'https://pi.lan'", out)
        self.assertIn("for i in [2, 22]", out)
        self.assertEqual(out, patch_opencode(out))  # idempotent


WG_FIXTURE = (
    "def poll_network_and_matrix():\n"
    "    known = {30: ('WireGuard Gateway', 'VM 107', 'http://192.168.0.3:8999', checks.get('wireguard_ssh', False))}\n"
    "    wg_vm_up = any((g.get('vmid') == 107 and g.get('online') for g in TELEMETRY['pve'].get('guests', [])))\n"
    "    checks['wireguard_ssh'] = bool(wg_vm_up or '192.168.0.30' in active_ips)\n"
)


class TestPiWebui(unittest.TestCase):
    PI_FIXTURE = (
        "def poll_network_and_matrix():\n"
        "    port_targets = {'hermes': ('192.168.0.21', 8787), 'searxng': ('192.168.0.13', 8888)}\n"
        "    known = {21: ('Hermes', 'LXC 116', 'https://hermes.lan', checks.get('hermes', False))}\n"
        "    for i in [21]:\n"
        "        ip = f'192.168.0.{i}'\n"
        "        matrix.append({'octet': f'.{i}', 'ip': ip})\n"
    )

    def test_pi_probe_added(self):
        from backend_patch import patch_pi_webui
        out = patch_pi_webui(self.PI_FIXTURE)
        self.assertIn("'pi': ('192.168.0.21', 8790)", out)
        self.assertIn("('pi', 'LXC 116', 'https://pi.lan', checks.get('pi', False))", out)
        self.assertIn("22", out)  # new services row keyed above hermes' 21
        self.assertIn("'192.168.0.21' if i == 22", out)  # row key renders on .21, Hermes' octet
        self.assertIn("'octet': f\".{ip.rsplit('.', 1)[1]}\"", out)  # label from the address, not the key
        self.assertEqual(out, patch_pi_webui(out))  # idempotent

    def test_old_pi_web_ui_port_rewritten(self):
        from backend_patch import patch_pi_webui
        old = (self.PI_FIXTURE
               .replace("port_targets = {'hermes'", "port_targets = {'pi': ('192.168.0.21', 8788), 'hermes'"))
        out = patch_pi_webui(old)
        self.assertIn("'pi': ('192.168.0.21', 8790)", out)
        self.assertNotIn('8788', out)
        self.assertEqual(out, patch_pi_webui(out))

    def test_unknown_probe_shape_raises(self):
        from backend_patch import patch_pi_webui
        with self.assertRaises(AssertionError):
            patch_pi_webui("def poll_network_and_matrix():\n    checks = {}\n")


class TestNexterm(unittest.TestCase):
    NEXTTERM_FIXTURE = (
        "def poll_network_and_matrix():\n"
        "    port_targets = {'guacamole': ('192.168.0.6', 8080), 'router': ('192.168.0.1', 80)}\n"
        "    checks = {}\n"
        "    return checks\n"
    )

    def test_probe_added_once(self):
        from backend_patch import patch_nexterm
        out = patch_nexterm(self.NEXTTERM_FIXTURE)
        self.assertIn("'nexterm': ('192.168.0.6', 6989)", out)
        self.assertIn("'guacamole': ('192.168.0.6', 8080)", out)
        self.assertEqual(out, patch_nexterm(out))  # idempotent

    def test_unknown_shape_raises(self):
        from backend_patch import patch_nexterm
        with self.assertRaises(ValueError):
            patch_nexterm("checks = {}\n")


class TestFrigate(unittest.TestCase):
    FRIGATE_FIXTURE = (
        "def poll_network_and_matrix():\n"
        "    port_targets = {'guacamole': ('192.168.0.6', 8080), 'router': ('192.168.0.1', 80)}\n"
        "    checks = {}\n"
        "    return checks\n"
    )

    def test_probe_added_once(self):
        from backend_patch import patch_frigate
        out = patch_frigate(self.FRIGATE_FIXTURE)
        self.assertIn("'frigate': ('192.168.0.4', 8971)", out)
        self.assertIn("'guacamole': ('192.168.0.6', 8080)", out)
        self.assertEqual(out, patch_frigate(out))  # idempotent

    def test_unknown_shape_raises(self):
        from backend_patch import patch_frigate
        with self.assertRaises(ValueError):
            patch_frigate("checks = {}\n")


class TestWireGuardLxc117(unittest.TestCase):
    def test_probe_follows_lxc_117(self):
        from backend_patch import patch_wireguard_lxc117
        out = patch_wireguard_lxc117(WG_FIXTURE)
        self.assertIn("g.get('vmid') in (117, 107)", out)
        self.assertIn("('WireGuard Gateway', 'LXC 117',", out)
        self.assertEqual(out, patch_wireguard_lxc117(out))  # idempotent

    def test_unknown_probe_shape_raises(self):
        from backend_patch import patch_wireguard_lxc117
        with self.assertRaises(ValueError):
            patch_wireguard_lxc117("checks = {}\n")


MAP_FIXTURE = (
    "def poll_network_and_matrix():\n"
    "    checks = {}\n"
    "    port_targets = {'router': ('192.168.0.1', 80), 'wireguard_ssh': ('192.168.0.30', 51820)}\n"
    "    known = {1: ('GL-BE9300 Router', 'Gateway', 'http://192.168.0.1', checks.get('router', False)), "
    "3: ('Proxmox VE 8', 'Hypervisor', 'https://192.168.0.3:8006', checks.get('pve', False)), "
    "30: ('WireGuard Gateway', 'LXC 117', 'http://192.168.0.3:8999', checks.get('wireguard_ssh', False)), "
    "254: ('Macvlan Shim', 'Unraid Route', 'http://192.168.0.4', checks.get('unraid', False)), "
    "255: ('pi', 'LXC 116', 'https://pi.lan', checks.get('pi', False))}\n"
    "    matrix = []\n"
    "    for i in [1, 3, 30, 254, 255]:\n"
    "        ip = '192.168.0.21' if i == 255 else f'192.168.0.{i}'\n"
    "        name, role, url, tcp_ok = known[i]\n"
    "        matrix.append({'octet': f\".{ip.rsplit('.', 1)[1]}\", 'ip': ip, 'name': name, 'role': role, 'url': url, 'online': bool(tcp_ok or ip in active_ips)})\n"
)


class TestNetworkMapRows(unittest.TestCase):
    """Spec 11 Nov 2026 item 2: the map renames two hosts, loses the syslog link on the WireGuard
    row (key 20 in this fixture stands in for the live .30 row), and gains .12, .20 and .22."""

    def test_renames_and_new_rows_applied_once(self):
        from backend_patch import patch_network_map_rows
        out = patch_network_map_rows(MAP_FIXTURE)
        self.assertIn("('Flint 3', 'Gateway'", out)
        self.assertIn("('Proxmox VE 9', 'Hypervisor'", out)
        self.assertNotIn('GL-BE9300', out)
        self.assertNotIn("'Proxmox VE 8'", out)
        self.assertIn("('Gaming PC', 'RTX 5070 Ti', None, False)", out)
        self.assertIn("('Caddy proxy', 'LXC 115', 'https://proxy.lan', False)", out)
        self.assertIn("('Roam 6', 'Living-room Wi-Fi', 'http://192.168.0.22', False)", out)
        self.assertEqual(out, patch_network_map_rows(out))  # second run is a no-op

    def test_rows_render_in_address_order(self):
        from backend_patch import patch_network_map_rows
        out = patch_network_map_rows(MAP_FIXTURE)
        # pi's key (255) is its address .21, so it must sit between .20 and .22, not after .254.
        self.assertIn("for i in [1, 3, 12, 20, 255, 22, 30, 254]", out)
        self.assertIn("'192.168.0.21' if i == 255", out)
        self.assertEqual(out, patch_network_map_rows(out))

    def test_missing_known_table_raises(self):
        from backend_patch import patch_network_map_rows
        with self.assertRaises(AssertionError):
            patch_network_map_rows("def poll_network_and_matrix():\n    checks = {}\n")


class TestGamingPcProbe(unittest.TestCase):
    """Audit #2 B9: the .12 row gets a real TCP probe (exporter :9835) instead of the hardcoded False."""

    def test_probe_wired_into_the_gaming_pc_row(self):
        from backend_patch import patch_network_map_rows, patch_gaming_pc_probe
        out = patch_gaming_pc_probe(patch_network_map_rows(MAP_FIXTURE))
        self.assertIn("'pc_exporter': ('192.168.0.12', 9835)", out)
        self.assertIn("('Gaming PC', 'RTX 5070 Ti', None, checks.get('pc_exporter', False))", out)
        self.assertEqual(out, patch_gaming_pc_probe(out))  # second run is a no-op

    def test_requires_the_map_row_first(self):
        from backend_patch import patch_gaming_pc_probe
        with self.assertRaises(AssertionError):
            patch_gaming_pc_probe("def poll_network_and_matrix():\n    checks = {}\n    port_targets = {}\n    known = {1: ('x', 'y', None, False)}\n")


class TestCaddyVipAndOpiServices(unittest.TestCase):
    """Spec 8 Dec 2026: 192.168.0.20 became a VRRP floating VIP (CADDY_VIP between LXC 115 .29 and
    the Orange Pi .10), so the hardcoded-False matrix row has to grow a real TCP probe; SmokePing
    and the Lifeboat terminal on .10 get probes too."""

    def test_vip_row_probed_and_primary_host_added(self):
        from backend_patch import patch_network_map_rows, patch_caddy_vip
        out = patch_caddy_vip(patch_network_map_rows(MAP_FIXTURE))
        self.assertIn("'caddy_vip': ('192.168.0.20', 443)", out)
        self.assertIn("'proxy115': ('192.168.0.29', 443)", out)
        self.assertIn("('Caddy proxy VIP', 'VRRP Floating IP', 'https://proxy.lan', checks.get('caddy_vip', False))", out)
        self.assertIn("('Caddy proxy (LXC 115)', 'Primary proxy', 'https://proxy.lan', checks.get('proxy115', False))", out)
        self.assertNotIn("('Caddy proxy', 'LXC 115', 'https://proxy.lan', False)", out)
        self.assertIn(", 20, 29,", out)  # .29 sits next to the VIP in the matrix loop
        self.assertEqual(out, patch_caddy_vip(out))  # idempotent

    def test_smokeping_and_lifeboat_probes(self):
        from backend_patch import patch_opi_services
        out = patch_opi_services(MAP_FIXTURE)
        self.assertIn("'smokeping': ('192.168.0.10', 8080)", out)
        self.assertIn("'lifeboat': ('192.168.0.10', 7681)", out)
        self.assertEqual(out, patch_opi_services(out))  # idempotent

    def test_missing_poll_function_raises(self):
        from backend_patch import patch_caddy_vip, patch_opi_services
        with self.assertRaises(ValueError):
            patch_caddy_vip("checks = {}\n")
        with self.assertRaises(ValueError):
            patch_opi_services("checks = {}\n")


# Spec 19 Nov 2026 item 5: "This is fine" on a nightly finding. This fixture is the same shape
# tests/test_action_guard.py uses, plus the /api/storage route the deployed file already has, so
# patch_nightly_fine is applied exactly as scripts/deploy.py applies it: after patch_actions.
FINE_FIXTURE = '''
import json
import urllib.parse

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
            self.result = set_pihole_cluster_blocking(enable, timer)
        elif self.path == "/api/action/syslog-clear":
            self.result = "cleared"

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if self.path.startswith("/api/telemetry"):
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
        if parsed.path == "/api/storage":
            self.result = "storage"

    def _dashboard_send(self, body, ctype, cache, etag=None):
        self.result = ("sent", body, ctype, cache)
'''

LAN = {'192.168.0.2', '192.168.0.2:80', 'localhost', '127.0.0.1', 'home.lan'}
G = {'id': 'a1b2c3d4e5f6', 'host': 'utilities', 'level': 'WARNING', 'pattern': 'sshd: FAILURE Failed password for root from <ip> port <n> ssh2'}


class NightlyFineTests(unittest.TestCase):
    """Item 5: GET /api/nightly-fine and POST /api/action/nightly-fine[-remove]. A mark never
    suppresses a review, and a free-text reason is only stored after the log redactor has run."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(self.dir, ignore_errors=True))
        self.file = self.dir / 'nightly-fine.json'
        os.environ['HOMELAB_NIGHTLY_FINE_FILE'] = str(self.file)
        self.addCleanup(os.environ.pop, 'HOMELAB_NIGHTLY_FINE_FILE', None)
        # Stand-in for the real same-origin guard, whose own behaviour test_action_guard.py covers.
        # The body cap and the pihole-toggle body check are the real ones; spec 18 Nov 2026 put
        # them in qwen_proxy and the patched do_POST calls them, so the stub must provide them.
        stub = types.ModuleType('qwen_proxy')
        stub.same_origin = lambda handler, header: (
            str(handler.headers.get('Host') or '').lower() in LAN
            and str(handler.headers.get('Origin') or '').startswith('http://192.168.0.2')
            and bool(handler.headers.get(header)))
        stub.handle = lambda handler, post=False: False
        stub.check_action_body = real_qwen_proxy.check_action_body
        stub.pihole_toggle_body_ok = real_qwen_proxy.pihole_toggle_body_ok
        self.scrubbed = []

        def scrub(text):
            self.scrubbed.append(text)
            return text.replace('hunter2', '<secret>')

        redactor = types.ModuleType('homelab_log_snapshot')
        redactor.scrub = scrub
        # The exec'd helpers import qwen_proxy and homelab_log_snapshot at call time, so the stand-in
        # redactor has to stay installed for the whole test, not only while the source is built.
        for name, module in (('qwen_proxy', stub), ('homelab_log_snapshot', redactor)):
            self._install(name, module)
        self.source = patch_action_hardening(patch_nightly_fine(patch_actions(FINE_FIXTURE)))
        self.ns = {}
        exec(compile(self.source, '<fixture>', 'exec'), self.ns)

    def _install(self, name, module):
        previous = sys.modules.get(name)
        sys.modules[name] = module
        if previous is None:
            self.addCleanup(lambda n=name: sys.modules.pop(n, None))
        else:
            self.addCleanup(lambda n=name, p=previous: sys.modules.__setitem__(n, p))

    def post(self, path, headers, body='{}'):
        h = self.ns['DashboardHandler']()
        codes = []
        h.path, h.wfile, h.rfile = path, io.BytesIO(), io.BytesIO(body.encode())
        h.headers = {'Content-Length': str(len(body)), **headers}
        h.client_address = ('192.168.0.2', 0)
        h.send_response, h.send_header, h.end_headers = codes.append, lambda *a: None, lambda: None
        h.do_POST()
        return codes, json.loads(h.wfile.getvalue().decode())

    def get(self, path):
        h = self.ns['DashboardHandler']()
        h.path = path
        h.do_GET()
        return h.result

    def mark(self, body, headers=None):
        return self.post('/api/action/nightly-fine', headers or self.OK, json.dumps(body))

    @property
    def OK(self):
        return {'Host': '192.168.0.2', 'Origin': 'http://192.168.0.2', 'X-Dashboard-Action': '1'}

    def stored(self):
        return self.ns['_nightly_fine_load']()

    def test_guarded_and_serves_the_list_to_the_nightly_runner(self):
        for headers in ({'Host': '192.168.0.2'},
                        {'Host': 'evil.example', 'X-Dashboard-Action': '1'},
                        {'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Origin': 'http://evil.example'}):
            codes, _ = self.post('/api/action/nightly-fine', headers, json.dumps(G))
            self.assertEqual(codes, [403], headers)
        self.assertEqual(self.stored(), [])
        codes, body = self.mark(G)
        self.assertEqual(codes, [200])
        self.assertEqual(body['fine'], [{**G, 'reason': '', 'marked_at': body['fine'][0]['marked_at']}])
        self.assertEqual(self.stored(), body['fine'])
        sent = self.get('/api/nightly-fine')
        self.assertEqual(sent[0], 'sent')
        self.assertEqual(json.loads(sent[1]), {'fine': self.stored()})
        self.assertEqual(sent[2:4], ('application/json', 'no-store'))
        self.assertEqual(self.get('/api/storage'), 'storage')  # the existing route still runs

    def test_reason_is_scrubbed_and_capped_at_200_characters(self):
        long = 'disk hunter2 fills up ' * 40
        codes, body = self.mark({**G, 'reason': long})
        self.assertEqual(codes, [200])
        entry = body['fine'][0]
        self.assertTrue(entry['scrubbed'])
        self.assertLessEqual(len(entry['reason']), 200)
        self.assertEqual(entry['reason'], ('disk <secret> fills up ' * 40)[:200])
        self.assertIn('hunter2', self.scrubbed[0])  # redaction ran over the raw text, not the cut

    def test_the_dashboard_scrub_is_best_effort_and_never_drops_the_reason(self):
        # The dashboard host has no copy of the log redactor installed, so a mark made there is stored
        # as typed and simply carries no "scrubbed" proof. The nightly runner redacts it again before the
        # model sees it (tests/test_nightly.py); a stored reason is never silently emptied.
        saved = sys.modules.pop('homelab_log_snapshot')
        self.addCleanup(lambda: sys.modules.update({'homelab_log_snapshot': saved}))
        codes, body = self.mark({**G, 'reason': 'plain text hunter2'})
        self.assertEqual(codes, [200])
        entry = body['fine'][0]
        self.assertEqual(entry['reason'], 'plain text hunter2')
        self.assertNotIn('scrubbed', entry)
        self.assertEqual(self.stored(), [entry])

    def test_remarking_updates_the_reason_and_undone_marks_are_gone(self):
        codes, body = self.mark({**G, 'reason': 'known brute-force noise'})
        self.assertEqual(codes, [200])
        codes, body = self.mark({**G, 'reason': 'script on the VPN box retries on purpose'})
        stored = self.stored()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['reason'], 'script on the VPN box retries on purpose')
        self.assertGreater(stored[0]['marked_at'], 0)
        codes, body = self.post('/api/action/nightly-fine-remove', self.OK, json.dumps(G))
        self.assertEqual(codes, [200])
        self.assertEqual(body['fine'], [])
        self.assertEqual(self.stored(), [])
        self.assertFalse(self.file.exists() is False)  # undo leaves an empty list, not a missing file

    def test_entries_are_validated_and_the_list_stays_small(self):
        for bad in ({}, {'host': G['host'], 'level': 'WARNING'},                      # no id: nothing to attach a mark to
                    {**G, 'id': 'zzzzzzzzzzzz'},                                     # id is not a group id
                    {**G, 'id': 'a1b2c3d4e5f'},                                     # id too short
                    {**G, 'level': 'DEBUG'},
                    {**G, 'host': 'x' * 200},
                    {**G, 'pattern': 'x' * 500}):
            codes, _ = self.mark(bad)
            self.assertEqual(codes, [400], bad)
        self.assertEqual(self.stored(), [])
        self.assertEqual(self.post('/api/action/nightly-fine-remove', self.OK, 'not json')[0], [400])
        self.assertEqual(self.post('/api/action/nightly-fine-remove', self.OK, '[]')[0], [400])
        for i in range(250):
            self.mark({'id': '%012x' % i, 'host': 'host%d' % (i % 100), 'level': 'WARNING', 'pattern': 'pattern %d' % i})
        stored = self.stored()
        self.assertEqual(len(stored), 200)
        self.assertEqual(stored[0]['pattern'], 'pattern 50')  # oldest evicted first
        self.assertEqual(stored[-1]['pattern'], 'pattern 249')
        self.assertTrue(self.file.stat().st_mode & 0o777 == 0o600)

    def test_corrupt_file_does_not_loose_valid_lines_and_patch_is_idempotent(self):
        self.mark(G)
        kept = self.stored()
        self.file.write_text('{ this is not json', encoding='utf-8')
        self.assertEqual(self.stored(), [])
        self.file.write_text(json.dumps([{'id': '0123456789ab', 'host': 'h', 'level': 'WARNING', 'pattern': 'm',
                                          'marked_at': 5, 'reason': 'x' * 500}, 'junk', {'no': 'fields'}]), encoding='utf-8')
        stored = self.stored()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['reason'], 'x' * 200)  # the cap is re-applied on read
        self.ns['_nightly_fine_save'](kept)
        self.assertEqual(self.source, patch_nightly_fine(self.source))
        # The patch never changes the existing action or storage routes.
        self.assertIn('if self.path == "/api/action/pihole-toggle":', self.source)
        self.assertIn('if parsed.path == "/api/storage":', self.source)

    def test_patch_refuses_a_source_it_does_not_recognise(self):
        with self.assertRaises(ValueError):
            patch_nightly_fine('class DashboardHandler(object):\n    pass\n')


class GzipJsonAndSectionsPatchTests(unittest.TestCase):
    SRC = (
        'import json, threading, urllib.parse\n'
        'from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n'
        'STATE_LOCK = threading.Lock()\n'
        'TELEMETRY = {"ok": True, "v": 1}\n'
        'PAGE = "<html><body>hi</body></html>"\n'
        'def _dashboard_widget_summary(): return {"status": "all_up"}\n'
        'class _SM:\n'
        '    def parse_sections(self, raw):\n'
        '        import storage_monitor; return storage_monitor.parse_sections(raw)\n'
        '    def cached_snapshot(self, window, sections=None):\n'
        '        return json.dumps({"window": window, "sections": list(sections) if sections else "all"}).encode("utf-8")\n'
        'storage_monitor = _SM()\n'
        'class DashboardHandler(BaseHTTPRequestHandler):\n'
        '    def log_message(self, format, *args): pass\n'
        '    def do_GET(self):\n'
        '        parsed = urllib.parse.urlparse(self.path)\n'
        '        if parsed.path == "/api/storage":\n'
        '            try:\n'
        '                window = int(urllib.parse.parse_qs(parsed.query).get("window", ["3600"])[0])\n'
        '            except ValueError:\n'
        '                self.send_error(400, "Invalid history window")\n'
        '                return\n'
        '            try:\n'
        '                body = storage_monitor.cached_snapshot(window)\n'
        '            except Exception:\n'
        '                self.send_error(503, "Storage history unavailable")\n'
        '                return\n'
        '            self._dashboard_send(body, "application/json", "no-store")\n'
        '            return\n'
        '        if self.path == "/api/widget":\n'
        '            body = json.dumps(_dashboard_widget_summary()).encode("utf-8")\n'
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "application/json")\n'
        '            self.send_header("Cache-Control", "no-store")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(body)\n'
        '            return\n'
        '        if self.path.startswith("/api/telemetry"):\n'
        '            with STATE_LOCK:\n'
        '                payload = json.dumps(TELEMETRY).encode("utf-8")\n'
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "application/json")\n'
        '            self.send_header("Cache-Control", "no-store")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(payload)\n'
        '        if self.path == "/api/big":\n'
        '            self._dashboard_send(json.dumps({"pad": "x" * 300}).encode("utf-8"), "application/json", "no-store")\n'
        '            return\n'
        '        elif self.path in ("/static/react.js", "/static/react-dom.js"):\n'
        '            if True:\n'
        '                body = b"var x=1;" * 300\n'
        '                self.send_response(200)\n'
        '                self.send_header("Content-Type", "application/javascript; charset=utf-8")\n'
        '                self.send_header("Cache-Control", "public, max-age=86400")\n'
        '                self.end_headers()\n'
        '                self.wfile.write(body)\n'
        '        else:\n'
        '            body = PAGE.encode("utf-8")\n'
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "text/html; charset=utf-8")\n'
        '            self.send_header("Cache-Control", "no-cache")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(body)\n'
    )

    def serve(self):
        import http.client
        patched = patch_storage_sections(patch_gzip_json(patch_compression(self.SRC)))
        self.assertEqual(patch_gzip_json(patched), patched)
        self.assertEqual(patch_storage_sections(patched), patched)
        ns = {}
        exec(compile(patched, 'gzip-sections', 'exec'), ns)
        server = ns['ThreadingHTTPServer'](('127.0.0.1', 0), ns['DashboardHandler'])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def get(path, **headers):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1])
            conn.request('GET', path, headers=headers)
            r = conn.getresponse()
            return r, r.read()
        return get

    def test_gzip_threshold_and_accept_encoding_parse(self):
        import gzip
        get = self.serve()
        # Small payloads (< 256 B) stay raw: gzipped they would be LARGER (Spec 1, Part C).
        for path in ('/', '/api/telemetry', '/api/widget', '/api/storage?window=3600'):
            r, body = get(path, **{'Accept-Encoding': 'gzip, deflate'})
            self.assertEqual(r.status, 200, path)
            self.assertIsNone(r.getheader('Content-Encoding'), path)
            if path == '/':
                self.assertEqual(body.decode(), '<html><body>hi</body></html>')
            else:
                self.assertIsInstance(json.loads(body), dict)
        # A >= 256 B payload is gzipped when the client accepts gzip.
        r, body = get('/api/big', **{'Accept-Encoding': 'gzip, deflate'})
        self.assertEqual(r.getheader('Content-Encoding'), 'gzip')
        self.assertEqual(json.loads(gzip.decompress(body)), {'pad': 'x' * 300})
        # A fractional q-value still counts as accepting.
        r, body = get('/api/big', **{'Accept-Encoding': 'br, gzip;q=0.5, deflate'})
        self.assertEqual(r.getheader('Content-Encoding'), 'gzip')
        # gzip;q=0 (and q=0.0) must be refused: no Content-Encoding, raw body.
        for ae in ('gzip;q=0', 'gzip;q=0.0', 'br;q=1, gzip;q=0'):
            r, body = get('/api/big', **{'Accept-Encoding': ae})
            self.assertIsNone(r.getheader('Content-Encoding'), ae)
            self.assertEqual(json.loads(body), {'pad': 'x' * 300})
        # Without Accept-Encoding at all -> uncompressed.
        r, body = get('/api/big')
        self.assertIsNone(r.getheader('Content-Encoding'))
        self.assertEqual(json.loads(body), {'pad': 'x' * 300})

    def test_v1_source_is_upgraded_to_v2_in_place(self):
        import backend_patch
        v1 = patch_gzip_json(patch_compression(self.SRC))
        self.assertIn('# HOMELAB_GZIP_JSON_V2', v1)
        self.assertNotIn(backend_patch._GZIP_V1_BLOCK, v1)
        # Simulate a live source still running V1: swap the expression and marker back.
        v1_live = v1.replace(backend_patch._GZIP_V2_BLOCK, backend_patch._GZIP_V1_BLOCK, 1) \
                    .replace('# HOMELAB_GZIP_JSON_V2', '# HOMELAB_GZIP_JSON_V1', 1)
        self.assertIn('# HOMELAB_GZIP_JSON_V1', v1_live)
        upgraded = patch_gzip_json(v1_live)
        self.assertIn('# HOMELAB_GZIP_JSON_V2', upgraded)
        self.assertIn(backend_patch._GZIP_V2_BLOCK, upgraded)
        self.assertEqual(patch_gzip_json(upgraded), upgraded)  # idempotent after the upgrade

    def test_storage_sections_route(self):
        import gzip
        get = self.serve()
        # Small response: raw even with Accept-Encoding: gzip (below the 256-byte floor, Spec 1, Part C).
        r, body = get('/api/storage?window=3600&sections=summary', **{'Accept-Encoding': 'gzip'})
        self.assertEqual(r.status, 200)
        self.assertIsNone(r.getheader('Content-Encoding'))
        self.assertEqual(json.loads(body), {'window': 3600, 'sections': ['summary']})
        r2, body2 = get('/api/storage?window=3600&sections=disks,ai')
        self.assertEqual(json.loads(body2), {'window': 3600, 'sections': ['ai', 'disks']})
        r3, _ = get('/api/storage?window=3600&sections=bogus')
        self.assertEqual(r3.status, 400)

    def test_proxy_send_json_gzip(self):
        import gzip
        headers_sent = []
        out = io.BytesIO()
        h = types.SimpleNamespace(headers={'Accept-Encoding': 'gzip'}, wfile=out,
                                  send_response=lambda c: None,
                                  send_header=lambda k, v: headers_sent.append((k, v)),
                                  end_headers=lambda: None)
        big = {'hello': 'world', 'pad': 'x' * 300}  # >= 256 B: gzipped
        real_qwen_proxy.send_json(h, 200, big)
        self.assertIn(('Content-Encoding', 'gzip'), headers_sent)
        self.assertIn(('Vary', 'Accept-Encoding'), headers_sent)
        self.assertEqual(json.loads(gzip.decompress(out.getvalue())), big)
        # Tiny JSON (18 B) grows when gzipped, so it goes out raw with the same security headers (Spec 1, Part C).
        headers_sent = []
        out = io.BytesIO()
        h = types.SimpleNamespace(headers={'Accept-Encoding': 'gzip'}, wfile=out,
                                  send_response=lambda c: None,
                                  send_header=lambda k, v: headers_sent.append((k, v)),
                                  end_headers=lambda: None)
        real_qwen_proxy.send_json(h, 200, {'hello': 'world'})
        self.assertNotIn(('Content-Encoding', 'gzip'), headers_sent)
        self.assertIn(('X-Content-Type-Options', 'nosniff'), headers_sent)
        self.assertIn(('X-Frame-Options', 'DENY'), headers_sent)
        self.assertEqual(json.loads(out.getvalue()), {'hello': 'world'})
        # gzip;q=0 is refused even for a big payload.
        headers_sent = []
        out = io.BytesIO()
        h = types.SimpleNamespace(headers={'Accept-Encoding': 'gzip;q=0'}, wfile=out,
                                  send_response=lambda c: None,
                                  send_header=lambda k, v: headers_sent.append((k, v)),
                                  end_headers=lambda: None)
        real_qwen_proxy.send_json(h, 200, big)
        self.assertNotIn(('Content-Encoding', 'gzip'), headers_sent)

    def test_patches_refuse_drifted_source(self):
        with self.assertRaises(ValueError):
            patch_gzip_json('class DashboardHandler(object):\n    pass\n')
        with self.assertRaises(ValueError):
            patch_storage_sections('class DashboardHandler(object):\n    pass\n')

    def test_audit_fixes_woff2_skip_and_gzip_concurrency(self):
        import gzip
        patched = patch_audit_fixes(patch_storage_sections(patch_gzip_json(patch_compression(self.SRC))))
        self.assertEqual(patch_audit_fixes(patched), patched)
        ns = {}
        exec(compile(patched, 'audit-fixes', 'exec'), ns)
        # Concurrent _dashboard_gzip across >16 etags must never raise KeyError.
        errors = []
        def worker(i):
            try:
                for j in range(30):
                    tag = f'"t{(i + j) % 24}"'
                    out = ns['_dashboard_gzip'](b'x' * 2048, etag=tag)
                    self.assertEqual(gzip.decompress(out), b'x' * 2048)
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

        # _dashboard_send must not gzip font/woff2 even when > 1024 bytes.
        sent = {}
        class Dummy(ns['DashboardHandler']):
            def __init__(self):
                self.headers = {'Accept-Encoding': 'gzip'}
                self.wfile = io.BytesIO()
                self._h = []
            def send_response(self, code): sent['code'] = code
            def send_header(self, k, v): self._h.append((k, v))
            def end_headers(self): pass
        d = Dummy()
        d._dashboard_send(b'wOF2' * 500, 'font/woff2', 'public, max-age=31536000, immutable')
        self.assertNotIn(('Content-Encoding', 'gzip'), d._h)
        self.assertEqual(d.wfile.getvalue(), b'wOF2' * 500)

    # A source from before the 18 Nov 2026 audit: all 6 old anchors, in the shape a deployed server had.
    LEGACY = (
        'import json\n'
        '\n'
        '_DASHBOARD_GZIP = {}\n'
        '\n'
        'def _dashboard_gzip(body, etag=None):\n'
        '    import gzip\n'
        '    if etag is None:\n'
        '        return gzip.compress(body, compresslevel=6, mtime=0)\n'
        '    if etag not in _DASHBOARD_GZIP:\n'
        '        _DASHBOARD_GZIP.clear()\n'
        '        _DASHBOARD_GZIP[etag] = gzip.compress(body, compresslevel=9, mtime=0)\n'
        '    return _DASHBOARD_GZIP[etag]\n'
        '\n'
        'def _dashboard_host_ok(handler):\n'
        "    host = (handler.headers.get('Host') or '').strip().lower()\n"
        "    host = host[1:host.index(']')] if host.startswith('[') else host.rsplit(':', 1)[0] if host.count(':') == 1 else host\n"
        '    return bool(host)\n'
        '\n'
        'def _dashboard_widget_summary():\n'
        '    obj = lambda d: d if isinstance(d, dict) else {}\n'
        '    import ai_monitor as _aim, storage_monitor\n'
        "    pc = {'state': 'idle'}\n"
        '    fresh_src = lambda s: True\n'
        '    try:\n'
        "        _st = obj(_aim.snapshot().get('strata'))\n"
        "        if pc['state'] == 'idle' and fresh_src(_st) and _st.get('loaded') is True:\n"
        "            pc['state'], pc['model'] = 'model_loaded', str(_st.get('model') or 'strata')\n"
        "        latest = obj(obj(obj(storage_monitor.snapshot(60).get('activity')).get('recovery')).get('backup')).get('latest')\n"
        '    except Exception:\n'
        '        pc, latest = {}, None\n'
        '    return pc, latest\n'
        '\n'
        'class DashboardHandler:\n'
        '    def _dashboard_send(self, body, content_type, cache_control):\n'
        '        self.headers = {}\n'
        '        gz = \'gzip\' in self.headers.get(\'Accept-Encoding\', \'\').lower() and (len(body) > 1024 or (len(body) > 0 and (\'json\' in content_type or \'text/html\' in content_type)))\n'
        '        return gz\n'
        '    def do_POST(self):\n'
        "        raw = 'nope'\n"
        '        if self.path == "/api/action/pihole-toggle":\n'
        '            try:\n'
        '                req_data = json.loads(raw)\n'
        '            except Exception:\n'
        '                req_data = {}\n'
        '            if not qwen_proxy.pihole_toggle_body_ok(req_data):\n'
        '                return\n'
    )

    def test_audit_fixes_apply_all_six_legacy_anchors(self):
        patched = patch_audit_fixes(self.LEGACY)
        self.assertIn('# HOMELAB_AUDIT_FIXES_V1', patched)
        self.assertEqual(patch_audit_fixes(patched), patched)  # idempotent after the upgrade
        # Every fix landed.
        self.assertIn("_DASHBOARD_GZIP_LOCK = __import__('threading').Lock()", patched)
        self.assertIn("not content_type.startswith(('font/woff2', 'image/'))", patched)
        self.assertIn("        if ']' not in host:\n            return False\n", patched)
        self.assertIn('                req_data = None\n', patched)
        self.assertIn("json.loads(_cs(3600, sections='recovery'))", patched)
        self.assertIn("for _ek in ('qwen4', 'flash', 'nemo', 'glimmer'):", patched)
        # And the shapes the fixes replace are gone.
        self.assertNotIn("    if etag not in _DASHBOARD_GZIP:\n", patched)
        self.assertNotIn('                req_data = {}\n', patched)
        self.assertNotIn("storage_monitor.snapshot(60).get('activity')", patched)
        self.assertNotIn("_st = obj(_aim.snapshot().get('strata'))", patched)
        ns = {}
        exec(compile(patched, 'audit-legacy', 'exec'), ns)
        # The Host guard fix is live: a malformed IPv6 header is refused, not parsed as an empty host.
        self.assertIs(ns['_dashboard_host_ok'](types.SimpleNamespace(headers={'Host': '[abc'})), False)
        self.assertTrue(ns['_dashboard_host_ok'](types.SimpleNamespace(headers={'Host': 'dashboard.lan'})))

    def test_audit_fixes_refuse_a_drifted_anchor_and_name_the_fix(self):
        # The current patches already write 5 of these 6 fixes, so a drifted anchor is the case that used to
        # fail silently: nothing was replaced, the marker was written anyway, and the fix could never apply.
        chain = patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(WidgetTests.SRC))))
        self.assertFalse('# HOMELAB_AUDIT_FIXES_V1' in chain)  # not marked yet
        drifted = chain.replace(
            "        _cs = getattr(storage_monitor, 'cached_snapshot', None)\n"
            "        _snap = json.loads(_cs(3600, sections='recovery')) if callable(_cs) else storage_monitor.snapshot(60)\n",
            '        _snap = storage_monitor.snapshot(900)\n', 1)
        with self.assertRaises(ValueError) as ctx:
            patch_audit_fixes(drifted)
        self.assertIn('audit fix: widget cached recovery anchor not found', str(ctx.exception))

        engine_drift = chain.replace(WIDGET_BASALT_ENGINES, "        for _ek in ():\n", 1)
        self.assertNotEqual(engine_drift, chain)   # the drift must really have changed the engine loop
        with self.assertRaises(ValueError) as ctx:
            patch_audit_fixes(engine_drift)
        self.assertIn('audit fix: Basalt engine state anchor not found', str(ctx.exception))

    def test_widget_recognizes_loaded_nemobasalt_and_uses_cached_recovery(self):
        import sys
        from unittest.mock import mock_open
        ai = types.ModuleType('ai_monitor')
        ai.snapshot = lambda: {
            'desktop': {'online': True, 'last_success_at': 995, 'models': []},
            'nemo': {'online': True, 'last_success_at': 995, 'loaded': True, 'model': 'nemochonk-nano-95b'},
        }
        ai._pc_gpu = {'latest': None}
        ai.pc_gpu_poll = lambda t: None
        sm = types.ModuleType('storage_monitor')
        cached_calls = []
        sm.cached_snapshot = lambda w, sections=None: (
            cached_calls.append((w, sections)) or
            json.dumps({'activity': {'recovery': {'backup': {'latest': {'status': 'OK'}}}}}).encode()
        )
        sm.snapshot = lambda w: (_ for _ in ()).throw(AssertionError('uncached snapshot called'))
        ns = {'BaseHTTPRequestHandler': object}
        src = patch_audit_fixes(patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(WidgetTests.SRC)))))
        exec(compile(src, 'widget-basalt', 'exec'), ns)
        ns['TELEMETRY'].update({'updated_at': 990, 'services': {'router': True, 'last_success_at': 990}})
        up = types.ModuleType('update_proxy'); up.status = lambda: None
        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), patch('builtins.open', mock_open(read_data='["router"]')):
            s = ns['_dashboard_widget_summary'](now=1000)
        self.assertEqual((s['pc']['state'], s['pc']['model']), ('model_loaded', 'nemochonk-nano-95b'))
        self.assertEqual(cached_calls, [(3600, 'recovery')])


class FlashWidgetPatchTests(unittest.TestCase):
    """B2 (spec flash-smart-dashboard 2026-11-30): /api/widget's PC state and model must see a loaded Flash Smart on
    :8090. The trap is the live server: patch_widget_basalt returns early when its marker is already in the file, so
    editing that block's text never reaches it. All three shapes are tested: a fresh file, a live file carrying the
    old ('ink',) block, and a second run that changes nothing. Nothing here writes to a host."""

    def chain(self):
        """A file patched by today's chain: the Basalt block already lists both engines."""
        return patch_widget_more(patch_widget_basalt_flash(patch_widget_basalt(
            patch_widget_dns(patch_widget(WidgetTests.SRC)))))

    def live(self):
        """A live server patched before Flash Smart existed: HOMELAB_WIDGET_BASALT_V1 is in it, so patch_widget_basalt
        returns early, and its loop still reads ('ink',) only."""
        src = patch_widget_more(patch_widget_basalt(patch_widget_dns(patch_widget(WidgetTests.SRC))))
        self.assertIn('# HOMELAB_WIDGET_BASALT_V1', src)
        upgraded = src.replace(WIDGET_BASALT_ENGINES, WIDGET_BASALT_INK_ONLY, 1)
        self.assertIn(WIDGET_BASALT_INK_ONLY, upgraded)
        return upgraded

    def test_the_fresh_file_path_writes_both_basalt_engines(self):
        src = patch_widget_basalt(patch_widget_dns(patch_widget(WidgetTests.SRC)))
        self.assertIn(WIDGET_BASALT_ENGINES, src)          # a file patched from now on carries the new loop
        self.assertNotIn(WIDGET_BASALT_INK_ONLY, src)
        out = patch_widget_basalt_flash(src)               # already correct: only the marker is added
        self.assertIn('# HOMELAB_WIDGET_BASALT_FLASH_V1', out)
        self.assertEqual(out.count(WIDGET_BASALT_ENGINES), 1)
        self.assertEqual(patch_widget_basalt_flash(out), out)   # second run changes nothing

    def test_a_file_with_no_basalt_block_is_left_alone(self):
        # patch_widget_basalt has never run on this source: the upgrade must not invent a block and must not raise.
        out = patch_widget_basalt_flash(patch_widget_dns(patch_widget(WidgetTests.SRC)))
        self.assertEqual(out, patch_widget_dns(patch_widget(WidgetTests.SRC)))
        self.assertNotIn('# HOMELAB_WIDGET_BASALT_FLASH_V1', out)

    def test_a_live_server_with_the_old_ink_block_is_upgraded(self):
        out = patch_widget_basalt_flash(self.live())
        self.assertIn(WIDGET_BASALT_ENGINES, out)
        self.assertNotIn(WIDGET_BASALT_INK_ONLY, out)
        self.assertIn('# HOMELAB_WIDGET_BASALT_V1', out)          # the earlier marker stays
        self.assertIn('# HOMELAB_WIDGET_BASALT_FLASH_V1', out)
        compile(out, '<dashboard>', 'exec')                        # the live file must still run
        self.assertEqual(patch_widget_basalt_flash(out), out)      # second run changes nothing

    def test_the_upgraded_widget_names_a_loaded_flash(self):
        """The upgraded live file, executed with fake sources: Flash Smart loaded, nothing on llama-server."""
        pc = self.widget({'online': True, 'last_success_at': 995, 'loaded': True,
                          'model': 'qwen3.8-flash-smart-basalt'})
        self.assertEqual((pc['state'], pc['model']), ('model_loaded', 'qwen3.8-flash-smart-basalt'))

    def test_qwen4_still_works_after_the_upgrade(self):
        for model, want in (('qwen4-35b-a3b', 'qwen4-35b-a3b'), (None, 'qwen4')):
            pc = self.widget(None, q4_model=model)
            self.assertEqual((pc['state'], pc['model']), ('model_loaded', want))

    def widget(self, flash, q4_model='qwen4-35b-a3b'):
        import json, sys, types
        from unittest.mock import mock_open
        ai = types.ModuleType('ai_monitor')
        ai.snapshot = lambda: {'desktop': {'online': True, 'last_success_at': 995, 'models': []},
                               'kv': {'online': False},
                               'qwen4': {'online': True, 'last_success_at': 995, 'loaded': True, 'model': q4_model}
                                    if flash is None else {'online': False},
                               'flash': flash or {'online': False}}
        ai._pc_gpu = {'latest': None}
        ai.pc_gpu_poll = lambda t: None
        sm = types.ModuleType('storage_monitor')
        sm.cached_snapshot = lambda w, sections=None: json.dumps({'activity': {}}).encode()
        sm.snapshot = lambda w: {'activity': {}}
        ns = {'BaseHTTPRequestHandler': object}
        exec(compile(patch_audit_fixes(patch_widget_basalt_flash(self.live())), 'live-widget', 'exec'), ns)
        ns['TELEMETRY'].update({'updated_at': 990, 'services': {'router': True, 'last_success_at': 990}})
        up = types.ModuleType('update_proxy'); up.status = lambda: None
        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), \
             patch('builtins.open', mock_open(read_data='["router"]')):
            return ns['_dashboard_widget_summary'](now=1000)['pc']




class WidgetStoppedTests(unittest.TestCase):
    """Minecraft (30 Nov 2026): a service stopped on purpose is neither up nor down, and not in the widget's known
    count, nor in the down-service problem. Fresh file, live file (old shape, upgraded in place), a second run, and
    the upgraded widget executed with fake sources: nothing here writes to or contacts a host."""

    def chain(self):
        """A file patched by today's chain: the same calls deploy.py runs, in the same order."""
        return patch_widget_more(patch_widget_minecraft_stopped(patch_widget_basalt_flash(patch_widget_basalt(
            patch_widget_dns(patch_widget(WidgetTests.SRC))))))

    def live(self):
        """A pre-Minecraft live server: the original helpers, no stopped handling, a plain known line. Undoing
        exactly what patch_widget_minecraft_stopped adds to a fresh file."""
        src = self.chain()
        constant = ("    # Services Ryan stops on purpose (30 Nov 2026): Minecraft's Java server sits between sessions, so a closed\n"
                    "    # port is its normal state, not a failure. They count as neither up nor down and raise no problem.\n"
                    "    expected_stopped = {'minecraft'}\n\n")
        branch = "        if sid in expected_stopped and value is False:\n            return 'stopped'\n"
        known_fixed = "    known = [s for s in states if s is not None and s != 'stopped']  # stopped on purpose is neither up nor down\n"
        known_orig = "    known = [s for s in states if s is not None]\n"
        self.assertEqual(src.count(constant), 1)
        self.assertEqual(src.count(branch), 1)
        self.assertEqual(src.count(known_fixed), 1)
        live = src.replace(constant, '', 1).replace(branch, '', 1).replace(known_fixed, known_orig, 1)
        live = live.replace('\n# HOMELAB_WIDGET_MINECRAFT_STOPPED_V1\n', '\n')
        self.assertNotIn('expected_stopped', live)
        self.assertNotIn('HOMELAB_WIDGET_MINECRAFT_STOPPED_V1', live)
        return live

    def telemetry(self):
        return {'updated_at': 990,
                'services': {'router': True, 'kuma': False, 'minecraft': False, 'last_success_at': 990},
                'pve': {'online': True, 'last_success_at': 990}, 'pihole': {'status': 'protected'},
                'media': {'sabnzbd': {'online': True, 'speed': '0.00 KB/s', 'queue': 0, 'last_success_at': 990}},
                'scrutiny': {'online': True, 'drives': [{'healthy': True}], 'last_success_at': 990},
                'syslog': {'online': True, 'errors_24h': 0, 'last_success_at': 990}}

    def widget(self, source, telemetry, now=1000):
        import json, sys, types
        from unittest.mock import mock_open
        ai = types.ModuleType('ai_monitor')
        ai.snapshot = lambda: {'desktop': {'online': False}, 'kv': {'online': False},
                               'ink': {'online': False}, 'flash': {'online': False}}
        ai._pc_gpu = {'latest': None}
        ai.pc_gpu_poll = lambda t: None
        sm = types.ModuleType('storage_monitor')
        sm.snapshot = lambda w: {'activity': {'recovery': {'backup': {'latest': {'status': 'OK'}}}}}
        ns = {'BaseHTTPRequestHandler': object}
        exec(compile(source, 'widget-stopped', 'exec'), ns)
        ns['TELEMETRY'].update(telemetry)
        up = types.ModuleType('update_proxy'); up.status = lambda: None
        with patch.dict(sys.modules, {'ai_monitor': ai, 'storage_monitor': sm, 'update_proxy': up}), \
             patch('builtins.open', mock_open(read_data=json.dumps(['router', 'kuma', 'minecraft']))):
            return ns['_dashboard_widget_summary'](now=now)

    def test_the_fresh_file_carries_the_stopped_handling(self):
        src = self.chain()
        self.assertIn("expected_stopped = {'minecraft'}", src)
        self.assertIn("if sid in expected_stopped and value is False:", src)
        self.assertIn("s != 'stopped'", src)
        self.assertIn('# HOMELAB_WIDGET_MINECRAFT_STOPPED_V1', src)
        self.assertEqual(patch_widget_minecraft_stopped(src), src)   # second run changes nothing

    def test_a_live_file_with_the_old_plain_known_line_is_upgraded(self):
        src = self.live()
        out = patch_widget_minecraft_stopped(src)
        self.assertIn("expected_stopped = {'minecraft'}", out)
        self.assertIn("if sid in expected_stopped and value is False:", out)
        self.assertIn("s != 'stopped'", out)
        self.assertIn('# HOMELAB_WIDGET_MINECRAFT_STOPPED_V1', out)
        self.assertNotIn("known = [s for s in states if s is not None]\n", out)
        compile(out, '<dashboard>', 'exec')
        self.assertEqual(patch_widget_minecraft_stopped(out), out)   # second run changes nothing

    def test_a_mangled_summary_raises_instead_of_silently_passing(self):
        src = self.live().replace("    def state(sid):\n", "    def state_renamed(sid):\n", 1)
        with self.assertRaises(ValueError):
            patch_widget_minecraft_stopped(src)

    def test_stopped_minecraft_is_neither_up_nor_down_and_counts_no_problem(self):
        # Fresh file: Minecraft off (its normal state), kuma off for real, router up.
        s = self.widget(self.chain(), self.telemetry())
        self.assertEqual((s['services_up'], s['services_known']), (1, 2))   # minecraft dropped from both counts
        self.assertIn('1 service down', s['problems'])                        # kuma counted, minecraft not
        self.assertEqual(s['status'], 'attention')
        # The same through the upgraded live file: the live server must behave identically.
        s = self.widget(patch_widget_minecraft_stopped(self.live()), self.telemetry())
        self.assertEqual((s['services_up'], s['services_known']), (1, 2))
        self.assertIn('1 service down', s['problems'])

    def test_a_really_down_service_still_counts_as_down(self):
        # Control: the only thing special about minecraft is the list, not the state. A second down service is
        # exactly how a kuma failure must be reported.
        t = self.telemetry(); t['services'] = {**t['services'], 'minecraft': True}
        s = self.widget(self.chain(), t)
        self.assertEqual((s['services_up'], s['services_known']), (2, 3))
        self.assertEqual(s['problems'], ['1 service down'])


class GlancesV5Tests(unittest.TestCase):
    """Unraid's Glances plugin moved to API v5 (7 Dec 2026): poll_unraid_and_scrutiny polled /api/4,
    got 404s and the Unraid card never read. The patch moves the seven fetches to /api/5 and unwraps
    the {'data': [...]} shape Glances 5 returns for fs, containers and sensors. Nothing here contacts a host."""

    FIXTURE = '''
TELEMETRY = {'unraid': {}}
def poll_unraid_and_scrutiny():
    try:
        sys_info = fetch_json('http://192.168.0.4:61208/api/4/system')
        cpu = fetch_json('http://192.168.0.4:61208/api/4/cpu')
        mem = fetch_json('http://192.168.0.4:61208/api/4/mem')
        fs = fetch_json('http://192.168.0.4:61208/api/4/fs')
        uptime = fetch_json('http://192.168.0.4:61208/api/4/uptime')
        cons = fetch_json('http://192.168.0.4:61208/api/4/containers')
        cpu_temp = None
        try:
            sens = fetch_json('http://192.168.0.4:61208/api/4/sensors', timeout=1.5)
            for s in sens:
                if s.get('label') == 'Package id 0':
                    cpu_temp = s.get('value')
        except Exception:
            pass
        TELEMETRY['unraid'] = {'online': True, 'hostname': sys_info.get('hostname'), 'fs': fs, 'cons': cons, 'cpu_temp': cpu_temp}
    except Exception:
        TELEMETRY['unraid'] = {'online': False}
'''

    def patch(self, source):
        from backend_patch import patch_glances_v5
        return patch_glances_v5(source)

    def test_moves_endpoints_and_wraps_list_plugins(self):
        from backend_patch import patch_glances_v5
        out = patch_glances_v5(self.FIXTURE)
        compile(out, '<out>', 'exec')
        self.assertNotIn('192.168.0.4:61208/api/4/', out)
        self.assertEqual(out.count('192.168.0.4:61208/api/5/'), 7)
        self.assertIn("fs = _dashboard_glances(fetch_json('http://192.168.0.4:61208/api/5/fs'))", out)
        self.assertIn("cons = _dashboard_glances(fetch_json('http://192.168.0.4:61208/api/5/containers'))", out)
        self.assertIn("sens = _dashboard_glances(fetch_json('http://192.168.0.4:61208/api/5/sensors', timeout=1.5))", out)
        self.assertIn('def _dashboard_glances(', out)
        # The helper precedes the poller so the collector thread can call it.
        self.assertLess(out.index('def _dashboard_glances('), out.index('def poll_unraid_and_scrutiny('))

    def test_executes_against_glances5_shapes(self):
        from backend_patch import patch_glances_v5
        out = patch_glances_v5(self.FIXTURE)
        env = {}
        fake_data = {'fs': [{'mnt_point': '/mnt/user'}], 'containers': [{'name': 'frigate'}],
                     'sensors': [{'label': 'Package id 0', 'value': 49}]}
        def fake_fetch_json(url, timeout=None):
            plugin = url.rsplit('/', 1)[-1]
            if plugin in fake_data:
                return {'data': fake_data[plugin], 'time_since_update': 1.0}
            return {'hostname': 'UNRAID', 'total': 20.0}
        exec(compile(out, '<out>', 'exec'), env)
        env['fetch_json'] = fake_fetch_json
        env['poll_unraid_and_scrutiny']()
        read = env['TELEMETRY']['unraid']
        self.assertTrue(read['online'])
        self.assertEqual(read['fs'], [{'mnt_point': '/mnt/user'}])
        self.assertEqual(read['cons'], [{'name': 'frigate'}])
        self.assertEqual(read['cpu_temp'], 49)
        # A bare v4-shaped list must pass through untouched.
        self.assertEqual(env['_dashboard_glances']([1, 2]), [1, 2])

    def test_idempotent(self):
        once = self.patch(self.FIXTURE)
        self.assertEqual(self.patch(once), once)

    def test_unexpected_shape_raises(self):
        from backend_patch import patch_glances_v5
        with self.assertRaises(ValueError):
            patch_glances_v5(self.FIXTURE.replace('api/4/fs', 'api/4/fstype'))


class UnraidUptimeTests(unittest.TestCase):
    """Glances 5 returns /uptime as {'seconds': N}, so the Unraid card showed 'up Online'. The patch formats
    the seconds like Proxmox's uptime ('5d 4h'); strings and missing values keep the old behaviour."""

    HELPERS = '''
import re
def compact_uptime(raw_str):
    if not raw_str:
        return "Online"
    m_dh = re.search(r'(\\d+)\\s*d(?:ays?)?\\s*(\\d+)\\s*h', str(raw_str))
    return m_dh.group(0) if m_dh else str(raw_str)[:16]
def format_seconds_uptime(seconds):
    seconds = int(seconds or 0)
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    mins = (seconds % 3600) // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"
'''

    LINE = "return compact_uptime(uptime if isinstance(uptime, str) else 'Online')"

    def fixture(self):
        from backend_patch import patch_unraid_uptime
        source = self.HELPERS + '\ndef map_uptime(uptime):\n    ' + self.LINE + '\n'
        return patch_unraid_uptime(source)

    def evaluate(self, uptime):
        env = {}
        exec(compile(self.fixture(), '<out>', 'exec'), env)
        return env['map_uptime'](uptime)

    def test_formats_glances5_seconds(self):
        self.assertEqual(self.evaluate({'seconds': 449610, 'time_since_update': 2.0}), '5d 4h')
        self.assertEqual(self.evaluate({'seconds': 7300}), '2h 1m')

    def test_keeps_string_and_missing_behaviour(self):
        self.assertEqual(self.evaluate('13 days, 4:23'), '13 days, 4:23')
        self.assertEqual(self.evaluate(None), 'Online')
        self.assertEqual(self.evaluate({}), 'Online')
        self.assertEqual(self.evaluate({'seconds': 0}), 'Online')

    def test_idempotent_and_guarded(self):
        from backend_patch import patch_unraid_uptime
        once = patch_unraid_uptime(self.HELPERS + '\ndef map_uptime(uptime):\n    ' + self.LINE + '\n')
        self.assertEqual(patch_unraid_uptime(once), once)
        with self.assertRaises(ValueError):
            patch_unraid_uptime(self.HELPERS)


if __name__ == '__main__':
    unittest.main()