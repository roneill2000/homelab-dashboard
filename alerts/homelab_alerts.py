#!/usr/bin/env python3
"""Push ntfy alerts for things the existing watchdog, Uptime Kuma and NetAlertX don't cover.

Runs on Proxmox every 5 minutes (homelab-alerts.timer). Reads Homepage's APIs, compares with the
previous run, and sends one alert when a check goes bad and one when it recovers. A check must be
bad on two consecutive runs before alerting, except failed update runs, which alert immediately.
The ntfy topic is read from the existing watchdog so it lives in one place.

Also: `--digest` (homelab-digest.timer, 07:00) sends one morning summary with a short Ask Qwen note, and
`--serve-why` (homelab-why.service, :8997) answers the "Ask AI" button on alerts by asking Ask Qwen about
that alert and pushing the answer back to ntfy.
"""
import datetime
import json
import os
import statistics
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = 'http://192.168.0.2'
WATCHDOG = Path('/usr/local/bin/homelab-health-watchdog.sh')
STATE = Path('/var/lib/homelab-alerts/state.json')
INTENTIONALLY_STOPPED = {'Transcoding-GPU-Benchmark', 'itzg-minecraft-server'}  # Minecraft: Ryan keeps it stopped between sessions (30 Nov 2026)
CONSECUTIVE = 2
SNAPSHOTS = Path('/var/lib/homelab-cloud-backup/snapshots.json')
SOURCES = {'photos': ('Photos', 36), 'proxmox': ('Proxmox', 36), 'unraid': ('Unraid', 30), 'configs': ('Configs', 36)}  # tag: (label, stale after h)
DETAILS = Path('/var/lib/homelab-alerts/details.json')  # last title/detail per alert key, for the why button and digest
CONFIG_BACKUP = Path('/var/backups/homelab-configs/last_success')
EVENTS = Path('/var/lib/homelab-alerts/events.jsonl')  # sent alerts, read by the runner's "what changed" timeline
RESTORE_TEST = Path('/var/lib/homelab-cloud-backup/restore-test.json')
RESTORE_DRILL = Path('/var/lib/homelab-restore-verify/last.json')  # local monthly restore drill report
DRILL_STALE_D = 35   # the drill runs on the 1st: a month plus a grace period
# Keep in sync with build_targets() in backup/homelab-restore-verify.py; the sync test enforces this.
DRILL_REQUIRED_TARGETS = {
    'router-config', 'c200-config', 'proxmox-host-config', 'orangepi-config', 'pihole-config',
    'caddy-config', 'dashboard-metrics', 'vzdump-archives', 'vzdump-stream', 'vzdump-boot-proof',
}
NIGHTLY_HISTORY = Path('/var/lib/homelab-alerts/nightly-history.json')
SYSLOG_URL = 'http://192.168.0.3:8999'  # syslog monitor: the live re-check behind an act push (item 4)
NIGHTLY_ACT_SENT = Path('/var/lib/homelab-alerts/nightly-act-sent.json')  # local_dates whose 'act' findings were pushed  # local_date -> final status of the 03:00 review
WHY_URL = 'http://192.168.0.3:8997/why'
QWEN_URL = HOME + '/api/qwen'
PC = '192.168.0.12'
GAME_FLAG = r'C:\llm\service\paused-for-game.txt'  # written by game-watch.ps1 while it stops llama-server for a game


def fetch(path, timeout=60):
    with urllib.request.urlopen(HOME + path, timeout=timeout) as r:
        return json.load(r)


APP_PORTS = (('audiobooks', 'Audiobookshelf'), ('rdt', 'RdtClient'))  # dashboard services keys


def checks(t, s, f, now):
    """Return {key: (bad, title, detail, priority)} for every check that has data. Missing data is not a bad signal."""
    out = {}
    if t is not None:
        age = now - (t.get('updated_at') or 0)
        out['homepage-stale'] = (age > 300, 'Homepage data is stale', f'Telemetry last updated {int(age // 60)} min ago.', 4)
        # Not checked here, because another sender already alerts on them (see alerts/SENDERS.md):
        # Unraid disk usage 70/90% and temperatures (Unraid ntfy agent), drive failures (Scrutiny),
        # Proxmox backup results (Proxmox notification webhook).
        st = t.get('speedtest') or {}
        tested = st.get('tested_at')
        if tested:
            try:
                ts = time.mktime(time.strptime(tested, '%Y-%m-%d %H:%M:%S'))  # Speedtest Tracker local time
                hours = (now - ts) / 3600
                out['speedtest-stale'] = (hours > 12, 'Speed tests failing', f'Last completed test was {int(hours)} h ago.', 3)
            except ValueError:
                pass
        # Apps whose container can crash-loop while Docker still calls it running (Audiobookshelf, 11 Nov 2026);
        # a stopped container is docker:<name> below. Only on fresh telemetry: homepage-stale covers the rest.
        svc = t.get('services') or {}
        if age <= 300:
            for key, name in APP_PORTS:
                if svc.get(key) is not None:
                    out[f'app:{key}'] = (svc[key] is False, f'{name} is not answering',
                                         f"The dashboard's port check of {name} failed.", 3)
    if f is not None:
        guests = f.get('guests') or []
        for g in guests:
            for m in g.get('mounts') or []:
                out[f"mount:{g['name']}:{m['path']}"] = (m['state'] != 'ok', f"Share {m['state']} in {g['name']}", f"{m['path']} in LXC {g['vmid']} is {m['state']}.", 4)
            units = g.get('failed_units')
            if units is not None:
                out[f"units:{g['name']}"] = (bool(units), f"Failed services in {g['name']}", f"LXC {g['vmid']}: " + (', '.join(units) if units else 'none'), 3)
        for c in f.get('containers') or []:
            if c['name'] in INTENTIONALLY_STOPPED:
                continue
            out[f"docker:{c['name']}"] = (c['state'] != 'running', f"Docker app {c['name']} stopped", f"{c['name']}: {c.get('status') or c['state']}", 4)
        pi = f.get('pi')
        if pi is not None:
            # Pi unreachable / Pi-hole replica down: already alerted by homelab-health-watchdog ('Secondary Pi-hole (Orange Pi)').
            if pi.get('online'):
                if pi.get('failed_units') is not None:
                    out['pi-units'] = (bool(pi['failed_units']), 'Failed services on the Orange Pi', ', '.join(pi['failed_units']) or 'none', 3)
                for c in pi.get('containers') or []:
                    out[f"pi-docker:{c['name']}"] = (c['state'] != 'running', f"{c['name']} stopped on the Orange Pi", c.get('status') or c['state'], 4)
                if isinstance(pi.get('disk_pct'), (int, float)):
                    out['pi-disk'] = (pi['disk_pct'] >= 85, 'Orange Pi SD card filling', f"{pi['disk_pct']}% used.", 3)
                if isinstance(pi.get('temp_c'), (int, float)):
                    out['pi-temp'] = (pi['temp_c'] >= 75, 'Orange Pi running hot', f"{pi['temp_c']} °C.", 3)
        out.update(c200_checks(f.get('c200')))
        upd = f.get('updates') or {}
        failed = upd.get('failed') or []
        out['updates-failed'] = (bool(failed), 'Update run failed',
                                 '; '.join(f"{x['name']}: {x.get('detail')}" + (f" ({x['rollback']})" if x.get('rollback') else '') for x in failed) or 'No failed updates.', 5)
        out.update(smart_checks(f.get('smart'), now))
    return out


# The C200 has no other ntfy sender (see alerts/SENDERS.md), so these three checks are its only voice.
# The readings are the box's own hwmon sensors, read by the fleet probe over SSH without spinning the disks
# up. Warn threshold lowered 58 -> 52 °C live on 4 Dec 2026 (hermes-changes, homelab-alerts.bak-20261204-c200-temp52);
# committed to the repo 9 Dec 2026. A drive at 52/60 °C or an SoC at
# 85 °C is not a busy moment on a two-bay box in an air-conditioned rack, it means airflow or a disk is wrong.
def c200_checks(c200):
    """Drive temperature, SoC temperature and /mnt/data fullness for the CTERA C200 (SPEC-c200-temps-20261203).

    A failed probe (no c200 key, or online False) returns nothing: that is the fleet-staleness check's job."""
    out = {}
    if not isinstance(c200, dict) or c200.get('online') is not True:
        return out

    def number(key):
        value = c200.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    drives = ', '.join(f'{label} {value:.0f} °C' for label, value in (('sda', number('sda_temp_c')), ('sdb', number('sdb_temp_c')))
                       if value is not None)
    hottest = number('max_hdd_temp_c')
    if hottest is not None:
        high, warm = hottest >= 60, hottest >= 52
        out['c200-hdd-temp'] = (warm, 'C200 drive at max temp' if high else 'C200 drive running warm',
                                (drives or f'Hottest drive {hottest:.0f} °C') + '; warns from 52 °C, max temp from 60 °C.',
                                5 if high else 3)
    soc, board = number('soc_temp_c'), number('board_temp_c')
    if soc is not None:
        out['c200-soc-temp'] = (soc >= 85, 'C200 SoC running hot',
                                f'SoC {soc:.0f} °C, alerts from 85 °C' + (f'; board {board:.0f} °C.' if board is not None else '.'), 3)
    full = number('disk_pct')
    if full is not None:
        out['c200-disk'] = (full >= 85, 'C200 storage filling', f'/mnt/data (Btrfs RAID1) is {full}% full.', 3)
    out.update(c200_health_checks(c200))
    return out


# Drive health on the C200 (SPEC-c200-health-20261204). A dead mirror half or a quietly failing disk used to be
# invisible: the box only spoke about temperatures, the SoC and fullness. The baseline below is what the probe
# measured live on 4 Dec 2026 (sda 0, sdb 0 reallocated), so today "above the baseline" means "any".
C200_REALLOC_BASELINE = 0
C200_SCRUB_MAX_DAYS = 40   # the monthly scrub runs on the 1st; 40 days allows one missed month


