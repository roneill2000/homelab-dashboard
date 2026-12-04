"""Local preview; all control actions are disabled."""
import gzip
import os
import re
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import urllib.parse
import urllib.request

BASE = Path(__file__).resolve().parent.parent  # repo root: index.html lives there
import sys
sys.path.insert(0, str(BASE / 'backend'))
(BASE / '.preview').mkdir(exist_ok=True)
os.environ['HOMELAB_METRICS_DB'] = str(BASE / '.preview/metrics.sqlite3')
import qwen_proxy
import storage_monitor
import ai_monitor   # only for the preview fallback: the deployed answer exists once the patch is live
storage_monitor.activity_monitor.TELEMETRY = 'http://192.168.0.2/api/telemetry'
# The unified temperature series (SPEC-c200-temps-20261203) are sampled from the live dashboard's own answers, so a
# preview graphs the same 24 h history as production without running a second probe anywhere on the fleet.
storage_monitor.FLEET_URL = 'http://192.168.0.2/api/fleet'
storage_monitor.start()

# Read-only GET routes the app polls, proxied to the live dashboard (SPEC 2026-11-19 Part C.3): previews then
# work across all tabs with zero 404 banners. POST stays 405 for everything (do_POST below).
LIVE_PROXY_PATHS = {'/api/fleet', '/api/updates', '/api/events', '/api/maintenance', '/api/qwen',
                    '/api/ai/live', '/api/ai/queue', '/api/ai/monitor', '/api/downloads', '/api/debrid',
                    '/api/nightly-fine'}
LIVE_BASE = 'http://192.168.0.2'
# The live dashboard's answer for /api/ai/monitor comes from the patch on the UI. Until that patch is deployed the
# preview builds the same payload here, with the same gating as the dashboard's collector (SPEC 2026-12-02 Part B.4).
AI_MONITOR_LIVE_WINDOW = 30
FONT_NAME = re.compile(r'[a-z0-9-]+\.woff2')
STATIC_APP = re.compile(r'app\.[a-f0-9]{12}\.(js|css)')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlparse(self.path)
        try:
            if path.path == '/api/storage':
                qs = urllib.parse.parse_qs(path.query)
                try:
                    window = int(qs.get('window', ['3600'])[0])
                    sections = storage_monitor.parse_sections(qs.get('sections', [''])[0])
                except ValueError:
                    self.send_error(400, 'Invalid storage query')
                    return
                body = storage_monitor.cached_snapshot(window, sections=sections)
                content_type = 'application/json'
            elif path.path == '/api/ai/monitor':
                try:
                    with urllib.request.urlopen(LIVE_BASE + path.path, timeout=15) as response:
                        body = response.read(1048576)
                    # An unpatched dashboard answers an unknown /api path with the HTML shell and a 200, so the
                    # body must be checked before it is used.
                    if not isinstance(json.loads(body.decode()), dict):
                        body = b''
                except Exception:
                    body = b''
                if not body:
                    ai_monitor.request_live(AI_MONITOR_LIVE_WINDOW)   # the same 'someone is watching' gate
                    ai_monitor.monitor_collect()                      # read-only: the engine and the PC exporter
                    body = json.dumps(ai_monitor.monitor_snapshot()).encode()
                content_type = 'application/json'
            elif path.path in LIVE_PROXY_PATHS:
                with urllib.request.urlopen(LIVE_BASE + path.path + ('?' + path.query if path.query else ''), timeout=15) as response:
                    body = response.read(1048576)
                    content_type = response.headers.get('Content-Type') or 'application/json'
            elif path.path == '/api/agents':
                # The live dashboard only answers this once the Proxmox-side probe is deployed (SPEC 2026-11-19
                # Part 3); until then the preview serves the same graceful 'unavailable' body the app renders.
                try:
                    with urllib.request.urlopen(LIVE_BASE + '/api/agents', timeout=10) as response:
                        body = response.read(1048576)
                        content_type = response.headers.get('Content-Type') or 'application/json'
                except Exception:
                    body = json.dumps(dict(ok=False, available=False)).encode()
                    content_type = 'application/json'
            elif path.path.startswith('/api/media/poster/'):
                with urllib.request.urlopen(LIVE_BASE + path.path, timeout=15) as response:
                    body = response.read(1048576)
                    content_type = response.headers.get('Content-Type') or 'image/jpeg'
            elif path.path.startswith('/static/fonts/'):
                fname = path.path[len('/static/fonts/'):]
                fpath = BASE / 'fonts' / fname
                if FONT_NAME.fullmatch(fname) and fpath.is_file():
                    body = fpath.read_bytes()
                    content_type = 'font/woff2'
                else:
                    self.send_error(404)
                    return
            elif path.path.startswith('/static/app.'):
                name = path.path[len('/static/app.'):]
                fpath = BASE / 'static' / ('app.' + name)
                if STATIC_APP.fullmatch('app.' + name) and fpath.is_file():
                    body = fpath.read_bytes()
                    content_type = 'application/javascript; charset=utf-8' if name.endswith('.js') else 'text/css; charset=utf-8'
                else:
                    self.send_error(404)
                    return
            elif path.path in ('/api/telemetry', '/api/widget', '/static/react.js', '/static/react-dom.js', '/icon.svg', '/manifest.json'):
                with urllib.request.urlopen(LIVE_BASE + path.path, timeout=10) as response:
                    body = response.read()
                    content_type = response.headers.get('Content-Type')
            elif path.path == '/':
                body = (BASE / 'index.html').read_bytes()
                content_type = 'text/html; charset=utf-8'
            else:
                self.send_error(404)
                return
            ct = content_type or ''
            # Same rule as the live server: gzip only from 256 B (smaller bodies grow) and only when the client
            # names gzip with a quality above zero (gzip;q=0 is refused).
            gz = qwen_proxy.accepts_gzip_header(self.headers.get('Accept-Encoding', '')) and len(body) >= 256 and \
                ('json' in ct or 'text/html' in ct or ct.startswith('application/javascript') or ct.startswith('text/css'))
            if gz:
                body = gzip.compress(body, compresslevel=6, mtime=0)
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Vary', 'Accept-Encoding')
            if gz:
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(502)
    def do_POST(self):
        self.send_error(405, 'Actions disabled in preview')
    def log_message(self, *_):
        pass

ThreadingHTTPServer(('127.0.0.1', 8799), Handler).serve_forever()
