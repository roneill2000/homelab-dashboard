#!/usr/bin/env python3
"""
Centralized Syslog Monitor, Automated Parser & Homelab Command API
Runs on Proxmox VE (192.168.0.3:8999)
"""

import os
import glob
import html
import re
import json
import time
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import threading

PORT = 8999
LOG_DIR = "/var/log/remote"
FONT_DIR = "/mnt/share/repos/homelab-dashboard/fonts"
FONT_MAP = {"google-sans-flex": "google-sans-flex-latin-", "roboto-flex": "roboto-flex-latin-",
           "google-sans-code": "google-sans-code-latin-", "material-symbols-rounded": "material-symbols-rounded-"}
_font_cache = {}

# Error detection patterns
CRITICAL_PATTERNS = [
    re.compile(r"(?i)\b(kernel:.*(panic|oops|bug:|hung_task|out of memory|oom-killer))\b"),
    re.compile(r"(?i)\b(ext4-fs error|blk_update_request: I/O error|mmc\d*: error|BTRFS error|XFS.*error)\b"),
    re.compile(r"(?i)\b(segfault at|core dumped|hardware error|mce: \[Hardware Error\])\b"),
    re.compile(r"(?i)\b(pihole-FTL.*(fatal|failed|terminated))\b"),
]

WARNING_PATTERNS = [
    re.compile(r"(?i)\b(Failed to start [a-zA-Z0-9_\-\.@]+service)\b"),
    re.compile(r"(?i)\b(Main process exited, code=exited, status=[1-9]\d*)\b"),
    re.compile(r"(?i)\b(link is down|carrier lost)\b"),
    re.compile(r"(?i)\b(DNS-HEALTH FAIL)\b"),
    re.compile(r"(?i)\b(deauthenticated due to local deauth request)\b"),
    re.compile(r"(?i)\b(read-only file system|journal commit I/O error)\b"),
]

# Severity used by the /api/logs level filter and the stream colours (same words, client and server).
SEV_CRIT_RE = re.compile(r"(?i)panic|oops|fatal|critical|segfault|oom-killer")
SEV_WARN_RE = re.compile(r"(?i)error|warn|fail|dropped|link is down|deauthenticated")

lock = threading.Lock()
alerts = []          # list of dicts: {"timestamp": str, "host": str, "level": str, "msg": str, "ts": float}
file_positions = {}  # filepath: offset
cleared_before_ts = 0.0
acked_before_ts = 0.0   # alerts at/before this ts are acknowledged: kept in the feed, ignored for status
snoozed_until = 0.0     # epoch seconds; while now < this the status reports Snoozed
STATE_PATH = os.environ.get("SYSLOG_MONITOR_STATE", "/var/lib/syslog-monitor/state.json")


def load_state():
    """Restore acked_before_ts and snoozed_until so they survive a restart."""
    global acked_before_ts, snoozed_until
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        acked_before_ts = float(data.get("acked_before_ts", 0.0))
        snoozed_until = float(data.get("snoozed_until", 0.0))
    except Exception:
        pass


def save_state():
    """Atomic write of the ack/snooze state: temp file, then rename."""
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"acked_before_ts": acked_before_ts, "snoozed_until": snoozed_until}, f)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass


load_state()

ISO_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)")


def parse_line_ts(line, fallback_ts=None):
    """Parse ISO-8601 timestamp at start of syslog line into epoch seconds and display string."""
    m = ISO_TS_RE.match(line)
    if m:
        raw = m.group(1)
        try:
            dt = datetime.fromisoformat(raw)
            return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return (fallback_ts or time.time()), raw[:19].replace("T", " ")
    now = fallback_ts or time.time()
    return now, datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")


def normalized_line(host, line):
    """Dedup key: the message without transport timestamp, host prefix or PID.
    Mirrors normalized() in backend/log_monitor.py."""
    text = ISO_TS_RE.sub("", line, count=1).strip()
    while host and text.casefold().startswith(host.casefold() + " "):
        text = text[len(host) + 1:]
    return re.sub(r"\b([\w.-]+)\[\d+\]:", r"\1:", text)


def scan_initial_logs():
    """Scan existing log files on startup for recent errors within the last 24 hours."""
    global alerts, file_positions
    cutoff = time.time() - 86400
    log_files = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if not os.path.islink(f)]

    for fpath in sorted(log_files):
        host = os.path.basename(fpath).replace(".log", "")
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 400000), os.SEEK_SET)
                if f.tell() > 0:
                    f.readline()  # discard partial line
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    check_line_for_alerts(host, line, cutoff_ts=cutoff)
                file_positions[fpath] = f.tell()
        except Exception:
            pass


def check_line_for_alerts(host, line, cutoff_ts=None):
    """Check a single log line against critical and warning patterns."""
    global alerts
    level = None
    for pattern in CRITICAL_PATTERNS:
        if pattern.search(line):
            level = "CRITICAL"
            break
    if not level:
        for pattern in WARNING_PATTERNS:
            if pattern.search(line):
                level = "WARNING"
                break

    if level:
        ts, ts_str = parse_line_ts(line)
        if cutoff_ts and ts < cutoff_ts:
            return
        if ts <= cleared_before_ts:
            return

        alert_entry = {
            "timestamp": ts_str,
            "host": host,
            "level": level,
            "msg": line,
            "ts": ts,
            "key": normalized_line(host, line),
        }
        with lock:
            dup = next((a for a in alerts
                        if a["host"] == host and a["level"] == level
                        and a.get("key", normalized_line(host, a["msg"])) == alert_entry["key"]), None)
            if dup is not None:
                dup["count"] = dup.get("count", 1) + 1
                dup["ts"] = max(dup["ts"], ts)
                dup["timestamp"] = ts_str
            else:
                alert_entry["count"] = 1
                alerts.append(alert_entry)
                if len(alerts) > 150:
                    alerts.pop(0)