def c200_health_checks(c200):
    """Mirror state, SMART counters, Btrfs error counters and the monthly scrub for the CTERA C200.

    Every value comes from the fleet probe (updates/homelab_update.py parse_c200). What the probe could not read is
    None and is never alerted on, so a probe gap cannot invent a drive failure. The SMART rule is the probe's own
    c200_verdict: SMART FAILED, a pending or uncorrectable sector, or reallocated above the baseline."""
    out = {}
    drives = c200.get('drives') or {}
    mirror = c200.get('mirror') or {}
    devices, missing, degraded = mirror.get('devices'), mirror.get('missing'), mirror.get('degraded')
    if devices is not None or missing is not None or degraded is not None:
        why = [f'only {devices} device(s) in the filesystem'] if devices is not None and devices < 2 else []
        if missing:
            why.append('a device is missing')
        if degraded:
            why.append('mounted degraded')
        out['c200-mirror'] = (bool(why), 'C200 mirror is degraded',
                              ('Btrfs RAID1 on /mnt/data: ' + '; '.join(why) + '.') if why
                              else f'Btrfs RAID1 on /mnt/data: {devices} devices, none missing, not degraded.', 5)
    problems, summary = [], []
    for name, drive in sorted(drives.items()):
        counts = {label: drive.get(key) for key, label in (('reallocated', 'reallocated'), ('pending', 'pending'),
                                                           ('uncorrectable', 'uncorrectable'),
                                                           ('hours', 'power-on hours'))}
        if drive.get('smart_ok') is None and all(value is None for value in counts.values()):
            continue   # no SMART reading for this drive at all: nothing to judge, and no recovery to send
        if drive.get('smart_ok') is False:
            problems.append(f'{name} SMART FAILED')
        for label in ('pending', 'uncorrectable'):
            if (counts[label] or 0) > 0:
                problems.append(f'{name} {counts[label]} {label} sector(s)')
        if counts['reallocated'] is not None and counts['reallocated'] > C200_REALLOC_BASELINE:
            problems.append(f'{name} {counts["reallocated"]} reallocated (baseline {C200_REALLOC_BASELINE})')
        text = ['SMART ' + ('FAILED' if drive.get('smart_ok') is False else 'passed')] if drive.get('smart_ok') is not None else []
        text += [f'{counts[label]} {label}' for label in ('reallocated', 'pending', 'uncorrectable', 'power-on hours')
                 if counts[label] is not None]
        if text:
            summary.append(f'{name}: ' + ', '.join(text))
    if problems or summary:
        out['c200-smart'] = (bool(problems), 'C200 drive health',
                             ('; '.join(problems) + '. ' if problems else '')
                             + ('; '.join(summary) + '.' if summary else 'No SMART reading for either drive.'), 4)
    counters = {name: drive.get('btrfs_errors') for name, drive in drives.items()
                if isinstance(drive.get('btrfs_errors'), int)}
    if counters:
        bad = {name: value for name, value in counters.items() if value > 0}
        out['c200-btrfs-errors'] = (bool(bad), 'C200 Btrfs errors',
                                    ('; '.join(f'{name}: {value} error counter(s)' for name, value in sorted(bad.items())) + '.')
                                    if bad else 'No Btrfs device error counters set on ' + ', '.join(sorted(counters)) + '.', 4)
    scrub = c200.get('scrub') or {}
    status, errors, last = scrub.get('status'), scrub.get('errors'), scrub.get('last_at')
    if status is not None or errors is not None or last is not None:
        why, age = [], None
        if errors:
            why.append(f'the last scrub reported {errors} error(s)')
        if status == 'finished' and last:
            age = (time.time() - last) / 86400
            if age > C200_SCRUB_MAX_DAYS:
                why.append(f'the last finished scrub was {int(age)} days ago')
        if why:
            detail = 'Btrfs scrub on /mnt/data: ' + ' and '.join(why) + '.'
        elif age is not None:
            detail = f'Btrfs scrub on /mnt/data: last one finished {int(age)} days ago, {errors or 0} errors.'
        elif status:
            detail = f'Btrfs scrub on /mnt/data: {status}, {errors or 0} errors.'
        else:
            detail = 'Btrfs scrub on /mnt/data: no scrub has run yet.'
        out['c200-scrub'] = (bool(why), 'C200 monthly scrub', detail, 3)
    return out


def smart_checks(smart, now):
    """Unraid self-test results and schedule (smart/homelab_smart.py). Attribute health is Scrutiny's job."""
    out = {}
    if not smart:
        return out
    settled = now - (smart.get('scheduler_installed_at') or now) > 3 * 86400  # give the scheduler time to catch up
    for d in smart.get('disks') or []:
        name = f"{d.get('role')} ({d.get('device')})"
        kind, every = ('extended', smart.get('extended_every_days', 90)) if d.get('rotational') else ('short', smart.get('short_every_days', 30))
        launch = (smart.get('launches') or {}).get(d.get('device'))
        if launch:  # an explicit failed launch is actionable; a missing reading stays unknown
            out[f"smart-launch:{d.get('device')}"] = (not launch.get('ok'), f'Drive self-test did not start on {name}',
                                                     f"{kind} test launch at {time.strftime('%d %b %H:%M', time.localtime(launch.get('at') or 0))}: {launch.get('message') or 'smartctl did not confirm the start'}", 3)
        t = d.get(f'last_{kind}')
        if not t:
            if settled and d.get('running_remaining_pct') is None:
                out[f"smart-overdue:{d.get('device')}"] = (True, f'Drive self-tests not running on {name}', f'No {kind} test is recorded for this disk.', 3)
            continue
        result = t.get('result') or ''
        ok = result.startswith('Completed without error') or 'progress' in result.lower() or 'aborted by host' in result.lower()
        out[f"smart-test:{d.get('device')}"] = (not ok, f'Drive self-test failed on {name}', f"{d.get('model')}: {kind} test {result} at {t.get('at_hours')} h.", 4)
        if settled and t.get('hours_ago') is not None and d.get('running_remaining_pct') is None:
            out[f"smart-overdue:{d.get('device')}"] = (t['hours_ago'] > (every + 30) * 24, f'Drive self-tests not running on {name}',
                                                      f"Last {kind} test was {t['hours_ago'] // 24} days ago; the scheduler should run one every {every} days.", 3)
    return out


def config_backup_check(now, path=CONFIG_BACKUP):
    """Nightly router / Proxmox / Orange Pi config backup (homelab-config-backup, 00:45)."""
    try:
        last = int(path.read_text().strip())
    except (OSError, ValueError):
        return {}
    hours = (now - last) / 3600
    return {'config-backup': (hours > 36, 'Config backup failing', f'Router / Proxmox / Orange Pi config backup last succeeded {int(hours)} h ago.', 3)}


def cloud_backup_check(now, path=Path('/var/lib/homelab-cloud-backup/last_success')):
    """Off-site backup freshness. Silent until the first successful run exists."""
    try:
        last = int(path.read_text().strip())
    except (OSError, ValueError):
        return {}
    hours = (now - last) / 3600
    return {'cloud-backup': (hours > 36, 'Cloud backup is stale', f'Last successful Google Drive backup was {int(hours)} h ago.', 4)}


STALE_H = {'photos': 36, 'proxmox': 36, 'unraid': 30, 'configs': 36}


def snapshots_due(cache, now, every=1800, last_success=None):
    """Re-read the repository every 30 min, right after the Proxmox job succeeds, and every run (5 min) while a
    source looks stale, so a fresh upload shows within minutes instead of up to half an hour."""
    if not cache or now - cache.get('checked_at', 0) >= every:
        return True
    if last_success and last_success > cache['checked_at']:
        return True
    latest = cache.get('latest') or {}
    return any(now - latest.get(tag, 0) > h * 3600 for tag, h in STALE_H.items())


def refresh_snapshots(now, path=SNAPSHOTS, every=1800):
    """Cache the newest Google Drive snapshot per tag. Proxmox and Unraid each run their own job into the
    same repository, so the repository is the one place that sees both."""
    try:
        cache = json.loads(path.read_text())
    except (OSError, ValueError):
        cache = None
    try:
        last = int((path.parent / 'last_success').read_text().strip())
    except (OSError, ValueError):
        last = None
    if not snapshots_due(cache, now, every, last):
        return
    env = dict(os.environ, RESTIC_REPOSITORY='rclone:gdrive:homelab-restic',
               RESTIC_PASSWORD_FILE='/root/.config/restic/gdrive.pass')
    try:
        r = subprocess.run(['restic', 'snapshots', '--no-lock', '--json'], env=env, capture_output=True, text=True, timeout=180)
        snaps = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        snaps = None
    if snaps is None:  # unreachable is not stale; keep the old cache
        return
    tmp = path.with_suffix('.new')
    tmp.write_text(json.dumps({'checked_at': now, 'latest': latest_by_tag(snaps), 'recent': recent_by_tag(snaps)}))
    tmp.replace(path)


def latest_by_tag(snaps):
    from datetime import datetime
    latest = {}
    for snap in snaps:
        ts = datetime.fromisoformat(re.sub(r'\.(\d+)', lambda m: '.' + (m.group(1) + '000000')[:6], snap['time']).replace('Z', '+00:00')).timestamp()
        for tag in snap.get('tags') or []:
            latest[tag] = max(latest.get(tag, 0), int(ts))
    return latest


