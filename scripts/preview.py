"""Local preview; all control actions are disabled."""
import gzip
import os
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
import storage_monitor
storage_monitor.activity_monitor.TELEMETRY = 'http://192.168.0.2/api/telemetry'
storage_monitor.start()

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
            elif path.path.startswith('/static/fonts/'):
                fname = path.path[len('/static/fonts/'):]
                fpath = BASE / 'fonts' / fname
                if fpath.is_file():
                    body = fpath.read_bytes()
                    content_type = 'font/woff2'
                else:
                    self.send_error(404)
                    return
            elif path.path in ('/api/telemetry', '/api/widget', '/static/react.js', '/static/react-dom.js', '/icon.svg', '/manifest.json'):
                with urllib.request.urlopen('http://192.168.0.2' + path.path, timeout=10) as response:
                    body = response.read()
                    content_type = response.headers.get('Content-Type')
            elif path.path == '/':
                body = (BASE / 'index.html').read_bytes()
                content_type = 'text/html; charset=utf-8'
            else:
                self.send_error(404)
                return
            ct = content_type or ''
            gz = ('gzip' in self.headers.get('Accept-Encoding', '').lower()
                  and len(body) > 0 and ('json' in ct or 'text/html' in ct))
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