def tail_logs_worker():
    """Worker thread that continuously polls for new log lines."""
    global file_positions
    while True:
        try:
            log_files = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if not os.path.islink(f)]
            for fpath in log_files:
                host = os.path.basename(fpath).replace(".log", "")
                if fpath not in file_positions:
                    file_positions[fpath] = os.path.getsize(fpath)
                    continue

                curr_size = os.path.getsize(fpath)
                last_pos = file_positions[fpath]

                if curr_size < last_pos:
                    last_pos = 0

                if curr_size > last_pos:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(last_pos)
                        for line in f:
                            line = line.strip()
                            if line:
                                check_line_for_alerts(host, line)
                        file_positions[fpath] = f.tell()
        except Exception:
            pass
        time.sleep(1.0)


def get_stats():
    """Calculate 24h stats for Homelab Command Center and Syslog UI."""
    now = time.time()
    cutoff_24h = max(now - 86400, cleared_before_ts)
    cutoff_active = now - 3600  # active within 60 mins (some quiet containers log hourly)

    log_files = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if not os.path.islink(f)]
    total_nodes = len(log_files)
    active_nodes = 0
    hosts_meta = []

    for fpath in sorted(log_files):
        h = os.path.basename(fpath).replace(".log", "")
        try:
            st = os.stat(fpath)
            is_active = st.st_mtime >= cutoff_active
            if is_active:
                active_nodes += 1
            hosts_meta.append({
                "host": h,
                "size_kb": round(st.st_size / 1024, 1),
                "last_seen_sec": max(0, int(now - st.st_mtime)),
                "active": is_active,
            })
        except Exception:
            pass

    with lock:
        recent_alerts = [a for a in alerts if a["ts"] >= cutoff_24h]
        unacked = [a for a in recent_alerts if a["ts"] > acked_before_ts]
        crit_count = sum(1 for a in unacked if a["level"] == "CRITICAL")
        warn_count = sum(1 for a in unacked if a["level"] == "WARNING")
        last_alert_msg = "None"
        if unacked:
            last = sorted(unacked, key=lambda x: x["ts"])[-1]
            # Strip leading ISO timestamp from msg for cleaner display
            clean_msg = ISO_TS_RE.sub("", last["msg"]).strip()
            last_alert_msg = f"[{last['level']}] {last['host']}: {clean_msg}"
            if len(last_alert_msg) > 95:
                last_alert_msg = last_alert_msg[:92] + "..."

    status = "Healthy"
    if crit_count > 0:
        status = "Critical"
    elif warn_count > 0:
        status = "Warning"
    if now < snoozed_until and crit_count == 0:
        status = "Snoozed"   # snooze mutes warnings only; criticals always show Critical

    return {
        "status": status,
        "active_nodes": active_nodes,
        "total_nodes": total_nodes,
        "errors_24h": crit_count,
        "critical_24h": crit_count,
        "warnings_24h": warn_count,
        "total_alerts_24h": len(recent_alerts),
        "unacked_24h": len(unacked),
        "acked_before_ts": acked_before_ts,
        "snoozed_until": snoozed_until,
        "last_alert": last_alert_msg,
        "hosts": hosts_meta,
        "timestamp": datetime.now().isoformat(),
    }