def recent_by_tag(snaps, keep=20):
    times = {}
    for tag, ts in ((t, v) for s in snaps for t, v in [(t, latest_by_tag([s])[t]) for t in (s.get('tags') or [])]):
        times.setdefault(tag, []).append(ts)
    return {t: sorted(v, reverse=True)[:keep] for t, v in times.items()}


def log_event(title, detail, ok, now, path=EVENTS):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as f:
        f.write(json.dumps({'ts': int(now), 'title': title, 'detail': detail[:300], 'ok': ok}) + '\n')
    lines = path.read_text().splitlines()
    if len(lines) > 1000:
        path.write_text('\n'.join(lines[-500:]) + '\n')


def nightly_check(nightly, path=NIGHTLY_HISTORY):
    """Alert when the 03:00 log review fails two nights in a row. One failed night is reported in the digest only."""
    if not isinstance(nightly, dict) or nightly.get('status') not in ('complete', 'failed') or not nightly.get('local_date'):
        return {}
    try:
        hist = json.loads(path.read_text())
    except (OSError, ValueError):
        hist = {}
    hist[nightly['local_date']] = nightly['status']
    hist = dict(sorted(hist.items())[-14:])
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(hist))
    last = list(hist.items())[-2:]
    import datetime
    consecutive = len(last) == 2 and (datetime.date.fromisoformat(last[1][0]) - datetime.date.fromisoformat(last[0][0])).days == 1
    bad = consecutive and all(v == 'failed' for _, v in last)
    return {'nightly-failing': (bad, 'Nightly log review failed two nights running',
                                f"Last error: {nightly.get('error') or 'unknown'}. See Infrastructure > Nightly log review.", 3)}


def group_recent(group_id, since, base=SYSLOG_URL, timeout=6):
    """Live re-check of one act finding (SPEC item 4): how many lines the syslog monitor logged in
    this group at or after `since` (the review's snapshot time). Returns the /api/group-recent payload,
    or None when the monitor did not answer - a failed re-check must never read as "it stopped"."""
    if not group_id:
        return None
    url = f'{base}/api/group-recent?id={urllib.parse.quote(str(group_id))}&since={int(since)}'
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return None  # fail open: push as now
    if not isinstance(data, dict) or not isinstance(data.get('count'), int):
        return None
    return data


def act_group_status(nightly, recent_fn=None):
    """{group_id: {live, count, last_seen}} for this review's new act findings, plus '_since'.

    live is True while the group is still being logged, or when the re-check could not be made
    (fail open); False only when the monitor answered cleanly and the group has been quiet.
    """
    fn = recent_fn or group_recent
    evidence = (nightly.get('evidence') or {}) if isinstance(nightly, dict) else {}
    since = max([(evidence.get(k) or 0) for k in ('generated_at', 'window_end')])
    out = {'_since': since}
    for f in (nightly.get('findings') or []):
        if not isinstance(f, dict) or f.get('verdict') != 'act' or f.get('repeated'):
            continue
        gid = f.get('group_id')
        if not gid or gid in out:
            continue
        try:
            data = fn(gid, since)
        except Exception:
            data = None  # a re-check that raises is a failed re-check, not a cleared finding
        if not isinstance(data, dict):
            out[gid] = dict(live=True, count=None, last_seen=None)
            continue
        # incomplete=True: the tail began after `since`, so lines between since and the tail
        # were never read. Like a failed re-check: it proves nothing, so fail open and never say
        # "not seen since". quiet only counts on a clean, complete, zero read.
        if data.get('incomplete') is True:
            out[gid] = dict(live=True, count=None, last_seen=None)
            continue
        quiet = data.get('error') is False and data.get('count') == 0
        last = (data.get('last_line') or {}).get('ts') if isinstance(data.get('last_line'), dict) else None
        out[gid] = dict(live=not quiet,
                        count=(0 if quiet else data.get('count')),
                        last_seen=(evidence.get('generated_at') if quiet else last))
    return out


def _hm(ts):
    """HH:MM in the host's local time, for the re-check sentence."""
    return time.strftime('%H:%M', time.localtime(ts)) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else ''


def nightly_act_message(nightly, status=None):
    """Title and body for the 03:00 review's 'act' findings (Ryan, 13 Nov 2026: send them to me so I can spawn a fix),
    or None when there is nothing new to act on. Repeated findings (seen on earlier nights) are left out."""
    if not isinstance(nightly, dict) or nightly.get('status') != 'complete':
        return None
    hosts = {g.get('id'): g.get('host') for g in ((nightly.get('evidence') or {}).get('groups') or []) if isinstance(g, dict)}
    acts = [f for f in (nightly.get('findings') or []) if isinstance(f, dict) and f.get('verdict') == 'act'
            and not f.get('repeated')]
    if not acts:
        return None
    lines, prompt = [], []
    status = status or {}
    for n, f in enumerate(acts, 1):
        host = hosts.get(f.get('group_id')) or 'unknown host'
        what = ' '.join(str(f.get('interpretation') or '').split())[:400]
        nxt = ' '.join(str(f.get('next') or '').split())[:240]
        st = status.get(f.get('group_id')) or {}
        # Item 4: say what the live re-check saw. A cleared finding is still pushed, only quieter.
        if st.get('live') and st.get('count') is not None:
            check = f" (still happening: {st['count']} since {_hm(status.get('_since'))})"
        elif st.get('live') is False:
            check = f" (not seen since {_hm(st.get('last_seen'))})"
        else:
            check = ''
        lines.append(f"{n}. {host}: {what}{check}" + (f"\n   Next: {nxt}" if nxt else ''))
        prompt.append(f"{n}) {host}: {what}" + (f" Suggested next step: {nxt}" if nxt else ''))
    title = f"Nightly review: {len(acts)} to act on" if len(acts) > 1 else 'Nightly review: 1 to act on'
    body = ('\n'.join(lines) + '\n\nFix prompt (paste into pi):\n'
            f"The 03:00 log review of {nightly.get('local_date')} flagged these for action. For each one: confirm it "
            "from the live logs first, then fix it if the cause is clear and safe, otherwise report what you found. "
            + ' '.join(prompt))
    return title, body[:3900]


def nightly_act_notify(nightly, path=NIGHTLY_ACT_SENT, sender=None, recent_fn=None):
    """Push the review's new 'act' findings once per review date.

    Item 4: every act finding is re-checked live first. One the monitor still sees is pushed at
    priority 4 with the live count; one it has stopped seeing goes to priority 3 with
    "not seen since HH:MM" - never dropped, because a quiet act (pending disk sectors) still
    matters. A re-check that failed pushes as before (fail open).
    """
    status = act_group_status(nightly, recent_fn)
    msg = nightly_act_message(nightly, status)
    if not msg:
        return False
    try:
        sent = json.loads(path.read_text())
    except (OSError, ValueError):
        sent = []
    date = nightly.get('local_date')
    if date in sent:
        return False
    live = {k: v for k, v in status.items() if k != '_since'}
    prio = 3 if live and all(not s['live'] for s in live.values()) else 4
    (sender or send)('info', msg[0], msg[1], prio, key='nightly-act', tags='mag')
    sent = (sent + [date])[-30:]
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(sent))
    return True


def restore_test_check(now, path=RESTORE_TEST):
    """Monthly off-site restore check (homelab-restore-test, 15th).

    A check that could not run is incomplete, not a pass.  Let transitions() apply the usual
    two-run delay so a transient restic error does not page immediately.
    """
    try:
        r = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(r, dict):
        return {}
    checks = r.get('checks')
    if not isinstance(checks, list) or not checks:
        checks = [{'label': 'Report', 'ok': None, 'detail': 'No checks recorded'}]
    checks = [c if isinstance(c, dict) else {'label': 'Report', 'ok': None, 'detail': 'Invalid check entry'}
              for c in checks]
    failed = [c for c in checks if c.get('ok') is False]
    unknown = [c for c in checks if c.get('ok') is not True and c.get('ok') is not False]
    problems = failed + unknown
    title = 'Off-site restore test failed' if failed else 'Off-site restore test incomplete' if unknown else 'Off-site restore test passed'
    detail = '; '.join(f"{c.get('label')}: {c.get('detail')}" for c in problems) or 'All checks passed.'
    try:
        finished = int(r.get('finished_at') or 0)
    except (TypeError, ValueError):
        finished = 0
    days = (now - finished) / 86400
    return {'restore-test': (bool(problems), title, detail, 4),
            'restore-overdue': (days > 40, 'Off-site restore test overdue', f'Last restore test finished {int(days)} days ago; it should run on the 15th of each month.', 3)}


def _drill_report_problem(r):
    """Return a short schema/count error, or None for a usable drill report."""
    if not isinstance(r, dict):
        return 'report is not a JSON object'
    targets = r.get('targets')
    if not isinstance(targets, list) or not targets:
        return 'report has no targets'
    if any(not isinstance(t, dict) or not t.get('target') for t in targets):
        return 'report contains an invalid target'
    required = [t for t in targets if t.get('required', True)]
    if any(key in r for key in ('targets_total', 'targets_required')):
        names = {t['target'] for t in required}
        missing = sorted(DRILL_REQUIRED_TARGETS - names)
        unexpected = sorted(names - DRILL_REQUIRED_TARGETS)
        if missing or unexpected:
            details = []
            if missing:
                details.append('missing: ' + ', '.join(missing))
            if unexpected:
                details.append('unexpected: ' + ', '.join(unexpected))
            return 'required target set mismatch (' + '; '.join(details) + ')'
    counts = (
        ('targets_total', len(targets)),
        ('targets_required', len(required)),
        ('targets_passed', sum(1 for t in targets if t.get('passed'))),
        ('targets_failed_required', sum(1 for t in required if not t.get('passed'))),
    )
    for key, actual in counts:
        if key not in r:
            continue  # older reports did not carry counts; the target list is still usable
        try:
            expected = int(r[key])
        except (TypeError, ValueError):
            return f'{key} is invalid'
        if expected != actual:
            return f'{key} does not match the target list'
    try:
        int(r.get('timestamp') or 0)
    except (TypeError, ValueError):
        return 'timestamp is invalid'
    return None


