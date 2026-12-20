"""Read-only Glances collector with 24-hour, server-side disk history."""
import activity_monitor
import ai_history
import ai_telemetry
import energy_monitor
import gpu_monitor
import net_monitor
import ai_monitor
import concurrent.futures
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request

DB = os.environ.get('HOMELAB_METRICS_DB', '/var/lib/homelab-dashboard/metrics.sqlite3')
DISKS = [
    ('scratch', 'Proxmox scratch', '192.168.0.3', 'sda', '/mnt/share', 'SMB · n100 / Prowlarr'),
    ('array', 'Unraid array', '192.168.0.4', 'sdc', '/rootfs/mnt/disk1', 'Data disk · parity excluded'),
    ('cache', 'Unraid cache', '192.168.0.4', 'sdd', '/rootfs/mnt/cache', 'Cache pool · SSD'),
    ('parity', 'Unraid parity', '192.168.0.4', 'sdb', None, 'Parity I/O · separate from data'),
]
_latest, _previous = {}, {}
_lock = threading.Lock()
_started = False

def connect():
    db = sqlite3.connect(DB, timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    return db

def initialize():
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS capacity_samples (id TEXT, ts INTEGER, free_bytes REAL, size_bytes REAL, PRIMARY KEY(id, ts))')
        db.execute('CREATE TABLE IF NOT EXISTS samples (id TEXT, ts INTEGER, read_bps REAL, write_bps REAL, used_pct REAL, latency_ms REAL, PRIMARY KEY(id, ts))')
        db.execute(TEMP_TABLE)
        db.execute(TEMP_INDEX)

    activity_monitor.initialize(connect)
    gpu_monitor.initialize(connect)
    energy_monitor.initialize(connect)
    ai_history.initialize(connect)
    net_monitor.initialize(connect)

def rates(previous, current, seconds):
    """Glances gauges are cumulative; never divide an already-normalized rate."""
    if not previous or seconds <= 0 or seconds > 90:
        return None, None, None
    keys = ('read_bytes_gauge', 'write_bytes_gauge')
    if any(current.get(k) is None or previous.get(k) is None for k in keys):
        return None, None, None
    delta = [current[k] - previous[k] for k in keys]
    if min(delta) < 0:
        return None, None, None
    latency = None
    timing = ('read_time_gauge', 'write_time_gauge', 'read_count_gauge', 'write_count_gauge')
    if all(current.get(k) is not None and previous.get(k) is not None for k in timing):
        dt = [current[k] - previous[k] for k in timing]
        if min(dt) >= 0 and dt[2] + dt[3] > 0:
            latency = (dt[0] + dt[1]) / (dt[2] + dt[3])
    return delta[0] / seconds, delta[1] / seconds, latency

# Glances 5 (Unraid upgraded 7 Dec 2026) wraps answers in {"data": [...]} and renames the
# cumulative counters (*_cumul). Map them back to the v4 gauge names the consumers below
# already use. (v5 read_time/write_time are unreliable zeros, and v4 never had them, so
# latency stays as it was.)
_V5_RENAME = {
    'read_bytes_cumul': 'read_bytes_gauge',
    'write_bytes_cumul': 'write_bytes_gauge',
    'read_count_cumul': 'read_count_gauge',
    'write_count_cumul': 'write_count_gauge',
    'bytes_recv_cumul': 'bytes_recv_gauge',
    'bytes_sent_cumul': 'bytes_sent_gauge',
}


def _glances_rows(payload):
    """Normalise a Glances 4 (bare list) or Glances 5 ({"data": [...]}) answer to a list
    of dicts with v4 field names."""
    if isinstance(payload, dict) and isinstance(payload.get('data'), list):
        payload = payload['data']
    if not isinstance(payload, list):
        return payload
    return [{_V5_RENAME.get(k, k): v for k, v in row.items()} if isinstance(row, dict) else row
            for row in payload]


def _glances_get(host, endpoint):
    try:
        with urllib.request.urlopen('http://' + host + ':61208/api/4/' + endpoint, timeout=4) as response:
            data = json.load(response)
    except urllib.error.HTTPError:
        # Glances 5 (e.g. Unraid since 7 Dec 2026) serves the plugins under /api/5/.
        with urllib.request.urlopen('http://' + host + ':61208/api/5/' + endpoint, timeout=4) as response:
            data = json.load(response)
    return _glances_rows(data)


def fetch(host):
    out = {}
    for endpoint in ('diskio', 'fs'):
        out[endpoint] = _glances_get(host, endpoint)
    try:
        out['amps'] = _glances_get(host, 'amps')
    except Exception:
        out['amps'] = []
    return out

def collect():
    temps_now = int(time.time())   # the temperature sample runs on its own ~1-minute cadence inside this 10 s tick
    temps_futures = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {host: pool.submit(fetch, host) for host in ('192.168.0.3', '192.168.0.4')}
        ai_future=pool.submit(ai_monitor.collect)
        gpu_future=pool.submit(gpu_monitor.fetch)
        pc_future=pool.submit(energy_monitor.fetch_pc)
        downloads = {'sab':pool.submit(activity_monitor.sab_rate), 'rdt':pool.submit(activity_monitor.debrid_rate)}
        # The temperature sample rides along in this pool so its two local fetches never delay the 10 s tick.
        if temps_due(temps_now):
            temps_futures = [pool.submit(get_json, activity_monitor.TELEMETRY), pool.submit(get_json, FLEET_URL)]
        hosts = {}
        for host, future in futures.items():
            try:
                hosts[host] = future.result()
            except Exception:
                hosts[host] = None
        download_results = {}
        for name, future in downloads.items():
            try: download_results[name] = future.result()
            except Exception: download_results[name] = None
        temps_sources = [future.result() for future in temps_futures] if temps_futures else None
        if temps_sources is not None:
            try:
                collect_temps(connect, temps_now, *temps_sources)
            except Exception as exc:
                print('Temperature collector:', type(exc).__name__, flush=True)
    gpu_error=None
    try:gpu=gpu_future.result()
    except Exception as exc:
        # A failed probe keeps the row bare but records why, so the dashboard can say what the cause is
        # (the endpoint down, the token wrong, a slow response) instead of reporting a bare "Unavailable".
        gpu=None; gpu_error=f'{type(exc).__name__}: {exc}'[:300]
    now = int(time.time())
    gpu_monitor.collect(connect,gpu,now,error=gpu_error)
    try:pc_gpu=pc_future.result()
    except Exception:pc_gpu=None
    try:gpu_monitor.pc_collect(connect,pc_gpu,now)  # keeps the reading the energy log already has; no new requests to the PC
    except Exception as exc:print('PC GPU collector:',type(exc).__name__,flush=True)
    try:energy_monitor.collect(connect,hosts,pc_gpu,ai_monitor.pc_awake(now) is True,now)
    except Exception as exc:print('Energy collector:',type(exc).__name__,flush=True)
    rows, latest = [], {}
    for key, name, host, device, mount, description in DISKS:
        payload = hosts[host]
        disk = next((d for d in (payload or {}).get('diskio', []) if d.get('disk_name') == device), None)
        fs = next((f for f in (payload or {}).get('fs', []) if f.get('mnt_point') == mount), None)
        prev = _previous.get(key)
        read, write, latency = rates(prev[1] if prev else None, disk or {}, now - prev[0] if prev else 0)
        if disk:
            _previous[key] = (now, disk)
        else:
            _previous.pop(key, None)
        used = fs.get('percent') if fs else None
        latest[key] = dict(id=key, name=name, host=host, device=device, mount=mount, description=description,
                           online=disk is not None, sampled_at=now, read_bps=_round_rate(read), write_bps=_round_rate(write),
                           latency_ms=_round2(latency), busy_pct=None, used_pct=_round2(used),
                           size_bytes=fs.get('size') if fs else None,
                           used_bytes=fs.get('used') if fs else None,
                           free_bytes=fs.get('free') if fs else None)
        rows.append((key, now, read, write, used, latency))
    activity_monitor.collect(connect, hosts, latest, now, download_results)
    rows = [(key, now, d['read_bps'], d['write_bps'], d['used_pct'], d['latency_ms']) for key,d in latest.items()]
    with connect() as db:
        db.executemany('INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?)', rows)
        db.execute('DELETE FROM samples WHERE ts < ?', (now - 86400,))
        db.executemany('INSERT OR REPLACE INTO capacity_samples VALUES (?,?,?,?)',[(key,now,d['free_bytes'],d['size_bytes']) for key,d in latest.items()])
        db.execute('DELETE FROM capacity_samples WHERE ts < ?', (now - 86400,))
    with _lock:
        _latest.clear()
        _latest.update(latest)

def _round_rate(v):
    # 19 Nov 2026 (Spec 1, Part D): 10 s counter samples have no sub-byte precision, so history and
    # latest rates go out as integers (the #/network and storage payloads shrink without visible change).
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return int(round(v))


def _round2(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return round(v, 2)


def aggregate_history(rows, bucket, metrics=('read_bps', 'write_bps', 'used_pct', 'latency_ms')):
    """Average complete readings; explicit null points retain collection gaps."""
    groups, previous, gap_buckets, markers, first_stamps = {}, {}, set(), {}, {}
    for key, ts, *values in rows:
        first_stamps.setdefault(key, ts)
        group = (key, ts // bucket)
        groups.setdefault(group, []).append((ts, values))
        prior = previous.get(key)
        if prior is not None and ts - prior > 30:
            # Even an outage wholly inside a large bucket must remain visible.
            gap_buckets.add(group)
            points = markers.setdefault(key, [])
            for stamp in (prior + 1, ts - 1):
                points.append(dict(ts=stamp, **{metric: None for metric in metrics}))
        previous[key] = ts
    histories = {}
    for group, samples in groups.items():
        key, _ = group
        point = {'ts': samples[-1][0]}
        for index, metric in enumerate(metrics):
            values = [values[index] for _, values in samples]
            point[metric] = None if group in gap_buckets or any(value is None for value in values) else sum(values) / len(values)
        histories.setdefault(key, []).append(point)
    for key, points in histories.items():
        if points[0]['ts'] != first_stamps[key]:
            points.insert(0, dict(points[0], ts=first_stamps[key]))
    for key, points in markers.items():
        histories.setdefault(key, []).extend(points)
    for points in histories.values():
        points.sort(key=lambda point: point['ts'])
    return histories


def exhaustion_estimate(rows,now):
    """Five-minute net free-space change, independent of device write traffic."""
    out=dict(state='collecting',seconds=None,growth_bps=None,window_seconds=None)
    if not rows:return out
    last=rows[-1]
    if now-last[0]>45 or last[1] is None or not last[2]:return dict(out,state='unavailable')
    if last[1]<=16*1024**2:return dict(out,state='full',seconds=0)
    usable=[]
    for row in reversed(rows):
        if row[1] is None or row[2]!=last[2] or (usable and usable[-1][0]-row[0]>45):break
        usable.append(row)
    if len(usable)<2 or last[0]-usable[-1][0]<120:return out
    # A completed move can hide renewed filling in the long average. Use the
    # latest minute to detect direction; for growth choose the faster observed rate.
    recent=next((row for row in usable if last[0]-row[0]>=60),usable[-1])
    recent_dt=last[0]-recent[0];recent_delta=recent[1]-last[1]
    out.update(window_seconds=recent_dt,growth_bps=recent_delta/recent_dt)
    if abs(recent_delta)<64*1024**2:return dict(out,state='flat')
    if recent_delta<0:return dict(out,state='draining')
    first=usable[-1];dt=last[0]-first[0];delta=first[1]-last[1]
    if delta/dt>out['growth_bps']:out.update(window_seconds=dt,growth_bps=delta/dt)
    return dict(out,state='filling',seconds=round(last[1]/out['growth_bps']))



# ---------- unified temperature history (SPEC-c200-temps-20261203; kept 90 days since 20 Dec 2026, chart shows 24 h) ----------
# One normalized series per sensor, for every machine the homelab can read a temperature from: the Proxmox
# and Unraid CPUs and the Unraid drives, the Orange Pi, and the CTERA C200 (two drives, board, SoC). Each
# sample is taken from answers the dashboard already produces - Homepage /api/telemetry and the Proxmox
# fleet probe's cached /api/fleet - so this costs no extra SSH and never wakes a spun-down disk.
TEMP_TABLE = 'CREATE TABLE IF NOT EXISTS temp_samples (device TEXT NOT NULL, ts INTEGER NOT NULL, temp_c REAL NOT NULL, PRIMARY KEY (device, ts))'
TEMP_INDEX = 'CREATE INDEX IF NOT EXISTS temp_samples_ts ON temp_samples (ts)'   # pruning and window reads filter on ts
TEMP_KEEP_S = 90 * 86400   # 20 Dec 2026 (Ryan): keep 90 days, not 24 h, for before/after comparisons (~1.2M rows, ~50 MB); the chart still shows 24 h
TEMP_PRUNE_EVERY_S = 3600   # prune at most hourly: one indexed DELETE an hour instead of one a minute
TEMP_SAMPLE_SECONDS = 55     # about one new HTTP round per minute, not every 10 s tick
TEMP_FRESH_S = 300           # a source older than this contributes nothing
TEMP_LATEST_FRESH_S = 180    # three missed samples: the latest reading is shown as unknown
TEMP_FUTURE_S = 5            # stamps may sit a little in our future (float times truncated to int, another host's clock)
FLEET_URL = 'http://127.0.0.1/api/fleet'   # the fleet loop keeps this answer warm (preview.py points it at the live dashboard)
TEMP_HOSTS = ('proxmox_cpu', 'unraid_cpu', 'orangepi', 'c200_soc', 'c200_board')
TEMP_DRIVES = ('c200_sda', 'c200_sdb', 'unraid_sdb', 'unraid_sdc', 'unraid_sdd')
TEMP_DEVICES = TEMP_HOSTS + TEMP_DRIVES
_temps_at = 0
_temps_pruned_at = 0


def _fresh(stamp, now, fresh_s=TEMP_FRESH_S):
    """A stamp inside the freshness window. Forward jitter up to TEMP_FUTURE_S still counts: the dashboard
    writes float timestamps and the sample tick uses int(time.time()), so a reading written in this same
    second is otherwise 'from the future' and would drop the CPU series for most of the day."""
    return isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and -TEMP_FUTURE_S <= now - stamp <= fresh_s


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and -20 <= value <= 150


def temp_readings(telemetry, fleet, now, fresh_s=TEMP_FRESH_S):
    """{device: degC} from the two cached dashboard answers. Offline, stale and standby sensors give no key,
    so the history shows a gap instead of a false reading."""
    out, t, f = {}, telemetry or {}, fleet or {}
    if _fresh(t.get('updated_at'), now, fresh_s):
        for section, device in (('pve', 'proxmox_cpu'), ('unraid', 'unraid_cpu')):
            host = t.get(section) or {}
            if host.get('online') is True and not host.get('error') and _fresh(host.get('last_success_at'), now, fresh_s):
                out[device] = host.get('cpu_temp')
    stamp = f.get('observed_at') if _fresh(f.get('observed_at'), now, fresh_s) else f.get('checked_at')
    if _fresh(stamp, now, fresh_s):
        pi = f.get('pi') or {}
        if pi.get('online') is True:
            out['orangepi'] = pi.get('temp_c')
        c200 = f.get('c200') or {}
        if c200.get('online') is True:
            for field, device in (('sda_temp_c', 'c200_sda'), ('sdb_temp_c', 'c200_sdb'),
                                  ('soc_temp_c', 'c200_soc'), ('board_temp_c', 'c200_board')):
                out[device] = c200.get(field)
        smart = f.get('smart') or {}
        if _fresh(smart.get('observed_at'), now, fresh_s):
            for disk in smart.get('disks') or []:
                out['unraid_' + str(disk.get('device'))] = (disk.get('attrs') or {}).get('temp_c')
    return {device: round(float(value), 1) for device, value in out.items()
            if device in TEMP_DEVICES and _number(value)}


def get_json(url, timeout=4):
    """A local dashboard answer, or None: an unavailable source must never break the collector."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.load(response)
    except Exception:
        return None


def temps_due(now):
    return now - _temps_at >= TEMP_SAMPLE_SECONDS


def collect_temps(connect, now, telemetry, fleet):
    """Record one sample of every temperature series, about once a minute (TEMP_SAMPLE_SECONDS)."""
    global _temps_at
    if telemetry is None and fleet is None:
        return None   # neither source answered: try again on the next tick instead of waiting a minute
    _temps_at = now
    readings = temp_readings(telemetry, fleet, now)
    record_temps(connect, readings, now)
    return readings


def record_temps(connect, readings, now):
    """One row per sensor that answered; rows older than TEMP_KEEP_S are pruned at most once per TEMP_PRUNE_EVERY_S."""
    global _temps_pruned_at
    rows = [(device, now, readings[device]) for device in TEMP_DEVICES if device in readings]
    with connect() as db:
        db.executemany('INSERT OR REPLACE INTO temp_samples VALUES (?,?,?)', rows)
        if now - _temps_pruned_at >= TEMP_PRUNE_EVERY_S or now < _temps_pruned_at:
            db.execute('DELETE FROM temp_samples WHERE ts < ?', (now - TEMP_KEEP_S,))
            _temps_pruned_at = now
    return rows


def temp_history(rows, bucket, devices=TEMP_DEVICES):
    """Average each sensor per bucket and merge them into one point per bucket for the multi-series chart.

    Every point carries every device key, null where that sensor had no sample: the chart breaks a line at
    a null or a jump larger than its gapSeconds, so an outage and a spun-down disk stay visibly gaps."""
    groups = {}
    for device, ts, temp_c in rows:
        if device in devices:
            groups.setdefault((device, ts // bucket), []).append(temp_c)
    merged = {}
    for (device, index), values in groups.items():
        point = merged.setdefault(index, {'ts': index * bucket})
        good = [value for value in values if _number(value)]
        point[device] = round(sum(good) / len(good), 1) if good else None
    return [dict({device: None for device in devices}, **merged[index]) for index in sorted(merged)]


def temps_snapshot(connect, window, bucket, now=None):
    """Latest reading and bucketed 24 h history for every temperature series."""
    now = int(time.time()) if now is None else now
    with connect() as db:
        db.execute(TEMP_TABLE)
        db.execute(TEMP_INDEX)
        rows = db.execute('SELECT device, ts, temp_c FROM temp_samples WHERE ts >= ? ORDER BY ts', (now - window,)).fetchall()
        first = db.execute('SELECT MIN(ts) FROM temp_samples').fetchone()[0]
        newest = db.execute('SELECT s.device, s.ts, s.temp_c FROM temp_samples s JOIN '
                            '(SELECT device, MAX(ts) AS ts FROM temp_samples GROUP BY device) m '
                            'ON m.device = s.device AND m.ts = s.ts').fetchall()
    latest = {device: dict(temp_c=temp_c, sampled_at=stamp, fresh=now - stamp <= TEMP_LATEST_FRESH_S)
              for device, stamp, temp_c in newest if device in TEMP_DEVICES}
    return dict(latest=latest, history=temp_history(rows, bucket), history_since=first,
                bucket_seconds=bucket, sample_seconds=TEMP_SAMPLE_SECONDS)


META_KEYS = ('collected_at', 'history_since', 'window', 'sample_seconds', 'bucket_seconds', 'retention_hours', 'source')
DIRECT_SECTIONS = ('disks', 'network', 'activity', 'ai', 'gpu', 'pc_gpu', 'energy', 'ai_history', 'ai_telemetry', 'temps')
VALID_SECTIONS = frozenset(DIRECT_SECTIONS + ('summary', 'recovery', 'nightly'))


def parse_sections(raw):
    """Parse a comma-separated ?sections= query parameter. Empty/None means full snapshot; unknown names raise ValueError."""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple, set, frozenset)):
        items = [str(x).strip().lower() for x in raw if str(x).strip()]
    else:
        text = str(raw).strip()
        if not text:
            return None
        items = [part.strip().lower() for part in text.split(',') if part.strip()]
    if not items:
        return None
    bad = [s for s in items if s not in VALID_SECTIONS]
    if bad:
        raise ValueError(f'Unknown storage section: {bad[0]}')
    return tuple(sorted(set(items)))


def _slim_nightly(n):
    if not isinstance(n, dict):
        return n
    ev = n.get('evidence') if isinstance(n.get('evidence'), dict) else None
    slim_ev = None if ev is None else {k: ev[k] for k in ('distinct_groups', 'coverage_limited') if k in ev}
    findings = n.get('findings')
    out = {k: n[k] for k in ('status', 'completed_at', 'updated_at', 'model_label') if k in n}
    if slim_ev is not None:
        out['evidence'] = slim_ev
    if isinstance(findings, list):
        out['findings_count'] = len(findings)
    return out


def project_snapshot(data, sections):
    """Return a subset of a full storage snapshot containing only the requested sections (plus shared metadata)."""
    if not sections:
        return data
    wanted = set(parse_sections(sections))
    out = {k: data[k] for k in META_KEYS if k in data}
    if 'summary' in wanted:
        if 'ai' in data:
            out['ai'] = data['ai']
        if isinstance(data.get('disks'), list):
            out['disks'] = [{k: v for k, v in d.items() if k != 'history'} for d in data['disks']]
        if isinstance(data.get('network'), dict):
            net = data['network']
            out['network'] = {**net, 'hosts': [{k: v for k, v in h.items() if k != 'history'} for h in (net.get('hosts') or [])]}
        if isinstance(data.get('activity'), dict):
            act = data['activity']
            out['activity'] = {
                'latest': act.get('latest'),
                'recovery': act.get('recovery'),
                'nightly_source_available': act.get('nightly_source_available'),
                'nightly': _slim_nightly(act.get('nightly')),
            }
    if 'recovery' in wanted and 'activity' not in wanted and isinstance(data.get('activity'), dict):
        act = data['activity']
        dst = out.setdefault('activity', {})
        dst['latest'] = act.get('latest')
        dst['recovery'] = act.get('recovery')
        dst['nightly_source_available'] = act.get('nightly_source_available')
        if 'nightly' not in wanted:
            dst['nightly'] = _slim_nightly(act.get('nightly'))
    if 'nightly' in wanted and 'activity' not in wanted and isinstance(data.get('activity'), dict):
        act = data['activity']
        dst = out.setdefault('activity', {})
        dst['latest'] = act.get('latest')
        dst['nightly'] = act.get('nightly')
        dst['nightly_source_available'] = act.get('nightly_source_available')
    for key in DIRECT_SECTIONS:
        if key in wanted and key in data:
            out[key] = data[key]
    return out


def snapshot(window=3600, sections=None):
    window = min(86400, max(900, int(window)))
    now = int(time.time())
    with _lock:
        latest = {key: dict(value) for key, value in _latest.items()}
    with connect() as db:
        first = db.execute('SELECT MIN(ts) FROM samples').fetchone()[0]
        bucket = max(10, min(window, now-first if first else window) // 240)
        rows = db.execute('SELECT id, ts, read_bps, write_bps, used_pct, latency_ms FROM samples WHERE ts >= ? ORDER BY id, ts', (now-window,)).fetchall()
        capacity=db.execute('SELECT id,ts,free_bytes,size_bytes FROM capacity_samples WHERE ts>=? ORDER BY id,ts',(now-300,)).fetchall()
    estimates={key:exhaustion_estimate([row[1:] for row in capacity if row[0]==key],now) for key, *_ in DISKS}
    histories = aggregate_history(rows, bucket)
    for points in histories.values():
        for point in points:
            point['read_bps'] = _round_rate(point.get('read_bps'))
            point['write_bps'] = _round_rate(point.get('write_bps'))
            point['used_pct'] = _round2(point.get('used_pct'))
            point['latency_ms'] = _round2(point.get('latency_ms'))
    for key, name, host, device, mount, desc in DISKS:
        latest.setdefault(key, dict(id=key, name=name, host=host, device=device, mount=mount, description=desc, online=False, sampled_at=None))
        latest[key]['exhaustion'] = estimates[key]
        latest[key]['bucket_seconds'] = bucket
        latest[key]['history'] = histories.get(key, [])
    full = dict(ai=ai_monitor.snapshot(),network=net_monitor.snapshot(connect,window,bucket,aggregate_history),gpu=gpu_monitor.snapshot(connect,window,bucket,aggregate_history),pc_gpu=pc_gpu_snapshot(connect,window,bucket,aggregate_history),activity=activity_monitor.snapshot(connect, window, bucket, aggregate_history), energy=energy_snapshot(), ai_history=history_snapshot(), ai_telemetry=telemetry_snapshot(), temps=temps_snapshot(connect, window, bucket), disks=list(latest.values()), collected_at=now, history_since=first, window=window,
                sample_seconds=10, bucket_seconds=bucket, retention_hours=24, source='Glances cumulative disk counters')
    return project_snapshot(full, sections) if sections else full

def history_snapshot():
    try: return ai_history.snapshot(connect)
    except Exception as exc:
        print('AI history snapshot:', type(exc).__name__, flush=True); return None

def telemetry_snapshot():
    try: return ai_telemetry.snapshot(connect)
    except Exception as exc:
        print('AI telemetry snapshot:', type(exc).__name__, flush=True); return None

def energy_snapshot():
    try: return energy_monitor.snapshot(connect)
    except Exception as exc:
        print('Energy snapshot:', type(exc).__name__, flush=True); return None

def pc_gpu_snapshot(connect, window, bucket, aggregate):
    try: return gpu_monitor.pc_snapshot(connect, window, bucket, aggregate)
    except Exception as exc:
        print('PC GPU snapshot:', type(exc).__name__, flush=True); return None

_snap = {}
_snap_data = {}
_snap_lock = threading.Lock()
_wanted = {3600: 0.0}


WINDOWS = (900, 3600, 21600, 86400)  # the history ranges the app offers (it uses 1 h and 24 h)
_PARTS_CAP = 32


def cached_snapshot(window=3600, max_age=12, sections=None):
    """The /api/storage answer from memory. The collector loop rebuilds the default 1-hour view (and any window asked for
    in the last 10 minutes) right after each 10 s sample, so opening the app or site never waits on the database."""
    window = next((w for w in WINDOWS if w >= int(window)), WINDOWS[-1])  # a fixed set, so requests can't fan out
    sec_key = parse_sections(sections)
    now = time.time()
    snap_to_project = None
    with _snap_lock:
        _wanted[window] = now
        hit = _snap.get(window)
        entry = _snap_data.get(window)
        if hit and now - hit[0] < max_age:
            if not sec_key:
                return hit[1]
            if entry and entry[0] == hit[0]:
                cached_part = entry[2].get(sec_key)
                if cached_part is not None:
                    return cached_part
                snap_to_project = (entry[0], entry[1])
    if snap_to_project is not None:
        stamp, snap_obj = snap_to_project
        part = json.dumps(project_snapshot(snap_obj, sec_key)).encode('utf-8')
        with _snap_lock:
            entry = _snap_data.get(window)
            if entry and entry[0] == stamp:
                if len(entry[2]) >= _PARTS_CAP:
                    entry[2].clear()
                entry[2][sec_key] = part
        return part
    data = snapshot(window)
    body = json.dumps(data).encode('utf-8')
    stamp = time.time()
    parts = {}
    if sec_key:
        part = json.dumps(project_snapshot(data, sec_key)).encode('utf-8')
        parts[sec_key] = part
    with _snap_lock:
        _snap[window] = (stamp, body)
        _snap_data[window] = (stamp, data, parts)
    return parts[sec_key] if sec_key else body


def _warm():
    now = time.time()
    with _snap_lock:
        windows = [w for w, t in _wanted.items() if w == 3600 or now - t < 600]
        for w in [w for w in _wanted if w not in windows]:
            del _wanted[w]
        for w in [w for w in _snap if w not in windows]:
            del _snap[w]
        for w in [w for w in _snap_data if w not in windows]:
            del _snap_data[w]
    for w in windows:
        data = snapshot(w)
        body = json.dumps(data).encode('utf-8')
        stamp = time.time()
        with _snap_lock:
            _snap[w] = (stamp, body)
            _snap_data[w] = (stamp, data, {})


def start():
    global _started
    if _started:
        return
    initialize()
    ai_telemetry.initialize()
    _started = True
    def loop():
        while True:
            try:
                collect()
            except Exception as exc:
                print('Storage collector:', type(exc).__name__, flush=True)
            try:
                # Gentle Basalt totals poll (SPEC 2026-12-10): ai_telemetry gates itself per engine on its own
                # interval, and skips every read while ai_monitor says the gaming PC is asleep.
                ai_telemetry.collect(awake=ai_monitor.pc_awake())
            except Exception as exc:
                print('AI telemetry collector:', type(exc).__name__, flush=True)
            try:
                _warm()
            except Exception as exc:
                print('Storage snapshot cache:', type(exc).__name__, flush=True)
            time.sleep(10)
    threading.Thread(target=loop, name='storage-history', daemon=True).start()
    net_monitor.start(connect)
    ai_monitor.start()