class SyslogHandler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, format, *args):
        pass

    def _send_bytes(self, status, content_type, body_bytes, head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body_bytes)))
        if status == 200 and content_type.startswith("font/"):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Connection", "close")
        self.end_headers()
        if not head_only:
            self.wfile.write(body_bytes)

    def _same_origin(self):
        # Browsers send Origin on POST; the dashboard backend (urllib) sends none. Any browser request must come from
        # a page whose origin host matches this request's Host (this page directly, or via the logs.lan proxy).
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def do_OPTIONS(self):
        self._send_bytes(204, "text/plain", b"", head_only=True)

    def do_HEAD(self):
        self.handle_get_or_head(head_only=True)

    def do_GET(self):
        self.handle_get_or_head(head_only=False)

    def do_POST(self):
        global alerts, cleared_before_ts, acked_before_ts, snoozed_until
        parsed = urlparse(self.path)
        if parsed.path == "/api/ack":
            if not self._same_origin():
                self._send_bytes(403, "application/json", b'{"error":"cross-origin request refused"}')
                return
            acked_before_ts = time.time()
            save_state()
            payload = json.dumps({"ok": True, "acked_before_ts": acked_before_ts}).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", payload)
            return
        if parsed.path == "/api/snooze":
            if not self._same_origin():
                self._send_bytes(403, "application/json", b'{"error":"cross-origin request refused"}')
                return
            qs = parse_qs(parsed.query)
            try:
                hours = min(max(float(qs.get("hours", ["2"])[0]), 0.25), 24.0)
            except ValueError:
                hours = 2.0
            snoozed_until = time.time() + hours * 3600
            save_state()
            payload = json.dumps({"ok": True, "snoozed_until": snoozed_until}).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", payload)
            return
        if parsed.path == "/api/clear":
            if not self._same_origin():
                self._send_bytes(403, "application/json", b'{"error":"cross-origin request refused"}')
                return
            with lock:
                alerts.clear()
                cleared_before_ts = time.time()
            payload = json.dumps({"ok": True, "status": "Healthy", "cleared_at": cleared_before_ts}).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", payload)
            return
        self._send_bytes(404, "application/json", b'{"error":"not found"}')

    def handle_get_or_head(self, head_only=False):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        # HOMELAB_NIGHTLY_SNAPSHOT_V1
        if path == '/api/nightly-snapshot':
            from pathlib import Path
            from homelab_log_snapshot import snapshot
            try:
                payload = snapshot(Path(LOG_DIR), CRITICAL_PATTERNS, WARNING_PATTERNS)
                self._send_bytes(200, 'application/json; charset=utf-8', json.dumps(payload).encode('utf-8'), head_only)
            except Exception:
                self._send_bytes(503, 'application/json', b'{"error":"Snapshot unavailable"}', head_only)
            return
        # HOMELAB_GROUP_RECENT_V1
        if path == '/api/group-recent':
            from pathlib import Path
            from homelab_log_snapshot import group_recent
            try:
                gid = query.get('id', [''])[0]
                since = float(query.get('since', [''])[0])
            except (ValueError, IndexError):
                self._send_bytes(400, 'application/json', b'{"error":"id and since are required"}', head_only)
                return
            if not gid:
                self._send_bytes(400, 'application/json', b'{"error":"id and since are required"}', head_only)
                return
            try:
                payload = group_recent(Path(LOG_DIR), gid, since, CRITICAL_PATTERNS, WARNING_PATTERNS)
                self._send_bytes(200, 'application/json; charset=utf-8', json.dumps(payload).encode('utf-8'), head_only)
            except Exception:
                self._send_bytes(503, 'application/json', b'{"error":"group-recent unavailable"}', head_only)
            return
        if path == "/api/status":
            stats = get_stats()
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(stats).encode("utf-8"), head_only)
            return

        if path == "/api/alerts":
            cutoff_24h = max(time.time() - 86400, cleared_before_ts)
            with lock:
                res = sorted([a for a in alerts if a["ts"] >= cutoff_24h], key=lambda x: x["ts"], reverse=True)[:60]
                res = [dict(a, count=a.get("count", 1), acknowledged=a["ts"] <= acked_before_ts) for a in res]
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(res).encode("utf-8"), head_only)
            return

        if path == "/api/logs":
            host = query.get("host", ["all"])[0]
            search = query.get("q", [""])[0].lower()
            limit = min(int(query.get("limit", [200])[0]), 500)
            level = query.get("level", ["all"])[0]

            lines = []
            log_files = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if not os.path.islink(f)]
            by_host = {os.path.basename(f)[:-len(".log")]: f for f in log_files}
            target_files = log_files if host == "all" else ([by_host[host]] if host in by_host else [])
            per_file_tail = 80000 if host == "all" else 250000

            for fpath in target_files:
                if not os.path.exists(fpath):
                    continue
                h_name = os.path.basename(fpath).replace(".log", "")
                try:
                    mtime = os.path.getmtime(fpath)
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(0, os.SEEK_END)
                        size = f.tell()
                        f.seek(max(0, size - per_file_tail), os.SEEK_SET)
                        if f.tell() > 0:
                            f.readline()
                        file_lines = f.readlines()
                        for idx, raw_line in enumerate(file_lines):
                            line = raw_line.strip()
                            if not line:
                                continue
                            if search and search not in line.lower() and search not in h_name.lower():
                                continue
                            line_level = "crit" if SEV_CRIT_RE.search(line) else ("warn" if SEV_WARN_RE.search(line) else "info")
                            if level == "crit" and line_level != "crit":
                                continue
                            if level == "warn" and line_level not in ("warn", "crit"):
                                continue
                            ts, _ = parse_line_ts(line, fallback_ts=mtime - (len(file_lines) - idx) * 0.001)
                            lines.append({"host": h_name, "line": line, "ts": ts, "level": line_level})
                except Exception:
                    pass

            lines.sort(key=lambda x: x["ts"])
            lines = [{"host": x["host"], "line": x["line"], "level": x["level"]} for x in lines[-limit:]]
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(lines).encode("utf-8"), head_only)
            return

        if path in ("/", "/index.html"):
            body = self.render_dashboard().encode("utf-8")
            self._send_bytes(200, "text/html; charset=utf-8", body, head_only)
            return

        if path.startswith("/fonts/"):
            name = path[len("/fonts/"):-len(".woff2")] if path.endswith(".woff2") else ""
            prefix = FONT_MAP.get(name)
            fp = _font_cache.get(name) if prefix else None
            if prefix and fp is None:
                m = glob.glob(os.path.join(FONT_DIR, prefix + "*.woff2"))
                if m:
                    fp = m[0]
                    _font_cache[name] = fp  # cache hits only; a miss retries on the next request
            if fp and os.path.isfile(fp):
                with open(fp, "rb") as fh:
                    self._send_bytes(200, "font/woff2", fh.read(), head_only)
                return
            self._send_bytes(404, "text/plain", b"Not Found", head_only)
            return

        if path == "/favicon.ico":
            svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#091613"/><circle cx="32" cy="32" r="14" fill="#a1d0c5"/></svg>'
            self._send_bytes(200, "image/svg+xml", svg, head_only)
            return

        self._send_bytes(404, "text/plain", b"Not Found", head_only)

    def render_dashboard(self):
        log_files = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if not os.path.islink(f)]
        hosts = sorted([os.path.basename(f).replace(".log", "") for f in log_files])
        safe_hosts = [h for h in hosts if re.fullmatch(r"[a-z0-9._-]+", h)]
        host_options = "".join(
            '<option value="%s">%s</option>' % (html.escape(h, quote=True), html.escape(h))
            for h in safe_hosts)

        return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<script>try{{const p=localStorage.getItem('syslog.theme');document.documentElement.dataset.theme=p||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');}}catch(e){{document.documentElement.dataset.theme='dark';}}</script>
<meta name="theme-color" content="#091613">
<title>Syslog Telemetry & Incident Stream · 192.168.0.3:8999</title>
<style>
:root{{
  color-scheme:dark;
  --md-ref-typeface-brand:'Google Sans Flex','Google Sans',Roboto,system-ui,sans-serif;
  --md-ref-typeface-code:'Google Sans Code','Roboto Mono',ui-monospace,monospace;
  --md-ref-typeface-plain:'Roboto Flex',Roboto,system-ui,sans-serif;
  --md-sys-shape-corner-extra-small:4px;--md-sys-shape-corner-small:8px;--md-sys-shape-corner-medium:12px;--md-sys-shape-corner-large:16px;--md-sys-shape-corner-full:9999px;
  --md-sys-color-background:#091613;
  --md-sys-color-error:#ffb4ab;
  --md-sys-color-error-container:#93000a;
  --md-sys-color-error-dim:#ff554a;
  --md-sys-color-inverse-on-surface:#263330;
  --md-sys-color-inverse-primary:#39665e;
  --md-sys-color-inverse-surface:#d7e6e1;
  --md-sys-color-on-background:#d7e6e1;
  --md-sys-color-on-error:#690005;
  --md-sys-color-on-error-container:#ffdad6;
  --md-sys-color-on-primary:#033730;
  --md-sys-color-on-primary-container:#8ebdb2;
  --md-sys-color-on-primary-fixed:#00201b;
  --md-sys-color-on-primary-fixed-variant:#204e46;
  --md-sys-color-on-secondary:#233430;
  --md-sys-color-on-secondary-container:#a7b9b4;
  --md-sys-color-on-secondary-fixed:#0e1e1b;
  --md-sys-color-on-secondary-fixed-variant:#394a46;
  --md-sys-color-on-surface:#d7e6e1;
  --md-sys-color-on-surface-variant:#b5cbc5;
  --md-sys-color-on-tertiary:#4c261b;
  --md-sys-color-on-tertiary-container:#e1a595;
  --md-sys-color-on-tertiary-fixed:#331108;
  --md-sys-color-on-tertiary-fixed-variant:#673b2f;
  --md-sys-color-outline:#7f9590;
  --md-sys-color-outline-variant:#364b46;
  --md-sys-color-primary:#a1d0c5;
  --md-sys-color-primary-container:#1f4d45;
  --md-sys-color-primary-dim:#cafbef;
  --md-sys-color-primary-fixed:#bcece1;
  --md-sys-color-primary-fixed-dim:#a1d0c5;
  --md-sys-color-scrim:#000000;
  --md-sys-color-secondary:#b8cac5;
  --md-sys-color-secondary-container:#394a46;
  --md-sys-color-secondary-dim:#d4e7e1;
  --md-sys-color-secondary-fixed:#d4e7e1;
  --md-sys-color-secondary-fixed-dim:#b8cac5;
  --md-sys-color-shadow:#000000;
  --md-sys-color-surface:#091613;
  --md-sys-color-surface-bright:#2f3c39;
  --md-sys-color-surface-container:#15221f;
  --md-sys-color-surface-container-high:#202c2a;
  --md-sys-color-surface-container-highest:#2a3734;
  --md-sys-color-surface-container-low:#111e1b;
  --md-sys-color-surface-container-lowest:#05100e;
  --md-sys-color-surface-dim:#091613;
  --md-sys-color-surface-tint:#a1d0c5;
  --md-sys-color-surface-variant:#364b46;
  --md-sys-color-tertiary:#f6b8a7;
  --md-sys-color-tertiary-container:#653a2e;
  --md-sys-color-tertiary-dim:#ffc0af;
  --md-sys-color-tertiary-fixed:#ffdbd1;
  --md-sys-color-tertiary-fixed-dim:#f6b8a7;
  --md-custom-green:#7cda9c;--md-custom-green-container:#00522c;--md-custom-amber:#dac84e;--md-custom-amber-container:#504700;
  --healthy:var(--md-custom-green);--warning:var(--md-custom-amber);--critical:var(--md-sys-color-error);
  --muted:var(--md-sys-color-on-surface-variant);--accent:var(--md-sys-color-primary);
  --bg:var(--md-sys-color-background);--text:var(--md-sys-color-on-background);
  --card:var(--md-sys-color-surface-container-low);--card-solid:var(--md-sys-color-surface-container);--border:var(--md-sys-color-outline-variant);
  --alert-warn-bg:var(--md-custom-amber-container);--alert-warn-fg:var(--md-custom-amber);
  --alert-crit-bg:var(--md-sys-color-error-container);--alert-crit-fg:var(--md-sys-color-error);
}}
:root[data-theme=light]{{
  color-scheme:light;
  --md-sys-color-background:#f7faf8;
  --md-sys-color-error:#ba1a1a;
  --md-sys-color-error-container:#ffdad6;
  --md-sys-color-error-dim:#a80710;
  --md-sys-color-inverse-on-surface:#eff1ef;
  --md-sys-color-inverse-primary:#a1d0c5;
  --md-sys-color-inverse-surface:#2d3130;
  --md-sys-color-on-background:#191c1b;
  --md-sys-color-on-error:#ffffff;
  --md-sys-color-on-error-container:#93000a;
  --md-sys-color-on-primary:#ffffff;
  --md-sys-color-on-primary-container:#8ebdb2;
  --md-sys-color-on-primary-fixed:#00201b;
  --md-sys-color-on-primary-fixed-variant:#204e46;
  --md-sys-color-on-secondary:#ffffff;
  --md-sys-color-on-secondary-container:#576864;
  --md-sys-color-on-secondary-fixed:#0e1e1b;
  --md-sys-color-on-secondary-fixed-variant:#394a46;
  --md-sys-color-on-surface:#191c1b;
  --md-sys-color-on-surface-variant:#404846;
  --md-sys-color-on-tertiary:#ffffff;
  --md-sys-color-on-tertiary-container:#e1a595;
  --md-sys-color-on-tertiary-fixed:#331108;
  --md-sys-color-on-tertiary-fixed-variant:#673b2f;
  --md-sys-color-outline:#707976;
  --md-sys-color-outline-variant:#c0c8c5;
  --md-sys-color-primary:#01362f;
  --md-sys-color-primary-container:#1f4d45;
  --md-sys-color-primary-dim:#2d5a52;
  --md-sys-color-primary-fixed:#bcece1;
  --md-sys-color-primary-fixed-dim:#a1d0c5;
  --md-sys-color-scrim:#000000;
  --md-sys-color-secondary:#51625e;
  --md-sys-color-secondary-container:#d4e7e1;
  --md-sys-color-secondary-dim:#455652;
  --md-sys-color-secondary-fixed:#d4e7e1;
  --md-sys-color-secondary-fixed-dim:#b8cac5;
  --md-sys-color-shadow:#000000;
  --md-sys-color-surface:#f7faf8;
  --md-sys-color-surface-bright:#f7faf8;
  --md-sys-color-surface-container:#eceeec;
  --md-sys-color-surface-container-high:#e6e9e6;
  --md-sys-color-surface-container-highest:#e0e3e1;
  --md-sys-color-surface-container-low:#f2f4f2;
  --md-sys-color-surface-container-lowest:#ffffff;
  --md-sys-color-surface-dim:#d8dbd8;
  --md-sys-color-surface-tint:#39665e;
  --md-sys-color-surface-variant:#dce4e1;
  --md-sys-color-tertiary:#4b241a;
  --md-sys-color-tertiary-container:#653a2e;
  --md-sys-color-tertiary-dim:#74473a;
  --md-sys-color-tertiary-fixed:#ffdbd1;
  --md-sys-color-tertiary-fixed-dim:#f6b8a7;
  --md-custom-green:#006d3c;--md-custom-green-container:#98f7b6;--md-custom-amber:#6a5f00;--md-custom-amber-container:#f7e467;
}}
  /* Fonts served by this script from the dashboard repo fonts dir (/fonts/*.woff2). */
  @font-face{{font-family:'Google Sans Flex';font-style:normal;font-weight:100 1000;font-display:swap;src:url('/fonts/google-sans-flex.woff2') format('woff2');}}
  @font-face{{font-family:'Roboto Flex';font-style:normal;font-weight:100 1000;font-display:swap;src:url('/fonts/roboto-flex.woff2') format('woff2');}}
  @font-face{{font-family:'Google Sans Code';font-style:normal;font-weight:100 1000;font-display:swap;src:url('/fonts/google-sans-code.woff2') format('woff2');}}
  @font-face{{font-family:'Material Symbols Rounded';font-style:normal;font-weight:400;font-display:block;src:url('/fonts/material-symbols-rounded.woff2') format('woff2');}}
  .msr{{font-family:'Material Symbols Rounded';font-weight:normal;font-style:normal;line-height:1;letter-spacing:normal;text-transform:none;display:inline-block;white-space:nowrap;direction:ltr;-webkit-font-smoothing:antialiased;font-variation-settings:'FILL' 0,'wght' 400,'GRAD' 0,'opsz' 24;font-size:20px;vertical-align:-4px;}}
  *{{box-sizing:border-box;margin:0;padding:0;}}
  body{{background:var(--bg);color:var(--text);font-family:var(--md-ref-typeface-plain);font-size:0.875rem;line-height:1.25rem;padding:20px 24px 40px;min-height:100vh;}}
  .container{{max-width:1520px;margin:0 auto;}}
  .header{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:14px;padding:16px 20px;margin-bottom:20px;background:var(--card);border:1px solid var(--border);border-radius:var(--md-sys-shape-corner-medium);}}
  .brand{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;}}
  .title{{font-family:var(--md-ref-typeface-brand);font-size:1.5rem;line-height:2rem;font-weight:400;display:flex;align-items:center;gap:10px;color:var(--md-sys-color-on-surface);}}
  .title .msr{{color:var(--accent);font-size:26px;}}
  .badge{{padding:4px 12px;border-radius:var(--md-sys-shape-corner-full);font-size:0.75rem;font-weight:500;letter-spacing:0.00625rem;border:0;}}
  .badge-healthy{{background:var(--md-custom-green-container);color:var(--healthy);}}
  .badge-warning{{background:var(--md-custom-amber-container);color:var(--warning);}}
  .badge-critical{{background:var(--md-sys-color-error-container);color:var(--critical);}}
  .badge-snoozed{{background:var(--md-sys-color-secondary-container);color:var(--md-sys-color-on-secondary-container);}}
  .header-actions{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;}}
  .btn{{display:inline-flex;align-items:center;gap:8px;padding:9px 16px;border-radius:var(--md-sys-shape-corner-full);font-family:var(--md-ref-typeface-plain);font-size:0.875rem;font-weight:500;letter-spacing:0.00625rem;border:0;background:var(--md-sys-color-secondary-container);color:var(--md-sys-color-on-secondary-container);cursor:pointer;text-decoration:none;transition:box-shadow .15s ease;}}
  .btn:hover{{box-shadow:0 1px 2px rgba(0,0,0,.3);}}
  .btn .msr{{font-size:18px;}}
  .btn-clear{{background:var(--md-sys-color-primary);color:var(--md-sys-color-on-primary);}}
  .stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-bottom:20px;}}
  .stat-card{{background:var(--md-sys-color-surface);border:1px solid var(--border);border-radius:var(--md-sys-shape-corner-medium);padding:16px 18px;}}
  .stat-label{{color:var(--muted);font-size:0.75rem;font-weight:500;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:6px;}}
  .stat-val{{font-family:var(--md-ref-typeface-brand);font-size:2.25rem;line-height:2.75rem;font-weight:400;font-variant-numeric:tabular-nums;color:var(--md-sys-color-on-surface);}}
  .stat-sub{{font-size:0.75rem;color:var(--muted);margin-top:4px;}}
  .host-pills{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px;}}
  .host-pill{{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:var(--md-sys-shape-corner-full);font-size:0.75rem;font-weight:500;background:var(--md-sys-color-surface-container-high);border:1px solid transparent;color:var(--md-sys-color-on-surface-variant);cursor:pointer;}}
  .host-pill.active{{background:var(--md-sys-color-secondary-container);border-color:var(--md-sys-color-outline-variant);color:var(--md-sys-color-on-secondary-container);}}
  .dot{{width:7px;height:7px;border-radius:50%;background:var(--healthy);}}
  .dot.idle{{background:var(--muted);}}
  .section-head{{display:flex;justify-content:space-between;align-items:center;margin:26px 0 10px;gap:10px;flex-wrap:wrap;}}
  .section-title{{font-family:var(--md-ref-typeface-brand);font-size:1.375rem;line-height:1.75rem;font-weight:400;color:var(--md-sys-color-on-surface);display:flex;align-items:center;gap:8px;}}
  .section-title .msr{{color:var(--accent);font-size:22px;}}
  .alerts-container{{background:var(--md-sys-color-surface);border:1px solid var(--border);border-radius:var(--md-sys-shape-corner-medium);padding:14px;margin-bottom:20px;max-height:220px;overflow-y:auto;}}
  .alert-row{{padding:8px 12px;border-radius:var(--md-sys-shape-corner-small);font-size:0.75rem;margin-bottom:6px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;font-family:var(--md-ref-typeface-code);}}
  .alert-row.acknowledged{{opacity:.5;}}
  .alert-critical{{background:var(--alert-crit-bg);color:var(--alert-crit-fg);}}
  .alert-warning{{background:var(--alert-warn-bg);color:var(--alert-warn-fg);}}
  .controls{{display:flex;gap:10px;margin-bottom:12px;flex-wrap:wrap;}}
  select,input{{background:var(--md-sys-color-surface);border:1px solid var(--border);color:var(--md-sys-color-on-surface);padding:10px 14px;border-radius:var(--md-sys-shape-corner-small);font-family:var(--md-ref-typeface-plain);font-size:0.875rem;outline:none;}}
  input{{flex:1;min-width:220px;}}
  select:focus,input:focus{{border-color:var(--accent);border-width:2px;padding:9px 13px;}}
  .logs-terminal{{background:var(--md-sys-color-surface-container-lowest);border:1px solid var(--border);border-radius:var(--md-sys-shape-corner-medium);padding:14px 16px;font-size:0.75rem;line-height:1.6;height:540px;overflow-y:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--md-ref-typeface-code);}}
  .log-line{{padding:3px 0;border-bottom:1px solid var(--border);}}
  .log-host{{color:var(--accent);font-weight:700;margin-right:8px;}}
  .log-warn{{color:var(--warning);}}
  .log-crit{{color:var(--critical);font-weight:700;}}
  @media (max-width:768px){{body{{padding:12px 12px 28px;}}.header{{padding:14px;}}.logs-terminal{{height:420px;}}.stat-val{{font-size:1.75rem;line-height:2.25rem;}}}}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="brand">
      <div class="title">
        <span class="msr" aria-hidden="true">monitoring</span><span>Central Syslog Collector</span>
        <span id="status-badge" class="badge badge-healthy">Healthy</span>
      </div>
      <span style="font-size: 12px; color: var(--muted);" id="last-update">Connecting...</span>
    </div>
    <div class="header-actions">
      <button class="btn btn-clear" id="clear-btn" onclick="clearAlerts()"><span class="msr">cancel</span>Clear Alerts</button>
      <button class="btn" id="pause-btn" onclick="togglePause()"><span class="msr">pause</span>Pause Stream</button>
      <button class="btn" id="theme-btn" onclick="toggleTheme()"><span class="msr">dark_mode</span>Theme</button>
      <a class="btn" href="http://192.168.0.2"><span class="msr">home</span>Homelab Command (.2)</a>
    </div>
  </div>

  <div class="stats">
    <div class="stat-card">
      <div class="stat-label">Reporting Nodes (60m)</div>
      <div class="stat-val" id="stat-nodes">-- / --</div>
      <div class="stat-sub">UDP :514 Rsyslog Collector</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Critical Errors (24h)</div>
      <div class="stat-val" id="stat-crit" style="color: var(--healthy);">0</div>
      <div class="stat-sub">Kernel / FS / Service Crashes</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Warnings (24h)</div>
      <div class="stat-val" id="stat-warn">0</div>
      <div class="stat-sub">Link Transitions / Wi-Fi Deauth</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Latest Incident</div>
      <div class="stat-val" style="font-size: 13px; font-weight: 500; margin-top: 4px; line-height: 1.4; word-break: break-word;" id="stat-last-alert">None</div>
    </div>
  </div>

  <div class="host-pills" id="host-pills"></div>

  <div class="section-head">
    <div class="section-title"><span class="msr" aria-hidden="true">warning</span>Anomaly Alerts (Last 24h)</div>
    <div class="header-actions">
      <button class="btn" id="ack-btn" onclick="ackAlerts()"><span class="msr">check</span>Acknowledge</button>
      <button class="btn" id="snooze-btn" onclick="snoozeAlerts(2)"><span class="msr">schedule</span>Snooze 2 h</button>
    </div>
  </div>
  <div class="alerts-container" id="alerts-box">
    <div style="color: var(--muted); font-size: 13px;">No anomalies detected. All systems reporting nominal.</div>
  </div>

  <div class="section-head">
    <div class="section-title"><span class="msr" aria-hidden="true">terminal</span>Unified Real-Time Syslog Stream</div>
  </div>
  <div class="controls">
    <select id="host-filter">
      <option value="all">All Devices (Chronological Merged Stream)</option>
      {host_options}
    </select>
    <select id="severity-filter" title="Severity filter">
      <option value="all">All severities</option>
      <option value="warn">Warnings &amp; errors</option>
      <option value="crit">Errors only</option>
    </select>
    <input type="text" id="search-input" placeholder="Filter logs by keyword (e.g. error, wlan, pihole, wireguard, smartd)...">
  </div>

  <div class="logs-terminal" id="terminal">Loading real-time syslog stream...</div>