def restore_drill_check(now, path=RESTORE_DRILL):
    """Local monthly restore drill (homelab-restore-verify, 1st of month 05:15 on Proxmox).

    A sidecar remembers the first observation and last valid report.  Once a valid report exists,
    a missing, unreadable, or inconsistent report is a failure after the normal two-run delay.
    Before the first valid report, keep the existing DRILL_STALE_D grace period.
    """
    path = Path(path)
    state_path = path.with_name(path.name + '.alert-state.json')
    try:
        state = json.loads(state_path.read_text())
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    first_seen = state.get('first_seen')
    if not isinstance(first_seen, (int, float)) or first_seen <= 0:
        first_seen = int(now)
        state['first_seen'] = first_seen
        try:
            write_json(state_path, state)
        except OSError:
            pass
    last_good = state.get('last_good')
    if last_good is not None:
        try:
            last_good = int(last_good)
        except (TypeError, ValueError):
            last_good = None
    try:
        r = json.loads(path.read_text())
        problem = _drill_report_problem(r)
    except (OSError, ValueError, TypeError):
        r = None
        problem = 'report is missing or unreadable'
    if problem:
        reference = last_good if last_good is not None else first_seen
        days = (now - reference) / 86400
        if last_good is None and days <= DRILL_STALE_D:
            return {}
        if last_good is None:
            return {'restore-drill-overdue': (True, 'Backup restore drill overdue',
                                              f'No valid restore drill report for {int(days)} days; {problem}.', 3)}
        return {'restore-drill': (True, 'Backup restore drill report unavailable',
                                  f'{problem}; last valid report was {int(days)} days ago.', 4)}
    timestamp = int(r.get('timestamp') or 0)
    if last_good != timestamp or 'last_good' not in state:
        state['last_good'] = timestamp
        try:
            write_json(state_path, state)
        except OSError:
            pass
    targets = r['targets']
    failed = [t for t in targets if t.get('required', True) and not t.get('passed')]
    days = (now - timestamp) / 86400
    detail = '; '.join(f"{t.get('target')}: {t.get('detail')}" for t in failed)[:400]
    title = 'Backup restore drill failed' if failed else 'Backup restore drill passed'
    return {'restore-drill': (bool(failed), title, detail or 'Every verified backup came back intact.', 4),
            'restore-drill-overdue': (days > DRILL_STALE_D, 'Backup restore drill overdue',
                                      f'Last restore drill ran {int(days)} days ago; it should run on the 1st of each month.',
                                      3)}


def read_latest(path=SNAPSHOTS):
    try:
        return json.loads(path.read_text())['latest']
    except (OSError, ValueError, KeyError):
        return None


def unraid_backup_check(now, latest):
    """Unraid's own job (unraid-restic container, 04:00). Photos and Proxmox are covered by cloud_backup_check."""
    if not latest or 'unraid' not in latest:
        return {}
    hours = (now - latest['unraid']) / 3600
    return {'cloud-unraid': (hours > SOURCES['unraid'][1], 'Unraid cloud backup is stale',
                             f'Newest Unraid snapshot on Google Drive is {int(hours)} h old. Check the unraid-restic container.', 4)}


def energy_line(energy):
    """Yesterday's homelab energy from the dashboard (estimate, see its Energy & cost section), or None."""
    y = (energy or {}).get('yesterday') if isinstance(energy, dict) else None
    if not isinstance(y, dict) or not isinstance(y.get('kwh'), (int, float)):
        return None
    line = f"Energy yesterday: {y['kwh']:.1f} kWh" + (f", ${y['cost']:.2f}" if isinstance(y.get('cost'), (int, float)) else '')
    pc = (y.get('devices') or {}).get('pc')
    if isinstance(pc, (int, float)):
        line += f' (gaming PC {pc:.1f} kWh)'
    hours = y.get('covered_hours')
    if isinstance(hours, (int, float)) and hours < 23:
        line += f', readings for {hours:.0f} of 24 h'
    return line


def digest_text(now, t, f, latest, active, nightly=None, energy=None):
    """Morning summary lines. Returns (title, body, problems) from measured data only; missing data says so."""
    lines, problems = [], []
    bk = []
    for tag, (label, limit) in SOURCES.items():
        ts = (latest or {}).get(tag)
        if ts is None:
            bk.append(f'{label} no snapshot'); problems.append(f'{label} backup has no snapshot'); continue
        old = (now - ts) / 3600 > limit
        bk.append(f"{label} {time.strftime('%-I:%M %p', time.localtime(ts))}" + (' STALE' if old else ''))
        if old:
            problems.append(f'{label} backup stale')
    lines.append('Backups: ' + (', '.join(bk) if latest else 'unknown (snapshot list unavailable)'))
    try:
        rt = json.loads(RESTORE_TEST.read_text())
        state = {True: 'passed', False: 'FAILED', None: 'incomplete'}[rt.get('ok')]
        lines.append(f"Last restore test: {state} {time.strftime('%-d %b', time.localtime(rt['finished_at']))}")
        if rt.get('ok') is False:
            problems.append('Off-site restore test failed')
    except (OSError, ValueError, KeyError):
        pass
    if isinstance(nightly, dict) and nightly.get('status'):
        label = (nightly.get('model_label') or nightly.get('model') or 'local model').split(' \u00b7 ')[0]
        if nightly['status'] == 'complete':
            n = len(nightly.get('findings') or []); sk = len(nightly.get('skipped_groups') or [])
            groups = (nightly.get('evidence') or {}).get('distinct_groups')
            line = f"Nightly review: {groups if groups is not None else '?'} log groups, {n} explained on {label}" + (f', {sk} skipped' if sk else '')
            if nightly.get('fallback_reason'):
                line += f" (fallback: {nightly['fallback_reason']})"
            lines.append(line)
        elif nightly['status'] == 'failed':
            lines.append(f"Nightly review FAILED ({nightly.get('error') or 'unknown'})"); problems.append('Nightly log review failed')
    if t:
        u = t.get('unraid') or {}
        if u.get('cache_pct') is not None:
            lines.append(f"Storage: cache {u['cache_pct']}%, array {u.get('array_pct')}%")
        sy = t.get('syslog') or {}
        if sy.get('online'):
            lines.append(f"Logs (24 h): {sy.get('errors_24h', 0)} errors, {sy.get('warnings_24h', 0)} warnings from {sy.get('hosts_reporting')} hosts")
        st = t.get('speedtest') or {}
        if st.get('dl') is not None:
            lines.append(f"Internet: {round(st['dl'])} down / {round(st.get('ul') or 0)} up Mbps")
    if f:
        pend = (f.get('updates') or {}).get('pending') or []
        if pend:
            lines.append(f'Updates waiting: {len(pend)} (' + ', '.join(x['name'] for x in pend[:4]) + (' …' if len(pend) > 4 else '') + ')')
        st = f.get('staged') or {}
        if st.get('available'):
            bits = []
            if st.get('count'):
                bits.append(f"{st['count']} commit" + ('s' if st['count'] != 1 else '') + ' staged')
            if st.get('drift'):
                bits.append('live ' + ', '.join(st['drift']) + (' differ' if len(st['drift']) > 1 else ' differs') + ' from repo')
            if bits:
                lines.append('Dashboard: ' + ' + '.join(bits) + ' — not deployed yet')
        smart = f.get('smart') or {}
        for d in smart.get('disks') or []:
            a = d.get('attrs') or {}
            bad = {k: v for k, v in a.items() if k in ('reallocated', 'pending', 'offline_uncorrectable', 'reported_uncorrectable') and v}
            if bad:
                problems.append(f"{d.get('role')} disk: " + ', '.join(f'{v} {k.replace("_", " ")}' for k, v in bad.items()))
            if d.get('running_remaining_pct') is not None:
                lines.append(f"Self-test running on {d.get('role')} ({d['running_remaining_pct']}% left)")
    if energy_line(energy):
        lines.append(energy_line(energy))
    if active:
        problems += [f'Active alert: {x}' for x in active]
    if problems:
        lines.insert(0, 'Needs attention: ' + '; '.join(problems))
    title = 'Homelab: all good' if not problems else f'Homelab: {len(problems)} thing' + ('s' if len(problems) > 1 else '') + ' to check'
    return title, '\n'.join(lines), problems


def ask_qwen(prompt, wait=420):
    """Ask Homepage's Ask Qwen on the Unraid A310 (Nemotron Bolt E4B since 13 Nov 2026). Returns (answer, model) or (None, reason).
    Never the PC: a scheduled digest or an alert's Ask AI must not evict the model Ryan is using (12 Nov 2026)."""
    body = json.dumps({'prompt': prompt[:3000], 'target': 'a310'}).encode()
    headers = {'Content-Type': 'application/json', 'X-Qwen-Request': '1'}
    deadline = time.time() + wait
    while True:
        try:
            urllib.request.urlopen(urllib.request.Request(QWEN_URL, data=body, method='POST', headers=headers), timeout=20).read()
            break
        except urllib.error.HTTPError as e:
            if e.code != 409 or time.time() > deadline:
                return None, f'Ask Qwen refused the question ({e.code}).'
            time.sleep(30)  # another question or the nightly review is running
        except Exception:
            return None, 'Ask Qwen is unreachable.'
    while time.time() < deadline:
        time.sleep(5)
        try:
            with urllib.request.urlopen(urllib.request.Request(QWEN_URL, headers={'X-Qwen-Request': '1'}), timeout=20) as r:
                job = json.load(r)
        except Exception:
            continue
        if job.get('status') == 'complete':
            return job.get('answer'), job.get('model')
        if job.get('status') == 'failed':
            return None, job.get('error') or 'Ask Qwen could not answer.'
    return None, 'Ask Qwen took too long.'


