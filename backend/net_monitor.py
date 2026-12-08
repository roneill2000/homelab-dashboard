"""Network throughput per machine (Task Manager style): 5 s samples, 24 h history."""
import json
import threading
import time
import urllib.request

HOSTS = (  # id, name, source url, kind
    ('proxmox', 'Proxmox', 'http://192.168.0.3:61209/', 'counters'),
    ('unraid', 'Unraid', 'http://192.168.0.4:61208/api/5/network', 'glances'),  # Glances 5 since 7 Dec 2026
    ('orangepi', 'Orange Pi', 'http://192.168.0.10:61209/', 'counters'),
)
_lock = threading.Lock()
_latest = {}
_prev = {}
_recent = {}  # last 3 rate samples per host, so the live number is a 15 s average like Task Manager


def initialize(connect):
    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS net_samples (id TEXT, ts INTEGER, rx_bps REAL, tx_bps REAL, PRIMARY KEY(id, ts))')


def read(url, kind):
    with urllib.request.urlopen(url, timeout=3) as r:
        data = json.loads(r.read(65536))
    if kind == 'glances':  # Glances 4: bare list; Glances 5: {"data": [...]} with *_cumul counters
        rows = data.get('data') if isinstance(data, dict) else data
        # Unraid's uplink is eth0
        row = next((x for x in rows if isinstance(x, dict) and x.get('interface_name') == 'eth0'), {})
        rx = row.get('bytes_recv_gauge', row.get('bytes_recv_cumul'))
        tx = row.get('bytes_sent_gauge', row.get('bytes_sent_cumul'))
        # Glances v4: bytes_sent/recv are per-refresh deltas; the *_gauge fields are the cumulative counters.
        # Glances 5 has no per-interface link-speed field, so speed stays unknown there.
        speed = row.get('speed')
        return dict(rx=rx, tx=tx, speed_mbps=int(speed / 1048576) if isinstance(speed, (int, float)) and speed else None)
    return dict(rx=data.get('rx_bytes'), tx=data.get('tx_bytes'), speed_mbps=data.get('speed_mbps'))


def rates(prev, cur, seconds):
    """Bits per second; None across a counter reset or a gap, never a fake zero."""
    if not prev or seconds <= 0 or seconds > 60:
        return None, None
    out = []
    for k in ('rx', 'tx'):
        a, b = prev.get(k), cur.get(k)
        out.append((b - a) * 8 / seconds if isinstance(a, int) and isinstance(b, int) and b >= a else None)
    return tuple(out)


def sample(connect, now):
    rows = []
    for key, name, url, kind in HOSTS:
        try:
            cur = read(url, kind)
            ok = isinstance(cur.get('rx'), int) and isinstance(cur.get('tx'), int)
        except Exception:
            cur, ok = {}, False
        prev = _prev.get(key)
        rx, tx = rates(prev[1] if prev else None, cur, now - prev[0] if prev else 0) if ok else (None, None)
        if ok:
            _prev[key] = (now, cur)
        if rx is not None:
            _recent.setdefault(key, []).append((rx, tx)); _recent[key] = _recent[key][-3:]
        recent = _recent.get(key) or []
        avg = lambda i: sum(r[i] for r in recent if r[i] is not None) / max(1, sum(r[i] is not None for r in recent)) if recent else None
        with _lock:
            _latest[key] = dict(id=key, name=name, online=ok, rx_bps=avg(0) if ok else None, tx_bps=avg(1) if ok else None, link_mbps=cur.get('speed_mbps'), sampled_at=now if ok else _latest.get(key, {}).get('sampled_at'))
        if rx is not None:
            rows.append((key, int(now), rx, tx))
    with connect() as db:
        db.executemany('INSERT OR REPLACE INTO net_samples VALUES (?,?,?,?)', rows)
        db.execute('DELETE FROM net_samples WHERE ts<?', (int(now) - 86400,))


def start(connect):
    initialize(connect)
    def loop():
        while True:
            try:
                sample(connect, time.time())
            except Exception as exc:
                print('Network collector:', type(exc).__name__, flush=True)
            time.sleep(5)
    threading.Thread(target=loop, name='net-history', daemon=True).start()


def _round_rate(v):
    # 19 Nov 2026 (Spec 1, Part D): history rates are integers - a 5 s byte-counter sample has no sub-byte precision.
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return int(round(v))


def snapshot(connect, window, bucket, aggregate):
    totals = {}
    with connect() as db:
        rows = db.execute('SELECT id, ts, rx_bps, tx_bps FROM net_samples WHERE ts>=? ORDER BY id, ts', (int(time.time()) - window,)).fetchall()
        # Data moved = sum of 5 s rate samples; gaps add nothing, so totals are a floor. coverage = share of the period sampled.
        for label, seconds in (('1h', 3600), ('24h', 86400)):
            for key, rx, tx, n in db.execute('SELECT id, SUM(rx_bps), SUM(tx_bps), COUNT(*) FROM net_samples WHERE ts>=? GROUP BY id', (int(time.time()) - seconds,)):
                totals.setdefault(key, {})[label] = dict(rx_bytes=(rx or 0) * 5 / 8, tx_bytes=(tx or 0) * 5 / 8, coverage=round(min(1, n * 5 / seconds), 2))
    hist = aggregate(rows, bucket, metrics=('rx_bps', 'tx_bps'))
    for points in hist.values():
        for point in points:
            point['rx_bps'] = _round_rate(point.get('rx_bps'))
            point['tx_bps'] = _round_rate(point.get('tx_bps'))
    with _lock:
        latest = {k: dict(v) for k, v in _latest.items()}
    out = []
    for key, name, *_ in HOSTS:
        item = latest.get(key, dict(id=key, name=name, online=False))
        for field in ('rx_bps', 'tx_bps'):
            item[field] = _round_rate(item.get(field))
        item['history'] = hist.get(key, [])
        item['totals'] = totals.get(key, {})
        out.append(item)
    return dict(hosts=out, sample_seconds=5, bucket_seconds=bucket, source='Interface byte counters (Proxmox enp2s0, Unraid eth0, Pi end0)')