</div>

<script>
  let autoScroll = true;
  let streamPaused = false;
  const terminal = document.getElementById('terminal');
  const hostFilter = document.getElementById('host-filter');
  const searchInput = document.getElementById('search-input');
  const severityFilter = document.getElementById('severity-filter');

  terminal.addEventListener('scroll', () => {{
    autoScroll = (terminal.scrollHeight - terminal.scrollTop - terminal.clientHeight) < 50;
  }});

  function selectHostPill(h) {{
    hostFilter.value = h;
    updateLogs();
    renderHostPills(window.__LAST_HOSTS__ || []);
  }}

  function renderHostPills(hosts) {{
    window.__LAST_HOSTS__ = hosts;
    const cur = hostFilter.value;
    const container = document.getElementById('host-pills');
    const allPill = `<div class="host-pill ${{cur === 'all' ? 'active' : ''}}" onclick="selectHostPill('all')"><span class="dot"></span>All Hosts (${{hosts.length}})</div>`;
    const pills = hosts.map(h => {{
      const age = h.last_seen_sec < 60 ? `${{h.last_seen_sec}}s` : h.last_seen_sec < 3600 ? `${{Math.round(h.last_seen_sec/60)}}m` : h.last_seen_sec < 86400 ? `${{(h.last_seen_sec/3600).toFixed(1)}}h` : `${{Math.round(h.last_seen_sec/86400)}}d`;
      return `<div class="host-pill ${{cur === h.host ? 'active' : ''}}" data-host="${{escHtml(h.host)}}" onclick="selectHostPill(this.dataset.host)">
        <span class="dot ${{h.active ? '' : 'idle'}}"></span>
        <span>${{escHtml(h.host)}}</span>
        <span style="color:var(--muted); font-size:11px;">${{age}}</span>
      </div>`;
    }}).join('');
    container.innerHTML = allPill + pills;
  }}

  async function clearAlerts() {{
    try {{
      await fetch('/api/clear', {{ method: 'POST' }});
      await updateStats();
      await updateAlerts();
    }} catch (e) {{}}
  }}

  function togglePause() {{
    streamPaused = !streamPaused;
    const btn = document.getElementById('pause-btn');
    btn.innerHTML = streamPaused ? '<span class="msr">play_arrow</span>Resume Stream' : '<span class="msr">pause</span>Pause Stream';
    if (!streamPaused) updateLogs();
  }}

  function toggleTheme() {{
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = next;
    try {{ localStorage.setItem('syslog.theme', next); }} catch (e) {{}}
    const b = document.getElementById('theme-btn');
    if (b) {{ const i = b.querySelector('.msr'); if (i) i.innerText = next === 'light' ? 'light_mode' : 'dark_mode'; }}
  }}

  async function ackAlerts() {{
    try {{ await fetch('/api/ack', {{ method: 'POST' }}); await updateStats(); await updateAlerts(); }} catch (e) {{}}
  }}

  async function snoozeAlerts(hours) {{
    try {{ await fetch('/api/snooze?hours=' + hours, {{ method: 'POST' }}); await updateStats(); await updateAlerts(); }} catch (e) {{}}
  }}

  function escHtml(s) {{
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }}

  async function updateStats() {{
    try {{
      const res = await fetch('/api/status');
      const data = await res.json();
      document.getElementById('stat-nodes').innerText = `${{data.active_nodes}} / ${{data.total_nodes}}`;
      const critEl = document.getElementById('stat-crit');
      critEl.innerText = data.critical_24h;
      critEl.style.color = data.critical_24h > 0 ? 'var(--critical)' : 'var(--healthy)';

      const warnEl = document.getElementById('stat-warn');
      warnEl.innerText = data.warnings_24h;
      warnEl.style.color = data.warnings_24h > 0 ? 'var(--warning)' : 'var(--text)';

      document.getElementById('stat-last-alert').innerText = data.last_alert;

      const badge = document.getElementById('status-badge');
      badge.className = 'badge badge-' + data.status.toLowerCase();
      badge.innerText = data.status;
      const lu = document.getElementById('last-update');
      if (data.snoozed_until && data.snoozed_until * 1000 > Date.now()) {{
        lu.innerText = 'Snoozed until ' + new Date(data.snoozed_until * 1000).toLocaleTimeString();
      }} else {{
        lu.innerText = 'Updated ' + new Date().toLocaleTimeString();
      }}
      if (data.hosts) renderHostPills(data.hosts);
    }} catch (e) {{}}
  }}

  async function updateAlerts() {{
    try {{
      const res = await fetch('/api/alerts');
      const list = await res.json();
      const box = document.getElementById('alerts-box');
      if (list.length === 0) {{
        box.innerHTML = '<div style="color: #34d399; font-size: 13px; font-weight: 600;">✓ Zero active anomalies. All monitored homelab nodes reporting nominal.</div>';
        return;
      }}
      box.innerHTML = list.map(a => `
        <div class="alert-row alert-${{a.level.toLowerCase()}}${{a.acknowledged ? ' acknowledged' : ''}}">
          <span style="font-weight:700;">[${{escHtml(a.level)}}]</span>${{a.count > 1 ? ' <span style="opacity:.75;">&times;' + a.count + '</span>' : ''}}
          <span style="color:var(--muted);">${{escHtml(a.timestamp)}}</span>
          <span style="color:var(--accent); font-weight:700;">${{escHtml(a.host)}}:</span>
          <span style="flex:1;">${{escHtml(a.msg)}}</span>
        </div>
      `).join('');
    }} catch (e) {{}}
  }}

  async function updateLogs() {{
    if (streamPaused) return;
    const host = hostFilter.value;
    const q = searchInput.value;
    try {{
      const res = await fetch(`/api/logs?host=${{encodeURIComponent(host)}}&q=${{encodeURIComponent(q)}}&level=${{encodeURIComponent(severityFilter.value)}}&limit=200`);
      const logs = await res.json();
      if (logs.length === 0) {{
        terminal.innerHTML = '<div style="color:var(--muted);">No matching log lines found.</div>';
        return;
      }}
      terminal.innerHTML = logs.map(item => {{
        let cls = 'log-line';
        const lv = item.level || (/panic|oops|fatal|critical|segfault|oom-killer/i.test(item.line) ? 'crit' : (/error|warn|fail|dropped|link is down|deauthenticated/i.test(item.line) ? 'warn' : 'info'));
        if (lv === 'crit') cls += ' log-crit';
        else if (lv === 'warn') cls += ' log-warn';
        return `<div class="${{cls}}"><span class="log-host">[${{escHtml(item.host)}}]</span>${{escHtml(item.line)}}</div>`;
      }}).join('');
      if (autoScroll) {{
        terminal.scrollTop = terminal.scrollHeight;
      }}
    }} catch (e) {{}}
  }}

  hostFilter.addEventListener('change', () => {{
    renderHostPills(window.__LAST_HOSTS__ || []);
    updateLogs();
  }});
  searchInput.addEventListener('input', updateLogs);
  severityFilter.addEventListener('change', updateLogs);

  setInterval(updateStats, 4000);
  setInterval(updateAlerts, 5000);
  setInterval(updateLogs, 3000);

  updateStats();
  updateAlerts();
  updateLogs();
</script>
</body>
</html>
"""


class ThreadedSyslogServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    scan_initial_logs()
    t = threading.Thread(target=tail_logs_worker, daemon=True)
    t.start()
    server = ThreadedSyslogServer(("0.0.0.0", PORT), SyslogHandler)
    print(f"Syslog Monitor (Threaded) listening on port {PORT}...")
    server.serve_forever()


if __name__ == "__main__":
    main()