def active_alerts(state=None, details=None):
    state = state if state is not None else read_state()
    details = details if details is not None else read_details()
    return [details.get(k, {}).get('title', k) for k, v in state.items() if v.get('alerted')]


def read_state():
    """Last run's alert state. A missing or corrupt file (e.g. a run killed mid-write) starts fresh rather than
    crashing every later run, which used to silence all alerts."""
    try:
        d = json.loads(STATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    """Atomic write: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def read_details():
    try:
        return json.loads(DETAILS.read_text())
    except (OSError, ValueError):
        return {}


def remember(key, title, detail, now):
    d = read_details()
    d[key] = {'title': title, 'detail': detail, 'at': int(now)}
    DETAILS.parent.mkdir(parents=True, exist_ok=True)
    write_json(DETAILS, d)


def run_digest(now):
    def safe(path):
        try:
            return fetch(path, timeout=120)
        except Exception:
            return None
    t, f, s = safe('/api/telemetry'), safe('/api/fleet'), safe('/api/storage?window=900')
    refresh_snapshots(now, every=0)
    title, body, problems = digest_text(now, t, f, read_latest(), active_alerts(), ((s or {}).get('activity') or {}).get('nightly'), (s or {}).get('energy'))
    answer, model = ask_qwen('This is my homelab morning summary, from measured data:\n' + body +
                             '\nIn at most two short sentences: is anything unusual or worth doing today? '
                             'If nothing stands out, say so. Do not repeat the numbers.', wait=480)
    if answer:
        body += f'\n\nQwen ({(model or "local").split(" · ")[0]}): {answer.strip()[:600]}'
    send('info', title, body, 2 if not problems else 3, markdown=False)


def http_ok(url, timeout=4):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def pc_awake():
    return subprocess.run(['ping', '-c', '1', '-W', '2', PC], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def paused_for_game():
    """True/False from the PC's game-watch flag, None when the PC can't be asked (then nothing is concluded)."""
    try:
        out = subprocess.run(['/usr/local/bin/pcps'], input=f"if (Test-Path '{GAME_FLAG}') {{ 'GAME=yes' }} else {{ 'GAME=no' }}",
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return None
    return True if 'GAME=yes' in out else False if 'GAME=no' in out else None


def basalt_task_exists():
    """True/False from the PC's task scheduler (a Disabled task counts as absent: Flash was retired 19 Dec 2026 with its task disabled), None when the PC can't be asked (then nothing is concluded)."""
    try:
        out = subprocess.run(['/usr/local/bin/pcps'], input="$t = Get-ScheduledTask -TaskName 'Basalt-Flash' -ErrorAction SilentlyContinue; if ($t -and $t.State -ne 'Disabled') { 'TASK=yes' } else { 'TASK=no' }",
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return None
    return True if 'TASK=yes' in out else False if 'TASK=no' in out else None


def ai_engine_checks(awake=pc_awake, llama_ok=None, game=paused_for_game, kv_ok=None, basalt_ok=None, basalt_task=None, basalt_seen_up=False):
    """The PC's three AI engines, only while the PC is awake (asleep is normal, and keeps the last state).
    llama-server (:8080) and the KV-streaming 27B (:8092) are stopped on purpose during games, so they only count as
    down when no game is running; Basalt (:8090) is game-unloaded the same way."""
    if not awake():
        return {}
    out = {}
    up = llama_ok() if llama_ok else http_ok(f'http://{PC}:8080/health')
    if up:
        out['llama-down'] = (False, 'llama-server is not running', '', 3)
    else:
        playing = game()
        if playing is not None:
            out['llama-down'] = (not playing, 'llama-server is not running',
                                 'The gaming PC is awake, no game is running, and llama-server (:8080) does not answer. On the PC: Start-Service llm-router.', 3)
    # The KV-streaming llama-server (:8092, the three 27B models, 18 Nov 2026); game-watch stops it during games too.
    up = kv_ok() if kv_ok else http_ok(f'http://{PC}:8092/health')
    if up:
        out['kvllama-down'] = (False, 'The 27B model server is not running', '', 3)
    else:
        playing = game()
        if playing is not None:
            out['kvllama-down'] = (not playing, 'The 27B model server is not running',
                                   'The gaming PC is awake, no game is running, and the KV-streaming llama-server (:8092: 27B, Heretic, Cold Fusion) does not answer. On the PC: Start-Service llm-router-kv.', 3)
    # Flash Smart (:8090, the only Flash model since 30 Nov 2026; the IQ3 build it replaced is retired). Game-watch
    # unloads it during games, like llama-server, so a game is a pause, not a failure. Only expected while the
    # Basalt-Flash task exists (the task keeps its name) or :8090 answered on an earlier check.
    up = basalt_ok() if basalt_ok else http_ok(f'http://{PC}:8090/health')
    if up:
        out['basalt-down'] = (False, 'Flash Smart is not running', '', 3)
    else:
        task = basalt_task() if basalt_task else basalt_task_exists()
        if task is True or (task is None and basalt_seen_up):  # task enabled, or the PC couldn't be asked and :8090 answered before
            playing = game()
            if playing is not None:
                out['basalt-down'] = (not playing, 'Flash Smart is not running',
                                      'The gaming PC is awake, no game is running, and Flash Smart (:8090) does not answer. On the PC: Start-ScheduledTask Basalt-Flash.', 3)
    return out


def broker_check(ok=None):
    """The GPU broker on LXC 104 (gpu_broker.py): every AI client goes through its one URL :8000 since 2 Nov 2026, so a
    dead or hung broker silently stops all of them. Checked whether or not the PC is awake (the broker answers /health
    itself). systemd's Restart=on-failure covers a crash, not a hang."""
    up = ok() if ok else http_ok('http://192.168.0.2:8000/health', timeout=6)
    return {'broker-down': (not up, 'GPU broker is not answering',
                            'Every local-AI client (Open WebUI, pi, Ask box) uses http://192.168.0.2:8000. '
                            'On LXC 104: systemctl restart homelab-gpu-broker; journalctl -u homelab-gpu-broker.', 4)}



DVR_URL = 'http://192.168.0.13:8791'
DVR_RECENT_S = 24 * 3600
DVR_WORDS = {'failed': 'failed', 'missed': 'was missed', 'interrupted': 'was interrupted'}


def dvr_fetch(path):
    with urllib.request.urlopen(DVR_URL + path, timeout=6) as r:
        return json.load(r)


def dvr_check(now=None, get=dvr_fetch):
    """iptv-dvr (LXC 102 :8791): service down, low disk, or a recording that failed, was missed or was interrupted.

    Reads each recording's status, not last_errors: that holds only five log lines, and routine requests push a failure
    out in under a minute. One key per recording, so a second failure still alerts. The recorder's error text never
    goes into an alert (it can hold stream addresses). Healthy checks return False so an outage can recover."""
    now = time.time() if now is None else now
    try:
        status = get('/api/status')
    except Exception:
        return {'dvr-down': (True, 'IPTV recorder is not answering',
                             'Nothing can record until it is back. On LXC 102: systemctl status iptv-dvr; journalctl -u iptv-dvr.', 4)}
    out = {'dvr-down': (False, 'IPTV recorder is not answering', 'The recorder answers again.', 4)}
    low = bool(status.get('low_disk'))
    free = (status.get('disk_free_bytes') or 0) / 1e9
    floor = (status.get('disk_min_free_bytes') or 0) / 1e9
    out['dvr-low-disk'] = (low, 'IPTV recorder disk is low',
                           f'{free:.0f} GB free; the limit is {floor:.0f} GB.' + (' New recordings will not start.' if low else ''), 3)
    try:
        recs = [r for r in get('/api/recordings') if isinstance(r, dict)]
    except Exception:
        return out  # the service answered; try the list again on the next run
    for r in recs:
        word = DVR_WORDS.get(r.get('status'))
        if not word:
            continue
        try:
            at = datetime.datetime.fromisoformat(str(r.get('end') or r.get('start')).replace('Z', '+00:00')).timestamp()
        except ValueError:
            continue
        if at < now - DVR_RECENT_S:
            continue
        # The recorder retries a failed timer until its end: a later part that records or finished means it worked out.
        if r.get('status') == 'failed' and r.get('timer_id') and any(
                o.get('timer_id') == r['timer_id'] and (o.get('id') or 0) > (r.get('id') or 0)
                and o.get('status') in ('recording', 'finishing', 'done') for o in recs):
            continue
        title = re.sub(r'\S+://\S+', '', re.sub(r'[\x00-\x1f]+', ' ', str(r.get('title') or ''))).strip()[:80] or 'A recording'
        out[f"dvr-rec:{r.get('id')}"] = (True, f'Recording {word}: {title}',
                                         'Details are in the IPTV app under Recordings, and on the dashboard Media page.', 3)
    return out


SPILL_UTIL_PCT = 85   # GPU busy...
SPILL_POWER_W = 100   # ...but drawing little (7 Nov: spill ~85 W; healthy Gemma QAT dips to 117 W, median 220; CF 260+): a llama model that no longer fits VRAM (Windows moved part of it to RAM;
                      # measured ~85 W at 100 % with 1-60 tok/s; normal Cold Fusion/Gemma generation draws far more)


def live_ai(wait=4.0, sleep=time.sleep):
    """/api/ai/live starts the dashboard's 30 s watch window; the PC GPU is only sampled while watching, so read twice."""
    fetch('/api/ai/live', timeout=10)
    sleep(wait)
    return fetch('/api/ai/live', timeout=10)


def gpu_spill_check(live=live_ai, now=None):
    """llama-server generating while the GPU is busy but drawing little power = VRAM spill (7 Nov 2026: the 64k Cold
    Fusion config sits within ~55 MiB of the CUDA budget). The flash/basalt servers are skipped: they are RAM/SSD-bound
    and draw ~100-140 W normally. Not generating counts as fine (resets the count); missing/stale data changes nothing."""
    try:
        d = live()
    except Exception:
        return {}
    g = ((d or {}).get('gpu') or {}).get('latest') or {}
    now = time.time() if now is None else now
    util, power, seen = g.get('utilization_pct'), g.get('power_w'), g.get('observed_at')
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (util, power, seen)) or now - seen > 30:
        return {}
    model = d.get('active_model') or ''
    generating = bool(d.get('is_active')) and bool(model) and 'flash-next' not in model and 'basalt' not in model
    bad = generating and util >= SPILL_UTIL_PCT and power < SPILL_POWER_W
    return {'gpu-spill': (bad, 'Local AI model spilled out of VRAM',
                          f'{model or "A llama-server model"} is generating with the GPU {util:.0f}% busy at only {power:.0f} W: '
                          'part of it sits in system RAM and answers are very slow. Something else is using VRAM, or the '
                          'model config no longer fits. Unload it (dashboard engine switch) or close the other GPU app; '
                          'settings in C:\\llm\\models.ini.', 3)}


# Decode-regression alert: broker ai_requests on LXC 104, judged on ms per
# drafted step (gen_tps swings with the text). steps = draft_n / 12,
# ms_step = 1000 * gen_n / gen_tps / steps, context = prompt_n + cache_n.
# Normal ms/step since 21 Dec 18:00, interpolated between these points:
# short 32, 50k 40, 99k 48, 159k 57, 219k 63. Bad when the median ratio to
# normal for each request's own context exceeds 1.35 (35% above normal).
# Per-engine config so other engines can be added later.
DECODE_REGRESSION = {
    'glimmerexl3': {'window_h': 6, 'min_gen': 60, 'min_samples': 5,
                    'normal': [(0, 32.0), (50000, 40.0), (99000, 48.0), (159000, 57.0), (219000, 63.0)],
                    'slow_factor': 1.35, 'label': 'Muse-Glimmer'},
}


def _normal_ms_step(ctx, points):
    """Normal ms/step at `ctx`: linear interpolation between points, clamped at the ends."""
    if ctx <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if ctx <= x1:
            return y0 + (y1 - y0) * (ctx - x0) / (x1 - x0)
    return points[-1][1]


def _decode_rows(engine, since):
    """Successful ai_requests rows for one engine since `since`, via pct exec on LXC 104. Raises on failure."""
    code = ("import sqlite3,json,sys; c=sqlite3.connect('/var/lib/homelab-dashboard/metrics.sqlite3'); "
            "print(json.dumps(c.execute('SELECT prompt_n,cache_n,gen_n,gen_tps,draft_n FROM ai_requests "
            "WHERE engine=? AND ok=1 AND ts>=? AND gen_n>=? AND gen_tps IS NOT NULL AND draft_n IS NOT NULL', "
            "(sys.argv[1], float(sys.argv[2]), int(sys.argv[3]))).fetchall()))")
    out = subprocess.run(['pct', 'exec', '104', '--', 'python3', '-c', code, engine, str(since), '1'],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError('ai_requests query failed: ' + out.stderr.strip()[:200])
    return json.loads(out.stdout)


def decode_regression_checks(now=None, fetch_rows=None):
    """One key per configured engine: bad when the median ms/step ratio to normal (last `window_h`,
    gen_n >= min_gen) exceeds slow_factor, with at least min_samples rows. Missing data / too few rows
    omits the key (no false alert, no false recovery). fetch_rows(engine, since) is injectable for tests;
    the default reads the broker DB on LXC 104."""
    now = time.time() if now is None else now
    out = {}
    for engine, cfg in DECODE_REGRESSION.items():
        try:
            rows = (fetch_rows or _decode_rows)(engine, now - cfg['window_h'] * 3600)
        except Exception:
            continue
        ratios, ms_steps = [], []
        for row in rows:
            if len(row) != 5:
                continue
            prompt_n, cache_n, gen_n, gen_tps, draft_n = row
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (prompt_n, cache_n, gen_n, gen_tps, draft_n)):
                continue
            if gen_n < cfg['min_gen'] or gen_tps <= 0 or draft_n <= 0:
                continue
            steps = draft_n / 12
            ms_step = 1000 * gen_n / gen_tps / steps
            ratios.append(ms_step / _normal_ms_step(prompt_n + cache_n, cfg['normal']))
            ms_steps.append(ms_step)
        if len(ratios) < cfg['min_samples']:
            continue
        med_ratio = statistics.median(ratios)
        bad = med_ratio > cfg['slow_factor']
        out[f'decode:{engine}'] = (bad, f'{cfg["label"]} decode is slow',
            f"Median ms/step over the last {cfg['window_h']} h is {med_ratio:.2f}x normal for each request's context "
            f"(median {statistics.median(ms_steps):.1f} ms/step, n={len(ratios)}, threshold {cfg['slow_factor']:.2f}x). "
            'A lost patch, a VRAM spill or a driver change is the usual cause; check :8098 /health and the exllamav3 patch check.', 3)
    return out


CADDY = '192.168.0.20'
CA_KEY = Path('/var/lib/homelab-alerts/caddy-ca-key.txt')  # Caddy root key id first seen; a change means devices must re-trust
LEAF_MIN_H = 3  # Caddy's 12 h local certs renew with ~4 h left, so under 3 h means renewal is stuck


def lan_names():
    try:
        text = subprocess.run(['pct', 'exec', '115', '--', 'cat', '/etc/caddy/Caddyfile'], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return []
    text = re.sub(r'#.*', '', text)  # names in comments are not sites
    # names declared as http://name.lan are HTTP-only on purpose (e.g. the CA bootstrap); not cert candidates
    return sorted(set(re.findall(r'(?<!http://)(?<!https://)\b([a-z0-9-]+(?:\.[a-z0-9-]+)*\.lan)\b', text)))


def served_chain(name):
    """[(not_after_epoch, authority_key_id)] for the certificates Caddy serves for `name`, leaf first; [] if none."""
    import calendar
    try:
        raw = subprocess.run(['openssl', 's_client', '-connect', f'{CADDY}:443', '-servername', name, '-showcerts'],
                             input='', capture_output=True, text=True, timeout=8).stdout
    except Exception:
        return []
    out = []
    for pem in re.findall(r'-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----', raw, re.S):
        info = subprocess.run(['openssl', 'x509', '-noout', '-enddate', '-ext', 'authorityKeyIdentifier'], input=pem,
                              capture_output=True, text=True, timeout=5).stdout
        end = re.search(r'notAfter=(.+)', info)
        aki = re.search(r'([0-9A-F]{2}(?::[0-9A-F]{2}){8,})', info)
        if end:
            out.append((calendar.timegm(time.strptime(end.group(1).strip(), '%b %d %H:%M:%S %Y %Z')), aki.group(1) if aki else None))
    return out


def cert_checks(now, names=None, chain=served_chain, key_file=CA_KEY):
    """HTTPS on the *.lan names behind Caddy: one grouped check for the site certificates, one for its local CA."""
    from concurrent.futures import ThreadPoolExecutor
    names = lan_names() if names is None else names
    if not names:
        return {}
    with ThreadPoolExecutor(8) as pool:
        chains = dict(zip(names, pool.map(chain, names)))
    if not any(chains.values()):  # nothing answered at all: Caddy or the network, not certificates
        return {'lan-certs': (True, 'HTTPS on *.lan is down', f'Caddy ({CADDY}, LXC 115) served no certificate for any of {len(names)} names.', 4)}
    leaf, ca, keys = [], [], set()
    for name, ch in chains.items():
        if not ch:
            leaf.append(f'{name}: no certificate'); continue
        hours = (ch[0][0] - now) / 3600
        if hours < LEAF_MIN_H:
            leaf.append(f'{name}: ' + (f'expires in {hours:.1f} h' if hours > 0 else 'expired'))
        if len(ch) > 1:
            if (ch[1][0] - now) / 86400 < 1:
                ca.append(f'intermediate for {name} expires in {(ch[1][0] - now) / 3600:.0f} h')
            if ch[1][1]:
                keys.add(ch[1][1])
    known = key_file.read_text().strip() if key_file.exists() else None
    if keys and known is None:
        key_file.parent.mkdir(parents=True, exist_ok=True); key_file.write_text(sorted(keys)[0])
    elif keys and known not in keys:
        ca.append('Caddy has a new root CA, so devices that trusted the old one will show certificate warnings until it is trusted again '
                  '(then delete ' + str(key_file) + ' to accept it)')
    detail = '; '.join(leaf[:8]) + (f' (+{len(leaf) - 8} more)' if len(leaf) > 8 else '')
    detail = f'Caddy (LXC 115) is not renewing these: {detail}' if leaf else ''
    return {'lan-certs': (bool(leaf), 'HTTPS certificates are not renewing', detail, 3),
            'lan-ca': (bool(ca), 'Caddy certificate authority problem', '; '.join(ca), 3)}


# Runaway CPU hogs (SPEC-cpu-hog-alerts-20261209): a stuck loop or orphaned script burning a core for hours
# (like the 38-hour Python script of 7 Dec) is caught by CPU burned between consecutive 5-minute runs, not by
# ps %cpu, which is a lifetime average and hides a daemon that locked up for 3 hours. Notify only: nothing
# is ever killed or reniced automatically.
CPU_HOG_HOT = 0.70        # cores burned in the window that starts/keeps a hot streak
CPU_HOG_COOL = 0.50       # a run below this counts toward the cool reset (survives brief I/O dips)
CPU_HOG_COOL_RUNS = 2     # consecutive runs below CPU_HOG_COOL clear the streak
CPU_HOG_MIN_S = 7200      # alert after 2 h sustained, clean headroom over normal builds/transcodes/backups
CPU_HOG_MAX_DT = 1800     # a bigger gap (reboot, paused timer) re-baselines instead of computing a rate
CPU_HOG_IGNORE = set()    # host:pid:starttime keys never alerted on (add a legit multi-hour job if one trips)
CPU_HOG_FILE = Path('/var/lib/homelab-alerts/cpu-hogs.json')
CPU_HOG_HOSTS = {'unraid': ['ssh', 'unraid'],
                 'orangepi': ['ssh', '-i', '/root/.ssh/id_orangepi', 'root@192.168.0.10']}
CPU_HOG_LABEL = {'proxmox': 'Proxmox', 'unraid': 'Unraid', 'orangepi': 'Orange Pi'}

# One short remote program (piped over SSH to `timeout -k 5 8 python3 -`): pid starttime cpu_sec tty_nr cmdline
# for every non-kernel process. Same fields the local /proc walk reads.
CPU_SAMPLE_SCRIPT = (
    "import glob, os\n"
    "tck = os.sysconf('SC_CLK_TCK')\n"
    "for d in glob.glob('/proc/[0-9]*'):\n"
    "    try:\n"
    "        s = open(d + '/stat').read()\n"
    "        c = open(d + '/cmdline', 'rb').read().replace(b'\\x00', b' ').decode('utf-8', 'replace').strip()\n"
    "        if not c:\n"
    "            continue\n"
    "        r = s[s.rfind(')') + 2:].split()\n"
    "        print(d[6:], r[19], round((int(r[11]) + int(r[12])) / tck, 3), r[4], c)\n"
    "    except OSError:\n"
    "        pass\n"
)


def proc_samples():
    """[(pid, starttime, cpu_sec, tty_nr, cmdline, scope)] for every non-kernel process on the Proxmox host;
    Proxmox sees host and LXC processes directly, and /proc/<pid>/cgroup tags each one 'LXC <vmid>' or 'proxmox'."""
    tck = os.sysconf('SC_CLK_TCK')
    out = []
    try:
        names = os.listdir('/proc')
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat = Path(f'/proc/{name}/stat').read_text()
            cmdline = Path(f'/proc/{name}/cmdline').read_bytes().replace(b'\x00', b' ').decode('utf-8', 'replace').strip()
            cgroup = Path(f'/proc/{name}/cgroup').read_text()
        except OSError:
            continue  # exited between listing and reading
        if not cmdline:
            continue  # kernel thread
        try:
            rest = stat[stat.rfind(')') + 2:].split()  # rest[0] is field 3, so 1-based field n is rest[n-3]
            lxc = re.search(r'/lxc/(\d+)', cgroup)
            out.append((int(name), int(rest[19]), (int(rest[11]) + int(rest[12])) / tck, int(rest[4]), cmdline,
                        f'LXC {lxc.group(1)}' if lxc else 'proxmox'))
        except (ValueError, IndexError):
            continue
    return out


def remote_cpu_samples(base, label):
    """The same sample over one short SSH call. None when the host is unreachable: that host is then left out
    of the run entirely, so an unreachable host never delays the rest (<= 8 s remote, 15 s local cap) and never
    causes a false alert or a false recovery."""
    try:
        r = subprocess.run(base + ['timeout', '-k', '5', '8', 'python3', '-'], input=CPU_SAMPLE_SCRIPT,
                           capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            return None
        out = []
        for line in r.stdout.splitlines():
            parts = line.split(None, 4)
            if len(parts) == 5:
                try:
                    out.append((int(parts[0]), int(parts[1]), float(parts[2]), int(parts[3]), parts[4], label))
                except ValueError:
                    continue
        return out
    except Exception:
        return None


_SECRET_ARG = re.compile(r'(?i)([\w.-]*(?:pass|pwd|token|secret|key|auth|cred)[\w.-]*=)\S+')
_SECRET_FLAG = re.compile(r'(?i)(--[\w.-]*(?:pass|pwd|token|secret|key|auth|cred)[\w.-]*)(=|\s+)(\S+)')


def redact_cmdline(cmd):
    """Mask secret-looking values in a command line before it is stored in an alert or a log: name=value with a
    secret-looking name (env style), and --flag value / --flag=value forms."""
    cmd = _SECRET_ARG.sub(r'\1REDACTED', cmd)
    return _SECRET_FLAG.sub(lambda m: m.group(1) + m.group(2) + 'REDACTED', cmd)


def cpu_hog_streaks(samples, state, now):
    """Track hot streaks in the state dict across runs. samples: {host: [proc, ...]} (a host absent from it is
    unreachable and its entries are kept for later). Returns ({host: [(scope, pid, pct, duration_h, cmdline, tty_nr)]},
    new_state); state entries are keyed host:pid:starttime, immune to PID reuse."""
    procs = dict((state or {}).get('procs') or {})
    hogs, live = {}, set()
    for host, plist in samples.items():
        found = []
        for pid, starttime, cpu_sec, tty_nr, cmdline, scope in plist:
            key = f'{host}:{pid}:{starttime}'
            live.add(key)
            if key in CPU_HOG_IGNORE:
                procs[key] = {'ts': now, 'cpu_sec': cpu_sec}
                continue
            prev = procs.get(key)
            hot_since, cool, rate = (prev or {}).get('hot_since'), (prev or {}).get('cool') or 0, None
            if prev and prev.get('ts') is not None:
                dt = now - prev['ts']
                if dt > CPU_HOG_MAX_DT:   # reboot or long pause: re-baseline, no streak carried over
                    hot_since, cool = None, 0
                elif dt > 0:
                    delta = cpu_sec - (prev.get('cpu_sec') or 0)
                    rate = delta / dt if delta >= 0 else None  # a negative delta is a reading error: ignore it
            if rate is not None:
                if rate >= CPU_HOG_HOT:
                    hot_since, cool = hot_since or now, 0
                elif rate < CPU_HOG_COOL:
                    cool += 1
                    if cool >= CPU_HOG_COOL_RUNS:
                        hot_since, cool = None, 0
                else:   # between the thresholds: keep the streak, but the dip counter starts over
                    cool = 0
            entry = {'ts': now, 'cpu_sec': cpu_sec, 'hot_since': hot_since, 'cool': cool,
                     'rate': rate if rate is not None else (prev or {}).get('rate')}
            if hot_since is not None:  # consumers (the dashboard's fleet probe) read the culprit from here:
                entry['scope'], entry['cmd'] = scope, redact_cmdline(cmdline)[:140]  # redacted and truncated
            procs[key] = entry
            if hot_since is not None and now - hot_since >= CPU_HOG_MIN_S:
                found.append((scope, pid, int((rate if rate is not None else procs[key]['rate'] or 0) * 100),
                              (now - hot_since) / 3600, cmdline, tty_nr))
        if found:
            hogs[host] = found
    # a process that is gone is pruned; entries of unreachable hosts stay until that host answers again
    procs = {k: v for k, v in procs.items() if k.split(':', 1)[0] not in samples or k in live}
    return hogs, {'procs': procs}


def cpu_hog_checks(now, samples=None, path=CPU_HOG_FILE):
    """One alert key per host, bad while any process there sustained >= CPU_HOG_HOT of a core for >= 2 h.
    A reachable host with no hogs still reports (False, ...) so transitions() sends the recovery when the hog
    exits or is killed. An unreachable host is omitted for that run."""
    if samples is None:
        samples = {'proxmox': proc_samples()}
        for host, base in CPU_HOG_HOSTS.items():
            procs = remote_cpu_samples(base, host)
            if procs is not None:
                samples[host] = procs
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    hogs, new_state = cpu_hog_streaks(samples, state, now)
    new_state['ts'] = int(now)
    write_json(path, new_state)
    out = {}
    for host in ('proxmox', 'unraid', 'orangepi'):
        if host not in samples:
            continue  # unreachable: omit the key this run - no false alert, no false recovery
        label, found = CPU_HOG_LABEL[host], sorted(hogs.get(host) or [], key=lambda h: -h[2])
        if found:
            lines = [f'{scope} pid {pid} {pct}% for {dur:.1f} h' + ('' if tty else ', no tty')
                     + f' - {redact_cmdline(cmd)[:140]}' for scope, pid, pct, dur, cmd, tty in found]
            n = len(found)
            out[f'cpu-hog:{host}'] = (True, f'Runaway CPU hog{"s" if n > 1 else ""} on {label}',
                                      f'{n} process{"es" if n > 1 else ""} at >= {int(CPU_HOG_HOT * 100)}% of a core for over {CPU_HOG_MIN_S // 3600} h:\n'
                                      + '\n'.join(lines) + '\nAlert only - nothing is killed automatically.', 3)
        else:
            out[f'cpu-hog:{host}'] = (False, f'No runaway CPU hogs on {label}', '', 3)
    return out


def hold_for_maintenance(sends, state, snoozed):
    """While alerts are snoozed, new problems are not sent and stay un-alerted, so anything still bad when the snooze
    ends alerts on the next run. Recoveries of earlier alerts still go out."""
    if not snoozed:
        return sends
    kept = []
    for send in sends:
        if send[1] == 'down':
            state[send[0]]['alerted'] = False
        else:
            kept.append(send)
    return kept


def transitions(prev, current):
    """Yield (key, kind, title, detail, priority) to send, and the new state."""
    sends, state = [], {}
    for key, (bad, title, detail, prio) in current.items():
        p = prev.get(key, {'count': 0, 'alerted': False})
        count = p['count'] + 1 if bad else 0
        need = 1 if key == 'updates-failed' else CONSECUTIVE
        alerted = p['alerted']
        if bad and not alerted and count >= need:
            sends.append((key, 'down', title, detail, prio)); alerted = True
        elif not bad and alerted:
            sends.append((key, 'up', title, detail, 3)); alerted = False
        state[key] = {'count': count, 'alerted': alerted, 'seen_up': (not bad) or bool(p.get('seen_up'))}  # seen_up: this check reported healthy at least once since the state was written
    for key, p in prev.items():  # checks that vanished keep their state (missing data is not a recovery)
        state.setdefault(key, p)
    return sends, state


def topic():
    m = re.search(r'^TOPIC="([^"]+)"', WATCHDOG.read_text(), re.M)
    if not m:
        raise SystemExit('No TOPIC in watchdog')
    return m.group(1)


def header_text(text):
    """ntfy reads raw header bytes as UTF-8, so anything outside ASCII (°, ·, accents) goes as an RFC 2047 encoded word."""
    try:
        text.encode('ascii')
        return text
    except UnicodeEncodeError:
        import base64
        return '=?UTF-8?B?' + base64.b64encode(text.encode()).decode() + '?='


# Dashboard page an alert opens in the Android app (tapping the ntfy notification follows homelab://view/<page>).
# One path segment only: the app (MainActivity PAGES, v1.10) takes the link's last segment and accepts only
# overview services ai media network fleet storage infra updates. 'infra' redirects to Operations > Backups and
# 'updates' to Hosts > Updates; Operations > Logs needs an app update (nightly alerts land on Backups until then).
PAGES = (('cloud-', 'infra'), ('config-backup', 'infra'), ('restore-', 'infra'), ('smart-', 'storage'),
         ('c200-hdd', 'storage'), ('c200-smart', 'storage'), ('c200-mirror', 'storage'), ('c200-btrfs', 'storage'),
         ('c200-scrub', 'storage'), ('c200-', 'fleet'),
         ('lan-', 'network'), ('speedtest-', 'network'), ('llama-', 'ai'), ('basalt-', 'ai'), ('broker-', 'ai'), ('decode:', 'ai'), ('updates-', 'updates'),
         ('docker:', 'fleet'), ('app:', 'media'), ('dvr-', 'media'), ('units:', 'fleet'), ('mount:', 'fleet'), ('pi-', 'fleet'), ('nightly-', 'infra'),
         ('cpu-hog:', 'fleet'))
SNOOZE = ('http, Snooze 2 h, http://192.168.0.2/api/action/maintenance, method=POST, headers.X-Dashboard-Action=1, '
          'headers.Content-Type=application/json, body=\'{"minutes":120}\', clear=true')


def page_for(key):
    return next((page for prefix, page in PAGES if key and key.startswith(prefix)), 'overview')


def sequence_id(key):
    """ntfy sequence ID for an alert key: the recovery replaces the problem's notification instead of adding another."""
    return re.sub(r'[^A-Za-z0-9_-]', '-', key)[:64]


def send(kind, title, detail, prio, key=None, markdown=False, tags=None):
    head = ('RECOVERED: ' if kind == 'up' else '') + title
    tags = tags or {'up': 'white_check_mark', 'info': 'house'}.get(kind, 'warning')
    headers = {'Title': header_text(head), 'Priority': str(prio), 'Tags': tags}
    if markdown:
        headers['Markdown'] = 'yes'
    if key:
        headers['Click'] = 'homelab://view/' + page_for(key)
        headers['X-Sequence-ID'] = sequence_id(key)
    if kind == 'down' and key:  # buttons work from the phone on LAN or WireGuard; homelab-why pushes its answer back
        headers['Actions'] = f'http, Ask AI, {WHY_URL}?key={urllib.parse.quote(key)}, method=POST, clear=true; ' + SNOOZE
    req = urllib.request.Request('https://ntfy.sh/' + topic(), data=detail.encode(), method='POST', headers=headers)
    urllib.request.urlopen(req, timeout=15).read()


def why_prompt(title, detail):
    return (f'My homelab alert just fired: "{title}". Detail: {detail}\n'
            'What does it most likely mean, what should I check first, and is it urgent? Under 120 words. '
            'Say which parts come from the observations and which are general knowledge.')


def serve_why(port=8997):
    """POST /why?key=<alert key> or /why?title=..&detail=..: answer in the background, push to ntfy. Only known alert keys; one at a time."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    busy = threading.Lock()

    def answer(key, info):
        try:
            text, model = ask_qwen(why_prompt(info['title'], info['detail']))
            send('info', f"Why: {info['title']}", (text or f'No answer: {model}')[:3500], 3, markdown=True, tags='robot')
        finally:
            busy.release()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # The ntfy app's button sends no Origin; a web page always does. Refusing those stops any site open on a
            # LAN device from starting AI jobs and pushing its own text to the ntfy topic (audit, 30 Oct 2026).
            if self.headers.get('Origin') is not None:
                return self.reply(403, 'Forbidden.')
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            key = (q.get('key') or [''])[0]
            info = read_details().get(key)
            if not info and q.get('title'):  # senders on other hosts put the alert text in the button URL
                info = {'title': q['title'][0][:200], 'detail': (q.get('detail') or [''])[0][:1500]}
            if urllib.parse.urlparse(self.path).path != '/why' or not info:
                return self.reply(404, 'Unknown alert.')
            if not busy.acquire(blocking=False):
                return self.reply(202, 'Already asking Qwen about an alert. That answer arrives as a notification; tap again after it if you need this one too.')  # 2xx so ntfy doesn't show a failure on a repeat tap
            threading.Thread(target=answer, args=(key, info), daemon=True).start()
            self.reply(202, 'Asking Qwen. The answer arrives as a notification.')

        def reply(self, code, text):
            raw = text.encode()
            self.send_response(code); self.send_header('Content-Type', 'text/plain'); self.send_header('Content-Length', str(len(raw)))
            self.end_headers(); self.wfile.write(raw)

        def log_message(self, *a):
            pass

    with ThreadingHTTPServer(('0.0.0.0', port), Handler) as srv:
        srv.serve_forever()


def main(argv):
    if '--digest' in argv:
        run_digest(time.time())
        return 0
    if '--serve-why' in argv:
        serve_why()
        return 0
    if '--test' in argv:
        detail = 'homelab-alerts is installed and can reach your ntfy topic. Tap "Ask AI" to test the button (needs LAN or WireGuard).'
        remember('test', 'Homelab alerts test', 'A test alert sent by hand to check ntfy delivery and the Ask AI button.', time.time())
        send('down', 'Homelab alerts test', detail, 2, key='test')
        return 0
    if '--test-decode' in argv:
        # One manual test notification for the decode-regression check: evaluates live data, sends once,
        # writes no alert state (the 5-minute timer owns state/transitions).
        cur = decode_regression_checks()
        if 'decode:glimmerexl3' in cur:
            bad, title, detail, prio = cur['decode:glimmerexl3']
            send('down', title, 'TEST (manual --test-decode, no state written). Current check: bad=' + str(bad) + '. ' + detail, 3, key='decode:glimmerexl3')
        else:
            send('down', 'Muse-Glimmer decode check (test)', 'TEST (manual --test-decode, no state written). No judged data in the window, so the check would stay silent.', 3, key='decode:glimmerexl3')
        return 0
    now = time.time()
    def safe(path):
        try:
            return fetch(path)
        except Exception:
            return None
    t, s, f = safe('/api/telemetry'), safe('/api/storage?window=900'), safe('/api/fleet')
    if t is None:  # Homepage unreachable: Uptime Kuma already watches it; record only
        pass
    prev = read_state()
    current = checks(t, s, f, now)
    current.update(cloud_backup_check(now))
    refresh_snapshots(now)
    latest = read_latest()
    current.update(unraid_backup_check(now, latest))
    current.update(config_backup_check(now))
    current.update(restore_test_check(now))
    current.update(restore_drill_check(now))
    current.update(nightly_check(((s or {}).get('activity') or {}).get('nightly')))
    try:
        nightly_act_notify(((s or {}).get('activity') or {}).get('nightly'))
    except Exception:
        pass  # retried on the next 5-minute run
    try:
        current.update(ai_engine_checks(basalt_seen_up=prev.get('basalt-down', {}).get('seen_up', False)))
    except Exception:
        pass
    current.update(broker_check())
    try:
        current.update(dvr_check(now))
    except Exception:
        pass  # an odd recorder answer never breaks the rest of the run
    current.update(gpu_spill_check())
    try:
        current.update(decode_regression_checks(now))
    except Exception:
        pass  # broker DB unreachable: omit the key, never break the rest of the run
    try:
        current.update(cert_checks(now))
    except Exception:
        pass
    try:
        current.update(cpu_hog_checks(now))
    except Exception:
        pass  # CPU hog sampling (local /proc walk + two short SSH calls) never breaks the rest of the run
    sends, state = transitions(prev, current)
    snooze = safe('/api/maintenance')  # dashboard unreachable: not snoozed (alerts fail open)
    sends = hold_for_maintenance(sends, state, bool(isinstance(snooze, dict) and snooze.get('active') is True))
    for key, kind, title, detail, prio in sends:
        try:
            if kind == 'down':
                remember(key, title, detail, now)
            send(kind, title, detail, prio, key=key)
            log_event(('Recovered: ' if kind == 'up' else '') + title, detail, kind == 'up', now)
        except Exception:
            state[key]['alerted'] = not state[key]['alerted']  # retry next run
    STATE.parent.mkdir(parents=True, exist_ok=True)
    write_json(STATE, state)
    if '--dry-run' in argv:
        print(json.dumps({k: v[0] for k, v in checks(t, s, f, now).items()}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
