#!/usr/bin/env python3
"""Guarded guest updates for Proxmox LXCs and Unraid Docker containers.

Installed on Proxmox as /usr/local/sbin/homelab-update. The dashboard reaches it
only through a restricted SSH key whose forced command is `homelab-update ssh`,
which accepts exactly `status`, `check` and `start`.

A run snapshots each LXC before `apt-get upgrade`, updates one guest at a time,
health-checks it and stops at the first failure. Nothing is rebooted and
nothing is rolled back automatically; failures report the rollback command.
"""
import fcntl
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

STATE_DIR = Path('/var/lib/homelab-update')
STATE = STATE_DIR / 'state.json'
LOCK = Path('/run/homelab-update.lock')
WEEKLY_EXCLUDE = {'itzg-minecraft-server'}  # Ryan, 22 Oct 2026: update by hand
WATCHDOG = Path('/usr/local/bin/homelab-health-watchdog.sh')
UNRAID = 'root@192.168.0.4'
PI = 'root@192.168.0.10'  # Orange Pi Zero 2W: Pi-hole replica, Uptime Kuma, nebula-sync
PI_ID = 'pi:orangepi'
C200 = 'root@192.168.0.5'  # CTERA C200 NAS: OpenWrt 25.12, two 3 TB HDDs in a Btrfs RAID1 mirror
C200_IP = '192.168.0.5'
TEMPLATES = '/boot/config/plugins/dockerMan/templates-user'
DOCKER_SCRIPTS = '/usr/local/emhttp/plugins/dynamix.docker.manager/scripts'
UPDATE_STATUS = '/var/lib/docker/unraid-update-status.json'
QWEN_CONTAINER = 'homelab-nightly-llm'
# Lower runs first. DNS replica and the dashboard itself go last; Glances feeds
# the dashboard's disk probes, so it is the last container.
PRIORITY = {'lxc:106': 90, 'pi:orangepi': 92, 'lxc:104': 99, 'docker:Glances': 95}
SNAP_PREFIX = 'preupd_'
APT_ENV = 'DEBIAN_FRONTEND=noninteractive'
APT_UPGRADE = ('apt-get -y -o Dpkg::Options::=--force-confdef '
               '-o Dpkg::Options::=--force-confold upgrade')
LOG_KEEP = 20


def sh(args, timeout=120, check=False):
    """Run a command; return (code, combined output)."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout + r.stderr).strip()
        if check and r.returncode:
            raise RuntimeError(f'{args[0]} exited {r.returncode}: {out[-300:]}')
        return r.returncode, out
    except subprocess.TimeoutExpired:
        if check:
            raise RuntimeError(f'{args[0]} timed out after {timeout}s')
        return 124, f'timed out after {timeout}s'


def unraid(command, timeout=120, check=False):
    return sh(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', UNRAID, command],
              timeout=timeout, check=check)


def pi(command, timeout=120, check=False):
    return sh(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', PI, command], timeout=timeout, check=check)


def guest(vmid, command, timeout=120, check=False):
    return sh(['pct', 'exec', str(vmid), '--', 'sh', '-c', command], timeout=timeout, check=check)


def c200(command, timeout=12, check=False):
    """Read-only probe of the CTERA C200 (OpenWrt, key-only SSH like the Orange Pi).

    This box's BusyBox has no `timeout` applet (checked 4 Dec 2026), so the bound is the caller's: ssh gives up
    connecting after 4 s, and subprocess kills the client after `timeout` s, which `sh()` reports as 124."""
    return sh(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=4', C200, command], timeout=timeout, check=check)


# ---------- pure helpers (unit-tested) ----------

def order(items):
    return sorted(items, key=lambda i: (PRIORITY.get(i['id'], 50), i['id']))


def parse_pct_list(text):
    """Running LXCs from `pct list` output."""
    guests = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit():
            guests.append(dict(vmid=int(parts[0]), status=parts[1], name=parts[-1]))
    return guests


def parse_docker_ps(text):
    containers = []
    for line in text.splitlines():
        name, image, state = (line.split('|') + ['', '', ''])[:3]
        if name:
            containers.append(dict(name=name, image=image if ':' in image.split('/')[-1] else image + ':latest',
                                   state=state))
    return containers


def docker_pending(status, image):
    """True/False when Unraid's update check knows, None when it does not."""
    entry = status.get(image)
    if not isinstance(entry, dict) or not entry.get('remote') or not entry.get('local'):
        return None
    return entry['local'] != entry['remote']


def snapshot_name(now):
    return SNAP_PREFIX + time.strftime('%Y%m%d%H%M', time.localtime(now))


def old_snapshots(listing, keep):
    """Older pre-update snapshot names from `pct listsnapshot`, excluding `keep`."""
    names = re.findall(r'(' + SNAP_PREFIX + r'\d{12})', listing)
    return sorted(n for n in set(names) if n != keep)


# Read-only probe run inside each LXC: failed units, then every network mount.
HEALTH_SH = r"""
echo "U $(systemctl --failed --plain --no-legend 2>/dev/null | awk '{print $1}' | tr '\n' ' ')"
awk '$3 ~ /^(cifs|smb3|nfs|nfs4)$/ {print $2}' /proc/mounts | while read -r m; do
  if timeout 5 stat -t "$m" >/dev/null 2>&1; then echo "M ok $m"; else echo "M stale $m"; fi
done
awk '$1 !~ /^#/ && $3 ~ /^(cifs|smb3|nfs|nfs4)$/ {print $2}' /etc/fstab 2>/dev/null | while read -r m; do
  awk -v m="$m" '$2==m{f=1} END{exit !f}' /proc/mounts || echo "M missing $m"
done
"""


PI_EXTRA_SH = r'''
read -r _ a1 b1 c1 d1 e1 f1 g1 h1 _ < /proc/stat; sleep 1; read -r _ a2 b2 c2 d2 e2 f2 g2 h2 _ < /proc/stat
echo "C $(( ( (a2+b2+c2+f2+g2+h2) - (a1+b1+c1+f1+g1+h1) ) * 1000 / ( (a2+b2+c2+d2+e2+f2+g2+h2) - (a1+b1+c1+d1+e1+f1+g1+h1) + 1 ) ))"
echo "S $(cut -d' ' -f1-3 /proc/loadavg)|$(free -m | awk '/Mem:/{printf "%d|%d",$3,$2}')|$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null)|$(df -P / | awk 'NR==2{print $5}' | tr -d %)|$(cut -d' ' -f1 /proc/uptime)|$(. /etc/os-release; echo $PRETTY_NAME)|$(uname -r)|$(systemctl is-active pihole-FTL)|$(nproc)"
docker ps -a --format 'D {{.Names}}|{{.State}}|{{.Status}}|{{.Image}}' 2>/dev/null
'''


def parse_pi_extra(text):
    info = {'containers': []}
    for line in text.splitlines():
        if line.startswith('C ') and line[2:].strip().isdigit():
            info['cpu'] = round(int(line[2:]) / 10, 1)  # busy share over a 1 s sample, like the Proxmox/Unraid CPU %
        elif line.startswith('S '):
            f = (line[2:].split('|') + [''] * 10)[:10]
            load, used, total, temp, disk, up, osname, kernel, ftl, cpus = f
            num = lambda v, d=None: float(v) if v.replace('.', '', 1).isdigit() else d
            info.update(load=[num(x) for x in load.split()][:3], ram_used_mb=num(used), ram_total_mb=num(total),
                        ram_pct=round(100 * num(used, 0) / num(total), 1) if num(total) else None,
                        temp_c=round(num(temp) / 1000, 1) if num(temp) else None, disk_pct=num(disk),
                        uptime_s=num(up), os=osname or None, kernel=kernel or None, pihole=ftl or None, cpus=num(cpus))
        elif line.startswith('D '):
            name, state, status, image = (line[2:].split('|') + ['', '', '', ''])[:4]
            info['containers'].append(dict(name=name, state=state, status=status, image=image))
    return info


# CTERA C200: one fast read-only call. Drive temperatures come from the kernel `drivetemp` hwmon sensors, so
# nothing here runs smartctl against a disk that might be spun down (the spec verified there is no wake
# overhead). Board sensor nct7802 (temp4_input), SoC sensor d0018300.thermal (temp1_input). Values are millidegrees C.
C200_SH = r'''
echo "U $(cut -d' ' -f1 /proc/uptime)"
echo "L $(cut -d' ' -f1-3 /proc/loadavg)"
echo "R $(free -m | awk '/Mem:/{print $3"|"$2}')"
echo "D $(df -P /mnt/data | awk 'NR==2{print $5}' | tr -d %)"
for h in /sys/class/hwmon/hwmon*; do
  n=$(cat "$h/name" 2>/dev/null)
  [ -n "$n" ] || continue
  b=
  [ "$n" = drivetemp ] && b=$(basename $(readlink -f "$h/device/block"/* 2>/dev/null) 2>/dev/null | tr '\n' ' ')
  for f in "$h"/temp*_input; do
    [ -e "$f" ] || continue
    echo "H $n|$b|$(basename "$f" _input)|$(cat "$f")"
  done
done
# Drive health (4 Dec 2026, SPEC-c200-health-20261204). smartctl runs at most once an hour: its raw output is
# cached on the box in /tmp and reused while it is younger than 3600 s. `-n standby` never wakes a spun-down disk.
# Then the Btrfs mirror: per-device error counters, the device list, whether the mount is degraded, the last scrub.
# The SMART section is last on purpose: this box has no `timeout` applet, so a hung read is bounded only by the
# caller's 12 s (which costs the health fields, and the temperatures too, since a timeout keeps no output).
now=$(date +%s)
for d in sda sdb; do
  f=/tmp/c200-smart-$d.txt
  m=$(date -r "$f" +%s 2>/dev/null)
  if [ -z "$m" ] || [ $((now - m)) -ge 3600 ]; then
    smartctl -n standby -H -A /dev/$d > "$f.new" 2>&1
    rc=$?
    # smartctl's exit status is a bitmask. Bits 1 (CLI/unknown) and 2 (device could not be opened, which is also
    # what `-n standby` gives a spun-down disk) mean there is no reading at all, so the last good cache survives.
    # Every other bit is a fault - 8 = DISK FAILING, 4 = a failed read, 32/64 = the log or attribute table is
    # unreadable, 128 = internal - so a stale PASSED cache must never hide it: promote the new output whenever it
    # carries a health line, whatever the exit code (a failing drive still prints its verdict).
    if [ $((rc & 3)) -eq 0 ] && grep -qE 'self-assessment test result|SMART Health Status' "$f.new"; then
      mv -f "$f.new" "$f"
    else
      rm -f "$f.new"
    fi
  fi
  [ -f "$f" ] && grep -E 'self-assessment test result|SMART Health Status|^ *(5|9|197|198) ' "$f" | sed "s#^#S $d|#"
done
echo "V $(btrfs device stats /mnt/data 2>&1 | tr '\n' ';')"
echo "W $(btrfs filesystem show /mnt/data 2>&1 | tr '\n' ';')"
echo "X $(awk '$2=="/mnt/data"{print ($0 ~ /degraded/ ? "degraded" : "ok")}' /proc/mounts | head -1)"
echo "Y $(btrfs scrub status /mnt/data 2>&1 | tr '\n' ';')"
'''

C200_DRIVES = ('sda', 'sdb')      # the two bays, in probe order
C200_BOARD_CHIP = 'nct7802'       # board sensor
C200_BOARD_FIELD = 'temp4'        # the one input wired to the board thermistor
C200_SOC_CHIP = 'thermal'         # d0018300.thermal
C200_SOC_FIELD = 'temp1'
C200_SMART_ATTRS = {'5': 'reallocated', '9': 'hours', '197': 'pending', '198': 'uncorrectable'}
C200_REALLOC_BASELINE = 0         # measured live 4 Dec 2026: sda 0, sdb 0. Anything above it is a warning.
C200_BTRFS_COUNTERS = ('write_io_errs', 'read_io_errs', 'flush_io_errs', 'corruption_errs', 'generation_errs')
C200_SCRUB_TIME = '%a %b %d %H:%M:%S %Y'   # btrfs-progs prints ctime(): "Fri Dec  4 02:30:12 2026"


def c200_verdict(drive, baseline=C200_REALLOC_BASELINE):
    """One C200 drive's health for the dashboard badge: SMART's own verdict first, then the counters that matter.

    A counter that could not be read does not lower the verdict (SMART's own health already weighs its thresholds),
    but a drive with no SMART reading at all is Unknown, never Healthy. homelab_alerts applies the same rule."""
    if drive.get('smart_ok') is None:
        return 'unknown'
    if drive['smart_ok'] is False:
        return 'failing'
    if ((drive.get('pending') or 0) > 0 or (drive.get('uncorrectable') or 0) > 0
            or (drive.get('reallocated') or 0) > baseline):
        return 'warning'
    return 'healthy'


def parse_c200(text):
    """C200 probe output -> fleet['c200'] fields. A sensor that is missing or unreadable stays None."""
    info = dict(uptime_s=None, load=None, ram_pct=None, disk_pct=None, sda_temp_c=None, sdb_temp_c=None,
                max_hdd_temp_c=None, board_temp_c=None, soc_temp_c=None,
                drives={name: dict(smart_ok=None, reallocated=None, pending=None, uncorrectable=None, hours=None,
                                   btrfs_errors=None, verdict='unknown') for name in C200_DRIVES},
                mirror=dict(devices=None, missing=None, degraded=None), scrub=dict(last_at=None, status=None,
                                                                                   errors=None))
    dev_stats = {}
    num = lambda v: float(v) if str(v).strip().replace('.', '', 1).replace('-', '', 1).isdigit() else None
    drives, chips = [], {}
    for line in text.splitlines():
        kind, _, rest = line.partition(' ')
        if kind == 'U':
            info['uptime_s'] = num(rest)
        elif kind == 'L':
            load = [num(x) for x in rest.split()[:3]]
            info['load'] = load if any(v is not None for v in load) else None
        elif kind == 'R':
            used, total = (rest.split('|') + ['', ''])[:2]
            used, total = num(used), num(total)
            if used is not None and total:
                info['ram_pct'] = round(100 * used / total, 1)
        elif kind == 'D':
            info['disk_pct'] = num(rest.rstrip('%'))
        elif kind == 'H':
            name, block, field, value = (rest.split('|') + ['', '', '', ''])[:4]
            temp = num(value)
            # Plausible millidegrees C only: a bogus or uninitialised sensor must not become a reading.
            if temp is None or not -20000 <= temp <= 150000:
                continue
            temp = round(temp / 1000, 1)
            if name == 'drivetemp':
                drives.append(((block.split() or [''])[0], temp))
            else:
                chips.setdefault(name, {})[field] = temp
        elif kind == 'S':   # cached smartctl output: the health line and the four attributes we watch
            device, _, rest = rest.partition('|')
            drive = info['drives'].get(device)
            fields = rest.split()
            if drive is None or not fields:
                continue
            if 'self-assessment' in rest or rest.startswith('SMART Health Status'):
                word = fields[-1].rstrip('!').upper()
                drive['smart_ok'] = True if word in ('PASSED', 'OK') else False if word else None
            elif fields[0] in C200_SMART_ATTRS and len(fields) > 9:   # RAW_VALUE is the table's tenth column
                raw = fields[9]
                drive[C200_SMART_ATTRS[fields[0]]] = int(raw) if raw.isdigit() else None
        elif kind == 'V':   # btrfs device stats, one ";"-separated line per counter
            for chunk in rest.split(';'):
                found = re.match(r'\s*\[/dev/(\w+)\]\.(\w+)\s+(-?\d+)', chunk)
                if found and found.group(2) in C200_BTRFS_COUNTERS:
                    dev_stats.setdefault(found.group(1), {})[found.group(2)] = int(found.group(3))
        elif kind == 'W':   # btrfs filesystem show: the device count, and whether any device is missing
            found = re.search(r'Total devices (\d+)', rest)
            if found:
                info['mirror']['devices'] = int(found.group(1))
                info['mirror']['missing'] = 'missing' in rest.lower()
        elif kind == 'X' and rest.strip() in ('degraded', 'ok'):
            info['mirror']['degraded'] = rest.strip() == 'degraded'
        elif kind == 'Y':   # btrfs scrub status, one ";"-separated line per field
            for line in rest.split(';'):
                key, _, value = line.strip().partition(':')
                key, value = key.strip().lower(), value.strip()
                if not value:
                    continue
                if key.startswith('scrub started'):
                    try:
                        info['scrub']['last_at'] = int(time.mktime(time.strptime(' '.join(value.split()), C200_SCRUB_TIME)))
                    except ValueError:
                        pass
                elif key == 'status':
                    info['scrub']['status'] = value.lower()
                elif key.startswith('error summary'):
                    info['scrub']['errors'] = sum(int(n) for n in re.findall(r'\d+', value))
    for index, (device, temp) in enumerate(drives[:len(C200_DRIVES)]):
        # The device symlink usually names the disk; when it is empty, keep the probe order (sda, then sdb).
        name = device if device in C200_DRIVES else C200_DRIVES[index]
        info[name + '_temp_c'] = temp
    hdds = [info[k] for k in ('sda_temp_c', 'sdb_temp_c') if info[k] is not None]
    info['max_hdd_temp_c'] = max(hdds) if hdds else None
    for key, chip, field in (('board_temp_c', C200_BOARD_CHIP, C200_BOARD_FIELD),
                             ('soc_temp_c', C200_SOC_CHIP, C200_SOC_FIELD)):
        readings = next((temps for name, temps in chips.items() if chip in name), None) or {}
        # The named input first; if a kernel numbers it differently, the chip's hottest reading is still this device.
        info[key] = readings.get(field, max(readings.values(), default=None))
    for device, counters in dev_stats.items():
        drive = info['drives'].get(device)
        # Only the full set of five counters is a reading: a partial list must not look like a clean report.
        if drive is not None and len(counters) == len(C200_BTRFS_COUNTERS):
            drive['btrfs_errors'] = sum(counters.values())
    for drive in info['drives'].values():
        drive['verdict'] = c200_verdict(drive)
    return info


def parse_guest_health(text):
    units, mounts = None, []
    for line in text.splitlines():
        if line == 'U' or line.startswith('U '):  # bare 'U' when output stripping removed the space
            units = line[2:].split()
        elif line.startswith('M '):
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[1] in ('ok', 'stale', 'missing'):
                mounts.append(dict(path=parts[2], state=parts[1]))
    return dict(failed_units=units, mounts=mounts)


def update_summary(state):
    job = state.get('job') or {}
    items = state.get('items') or []
    return dict(checked_at=state.get('checked_at'),
                job={k: job.get(k) for k in ('kind', 'status', 'finished_at', 'error')} if job else None,
                pending=[dict(name=i['name'], kind=i['kind'], detail=i.get('detail')) for i in items if i.get('state') == 'pending'],
                failed=[dict(name=i['name'], kind=i['kind'], detail=i.get('detail'), rollback=i.get('rollback')) for i in items if i.get('state') == 'failed'],
                outdated=[dict(name=i['name'], kind=i['kind'], detail=i.get('detail')) for i in items if i.get('state') == 'outdated'],
                manual=[dict(name=i['name'], detail=i.get('detail')) for i in items if i.get('state') in ('skipped', 'unknown') and 'hand' in (i.get('detail') or '')])


def blank_state():
    return dict(job=None, items=[], checked_at=None)


# ---------- state ----------

def read_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return blank_state()


def write_state(state):
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(state))
    os.replace(tmp, STATE)


class Run:
    def __init__(self, kind):
        self.state = read_state()
        self.state['job'] = dict(kind=kind, status='running', started_at=int(time.time()),
                                 finished_at=None, error=None)
        stamp = time.strftime('%Y%m%dT%H%M%S')
        (STATE_DIR / 'logs').mkdir(mode=0o700, parents=True, exist_ok=True)
        self.log_path = STATE_DIR / 'logs' / f'{stamp}-{kind}.log'
        self.state['job']['log'] = str(self.log_path)
        self.save()

    def save(self):
        write_state(self.state)

    def log(self, text):
        with open(self.log_path, 'a') as f:
            f.write(f'[{time.strftime("%H:%M:%S")}] {text}\n')

    def finish(self, status, error=None):
        self.state['job'].update(status=status, error=error, finished_at=int(time.time()))
        self.save()
        logs = sorted((STATE_DIR / 'logs').glob('*.log'))
        for old in logs[:-LOG_KEEP]:
            old.unlink(missing_ok=True)


# ---------- inventory and checks ----------

def inventory():
    items = []
    _, text = sh(['pct', 'list'], check=True)
    for g in parse_pct_list(text):
        conf = Path(f'/etc/pve/lxc/{g["vmid"]}.conf').read_text()
        if re.search(r'^template:\s*1', conf, re.M):
            continue
        item = dict(id=f'lxc:{g["vmid"]}', vmid=g['vmid'], name=g['name'], kind='LXC',
                    state='skipped' if g['status'] != 'running' else 'unknown',
                    detail='Stopped' if g['status'] != 'running' else '', pending=None)
        items.append(item)
    if pi('true', timeout=15)[0] == 0:
        items.append(dict(id=PI_ID, name='orangepi', kind='Pi', state='unknown', detail='', pending=None))
    else:
        items.append(dict(id=PI_ID, name='orangepi', kind='Pi', state='skipped', detail='Unreachable', pending=None))
    code, text = unraid("docker ps -a --format '{{.Names}}|{{.Image}}|{{.State}}'", check=True)
    _, templates = unraid(f'ls {TEMPLATES}')
    for c in parse_docker_ps(text):
        item = dict(id=f'docker:{c["name"]}', name=c['name'], image=c['image'], kind='Docker',
                    state='unknown', detail='', pending=None)
        if c['state'] != 'running':
            item.update(state='skipped', detail='Stopped')
        elif f'my-{c["name"]}.xml' not in templates.split():
            item.update(state='skipped', detail='No Unraid template; update it by hand')
        items.append(item)
    return order(items)


def check_lxc(item):
    code, out = guest(item['vmid'], f'{APT_ENV} apt-get update -qq >/dev/null 2>&1 || echo APTFAIL; '
                                    'apt-get -s upgrade 2>/dev/null | grep -c "^Inst" || true', timeout=300)
    count = out.strip().splitlines()[-1] if out.strip() else ''
    if code or 'APTFAIL' in out or not count.isdigit():
        item.update(state='unknown', detail='Check failed', pending=None)
    else:
        item.update(pending=int(count), state='pending' if int(count) else 'current',
                    detail=f'{count} package{"s" if count != "1" else ""}' if int(count) else 'Up to date')


def check_pi(item):
    code, out = pi(f'{APT_ENV} apt-get update -qq >/dev/null 2>&1 || echo APTFAIL; '
                   'apt-get -s upgrade 2>/dev/null | grep -c "^Inst" || true', timeout=300)
    count = out.strip().splitlines()[-1] if out.strip() else ''
    if code or 'APTFAIL' in out or not count.isdigit():
        item.update(state='unknown', detail='Check failed', pending=None)
        return
    n = int(count)
    # nebula-sync follows :latest via compose and is refreshed on every Pi update; Uptime Kuma is pinned (manual).
    item.update(pending=n, state='pending' if n else 'current',
                detail=(f'{n} package{"s" if n != 1 else ""}' if n else 'Up to date') + ' · Uptime Kuma pinned (update by hand)')


def check_docker(items):
    unraid(f'php {DOCKER_SCRIPTS}/dockerupdate check nonotify', timeout=600)
    code, raw = unraid(f'cat {UPDATE_STATUS}')
    try:
        status = json.loads(raw) if code == 0 else {}
    except ValueError:
        status = {}
    for item in items:
        if item['kind'] != 'Docker' or item['state'] == 'skipped':
            continue
        pending = docker_pending(status, item['image'])
        if pending is None:
            item.update(state='unknown', detail='Unraid does not track this image; update it by hand', pending=None)
        else:
            item.update(pending=int(pending), state='pending' if pending else 'current',
                        detail='New image available' if pending else 'Up to date')


# ---------- app & host version checks (detection only) ----------
# The guest checks above cover apt packages and Unraid images. These cover the app layer the
# guest checks cannot see: native binaries, compose stacks and the Proxmox host itself. They are
# detection only — an item here is never `pending`, so run_update will not queue it and the nav
# badge will not count it. An app or host update is by hand (a *arr major jump, a compose pull,
# an apt upgrade on the hypervisor); the check only reports drift so a stale service stops being
# called "up to date". Adding an app is one line here plus a probe that reads its version safely.
# (The *arr stack is deliberately absent: their binaries have no read-only `-version` flag —
# running one starts a second instance — so there is no safe probe for the installed version.
# Prowlarr and Radarr do publish `releases/latest`, but with nothing installed to compare the row
# could say only "unknown"; reading their version safely needs the stored API key. They stay manual.)
APP_CHECKS = [
    dict(id='app:memos', name='Memos', where='lxc:113', repo='usememos/memos',
         cmd='/usr/local/bin/memos --version', pattern=r'([0-9]+(?:\.[0-9]+)+)'),
    dict(id='app:open-webui', name='Open WebUI', where='lxc:112', repo='open-webui/open-webui',
         cmd="docker inspect -f '{{.Config.Image}}' open-webui", pattern=r':([A-Za-z0-9._-]+)$'),
    dict(id='app:jellyfin', name='Jellyfin', where='unraid', repo='jellyfin/jellyfin',
         cmd='curl -s --max-time 10 http://192.168.0.17:8096/System/Info/Public', pattern=r'"Version":\s*"([^"]+)"'),
    dict(id='app:audiobookshelf', name='Audiobookshelf', where='unraid', repo='advplyr/audiobookshelf',
         cmd='curl -s --max-time 10 http://localhost:13378/status', pattern=r'"serverVersion":\s*"([^"]+)"'),
]

# Docker containers that live inside an LXC but that Docker Hub versions by a floating `latest` tag.
# The local tag goes stale the moment it is pulled once and never re-pulled, so a version or tag
# probe cannot see the drift — this is how openspeedtest sat on a Jan-2024 image while "latest"
# moved on. Compare the running container's image RepoDigest to Docker Hub's current `latest`
# digest instead. Detection only — never `pending`; the update is by hand (pull + recreate).
DOCKERLXC_CHECKS = [
    dict(id='app:openspeedtest', name='OpenSpeedTest', vmid=102, container='openspeedtest',
         hub='openspeedtest/latest'),
]


def parse_version(text):
    """Numeric core of a version string as a tuple of ints, or None. 'v2.38.0' -> (2, 38, 0)."""
    if not text:
        return None
    nums = re.findall(r'\d+', str(text))
    return tuple(int(n) for n in nums) if nums else None


def version_state(installed, latest):
    """'outdated' when installed sorts below latest, else 'current'; 'unknown' if either is unreadable.
    Tuples are zero-padded so Jellyfin's '12.4.0' equals its release tag 'v12.4'."""
    a, b = parse_version(installed), parse_version(latest)
    if a is None or b is None:
        return 'unknown'
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    return 'outdated' if a < b else 'current'


def github_latest(repo):
    """Latest GitHub release tag for 'owner/repo', or None. The JSON is pretty-printed, so parse it — do not grep."""
    url = f'https://api.github.com/repos/{repo}/releases/latest'
    code, out = sh(['curl', '-s', '--max-time', '12', '-H', 'Accept: application/vnd.github+json', url], timeout=20)
    if code != 0 or not out.strip():
        return None
    try:
        tag = json.loads(out).get('tag_name')
    except ValueError:
        return None
    return tag.strip() if isinstance(tag, str) and tag else None


def _run_where(where, cmd, timeout=30):
    if where.startswith('lxc:'):
        return guest(int(where.split(':', 1)[1]), cmd, timeout=timeout)
    if where == 'unraid':
        return unraid(cmd, timeout=timeout)
    if where == 'pi':
        return pi(cmd, timeout=timeout)
    return 1, ''


def check_app(app):
    """One app-layer item. Reads the installed version with a safe probe, compares it to GitHub's latest tag.
    A token that is not a version — a bare `latest` tag, or a sha256 digest — must not read as "up to date"."""
    code, out = _run_where(app['where'], app['cmd'])
    raw = None
    if code == 0:
        match = re.search(app['pattern'], out.strip())
        if match:
            raw = match.group(1).strip()
    comparable = (raw is not None and parse_version(raw) is not None
                  and not re.fullmatch(r'[0-9a-fA-F]{40,}', raw))
    latest = github_latest(app['repo'])
    if raw is None:
        state, detail = 'unknown', 'Version check failed'
    elif not comparable:
        state, detail = 'unknown', f'{raw} · not a version tag'
    elif latest is None:
        state, detail = 'unknown', f'{raw} · newest version unknown'
    elif version_state(raw, latest) == 'outdated':
        state, detail = 'outdated', f'{raw} → {latest}'
    else:
        state, detail = 'current', raw
    return dict(id=app['id'], name=app['name'], kind='App', state=state, detail=detail, pending=None)


def running_image_digest(repo_digests_json, repo):
    """The running image's manifest digest ('sha256:<hex>') for `repo`, picked out of
    `docker image inspect -f '{{json .RepoDigests}}'` output like ["openspeedtest/latest@sha256:…"];
    None when that image carries no digest for the repo (built locally, or pulled by digest only)."""
    try:
        digests = json.loads(repo_digests_json)
    except (ValueError, TypeError):
        return None
    at = repo + '@'
    for d in digests:
        if isinstance(d, str) and d.startswith(at):
            return d[len(at):]
    return None


def dockerhub_latest_digest(repo):
    """Docker Hub's current `latest` tag digest ('sha256:<hex>') for 'owner/name', or None."""
    code, out = sh(['curl', '-s', '--max-time', '12',
                    f'https://hub.docker.com/v2/repositories/{repo}/tags/latest'], timeout=20)
    if code != 0 or not out.strip():
        return None
    try:
        digest = json.loads(out).get('digest')
    except (ValueError, TypeError):
        return None
    return digest if isinstance(digest, str) and digest else None


def dockerlxc_verdict(running, hub):
    """(state, detail) for a Docker-in-LXC image: running digest vs Docker Hub `latest`. Detection
    only — 'unknown' when either side is unreadable, never a green 'current' on a failed probe."""
    if running is None:
        return 'unknown', 'Version check failed'
    if hub is None:
        return 'unknown', 'Docker Hub latest unknown'
    if running == hub:
        return 'current', 'Up to date · matches Docker Hub latest'
    return 'outdated', 'Newer image on Docker Hub · update by hand (pull + recreate)'


def check_dockerlxc_image(cfg):
    """One Docker-in-LXC image item: the running container's image digest vs Docker Hub `latest`.
    Two reads — the container's image ID, then that image's RepoDigests — because a stale container
    runs an image the floating tag has already moved past. Detection only; never `pending`."""
    vmid, name, repo = cfg['vmid'], cfg['container'], cfg['hub']
    code, img_id = guest(vmid, f"docker inspect -f '{{{{.Image}}}}' {shlex.quote(name)}", timeout=30)
    running = None
    if code == 0 and img_id.strip():
        code2, digests = guest(vmid,
                               f"docker image inspect -f '{{{{json .RepoDigests}}}}' {shlex.quote(img_id.strip())}",
                               timeout=30)
        if code2 == 0:
            running = running_image_digest(digests, repo)
    state, detail = dockerlxc_verdict(running, dockerhub_latest_digest(repo))
    return dict(id=cfg['id'], name=cfg['name'], kind='App', state=state, detail=detail, pending=None)


def check_proxmox_host():
    """(state, detail) for the hypervisor itself: its PVE version and any apt upgrade waiting.
    Uses the package index apt-daily already keeps; it does not run `apt-get update` on the host."""
    code, out = sh(['pveversion'], timeout=20)
    pve = 'unknown'
    if code == 0:
        match = re.search(r'pve-manager/([0-9.]+)', out)
        if match:
            pve = match.group(1)
    code2, up = sh(['apt', 'list', '--upgradable'], timeout=60)
    pkgs = [line.split('/', 1)[0].strip() for line in (up or '').splitlines() if 'upgradable' in line] if code2 == 0 else []
    if code2 != 0:
        # A failed or timed-out apt index is unknown, never a green "up to date".
        return 'unknown', (f'PVE {pve} · apt check failed' if pve != 'unknown' else 'Check failed')
    if pkgs:
        names = ', '.join(pkgs[:3]) + ('…' if len(pkgs) > 3 else '')
        return 'outdated', f'PVE {pve} · {len(pkgs)} update{"s" if len(pkgs) != 1 else ""}: {names}'
    return 'current', f'PVE {pve} · up to date'


def check_versions(run):
    """Detection-only items for the Proxmox host, the app layer and Docker-in-LXC images. Never
    `pending` (see APP_CHECKS and DOCKERLXC_CHECKS)."""
    items = []
    state, detail = check_proxmox_host()
    items.append(dict(id='host:proxmox', name='Proxmox host', kind='Host', state=state, detail=detail, pending=None))
    run.log(f'host:proxmox: {detail}')
    for app in APP_CHECKS:
        try:
            item = check_app(app)
        except Exception as exc:  # a broken probe must not sink the whole check
            item = dict(id=app['id'], name=app['name'], kind='App', state='unknown',
                        detail=f'Check failed: {exc}'[:200], pending=None)
        items.append(item)
        run.log(f'{item["id"]}: {item["detail"]}')
    for cfg in DOCKERLXC_CHECKS:
        try:
            item = check_dockerlxc_image(cfg)
        except Exception as exc:  # a broken probe must not sink the whole check
            item = dict(id=cfg['id'], name=cfg['name'], kind='App', state='unknown',
                        detail=f'Check failed: {exc}'[:200], pending=None)
        items.append(item)
        run.log(f'{item["id"]}: {item["detail"]}')
    return items


def run_check(run):
    items = inventory()
    run.state['items'] = items
    run.save()
    for item in items:
        if item['kind'] in ('LXC', 'Pi') and item['state'] != 'skipped':
            item['state'] = 'checking'
            run.save()
            (check_pi if item['kind'] == 'Pi' else check_lxc)(item)
            run.log(f'{item["id"]}: {item["detail"]}')
            run.save()
    check_docker(items)
    # Detection-only app/host versions last; they never become `pending`, so run_update skips them.
    for item in check_versions(run):
        run.state['items'].append(item)
        run.save()
    run.state['checked_at'] = int(time.time())
    run.save()


# ---------- gates ----------

def busy_reasons():
    reasons = []
    if sh(['pgrep', '-x', 'vzdump'])[0] == 0:
        reasons.append('a Proxmox backup is running')
    code, out = unraid("grep -E '^mdResyncPos=' /proc/mdstat; pgrep -f '[/]usr/local/sbin/mover' >/dev/null && echo mover; "
                       f"docker inspect -f '{{{{.State.Running}}}}' {QWEN_CONTAINER} 2>/dev/null")
    if code == 255:
        reasons.append('Unraid is unreachable')
    else:
        pos = re.search(r'mdResyncPos=(\d+)', out)
        if pos and int(pos.group(1)) > 0:
            reasons.append('an Unraid parity operation is running')
        if 'mover' in out.split():
            reasons.append('the Unraid mover is running')
        if 'true' in out.split():
            reasons.append('Qwen is running')
    return reasons


# ---------- updates ----------

def failed_units(vmid):
    code, out = guest(vmid, 'systemctl --failed --plain --no-legend 2>/dev/null | wc -l')
    return int(out.split()[-1]) if code == 0 and out.split() and out.split()[-1].isdigit() else None


def has_bind_mount(vmid):
    """True when a mount point is a host path (bind mount): `pct snapshot` is unavailable then."""
    _, conf = sh(['pct', 'config', str(vmid)])
    return any(re.match(r'mp\d+: /', line) for line in conf.splitlines())


def update_lxc(run, item):
    vmid = item['vmid']
    before = failed_units(vmid)
    snap = snapshot_name(time.time())
    if has_bind_mount(vmid):
        # PVE refuses `pct snapshot` when any mount point is a host bind mount (LXC 116's /mnt/share, 21 Nov 2026);
        # vzdump snapshot mode only checks backed-up volumes and leaves bind mounts out, so back up instead.
        item.update(state='snapshot', detail='Backing up (bind mount: no snapshot)')
        run.save()
        sh(['vzdump', str(vmid), '--mode', 'snapshot', '--storage', 'unraid', '--compress', 'zstd',
            '--notes-template', 'homelab-update pre-update {{guestname}}'], timeout=3600, check=True)
        run.log(f'{item["id"]}: vzdump backup to unraid (bind mount, no snapshot)')
        snap = None
    else:
        item.update(state='snapshot', detail='Taking snapshot')
        run.save()
        sh(['pct', 'snapshot', str(vmid), snap, '--description', 'homelab-update pre-update'], timeout=300, check=True)
        item['snapshot'] = snap
        run.log(f'{item["id"]}: snapshot {snap}')
    item.update(state='updating', detail=f'Upgrading {item.get("pending") or ""} packages'.replace('  ', ' '))
    run.save()
    code, out = guest(vmid, f'{APT_ENV} apt-get update -qq && {APT_ENV} {APT_UPGRADE}', timeout=1800)
    run.log(f'{item["id"]}: apt exit {code}\n{out[-6000:]}')
    if code:
        raise RuntimeError(f'apt-get upgrade exited {code}')
    item.update(state='verifying', detail='Checking services')
    run.save()
    _, status = sh(['pct', 'status', str(vmid)])
    after = failed_units(vmid)
    if 'running' not in status:
        raise RuntimeError('container is not running after upgrade')
    if after is None or (before is not None and after > before):
        raise RuntimeError(f'failed services went from {before} to {after}')
    reboot = guest(vmid, 'test -f /var/run/reboot-required')[0] == 0
    _, listing = sh(['pct', 'listsnapshot', str(vmid)]) if snap else (0, '')
    for old in old_snapshots(listing, snap):
        sh(['pct', 'delsnapshot', str(vmid), old], timeout=300)
        run.log(f'{item["id"]}: removed older snapshot {old}')
    item.update(state='done', pending=0, reboot_required=reboot,
                detail='Updated' + (' · reboot needed' if reboot else ''))


def rollback_names(name):
    slug = re.sub(r'[^a-z0-9_.-]', '-', name.lower())
    return f'homelab-rollback-{slug}', f'homelab-rollback/{slug}:pre-update'


def pi_failed_units():
    code, out = pi('systemctl --failed --plain --no-legend 2>/dev/null | wc -l')
    return int(out.split()[-1]) if code == 0 and out.split() and out.split()[-1].isdigit() else None


def update_pi(run, item):
    # The Pi is the DNS replica: never update it while the primary Pi-hole is down.
    if sh(['dig', '+time=3', '+tries=2', '+short', '@192.168.0.11', 'google.com'], timeout=20)[0] != 0:
        raise RuntimeError('primary Pi-hole (.11) is not answering DNS; not touching the replica')
    before = pi_failed_units()
    stamp = time.strftime('%Y%m%d%H%M')
    item.update(state='snapshot', detail='Backing up Uptime Kuma data')
    run.save()
    pi(f'tar -czf /opt/uptime-kuma-backup-{stamp}.tgz -C /opt uptime-kuma && ls -1t /opt/uptime-kuma-backup-*.tgz | tail -n +4 | xargs -r rm -f', timeout=120, check=True)
    item['snapshot'] = f'/opt/uptime-kuma-backup-{stamp}.tgz'
    item.update(state='updating', detail='Upgrading packages and nebula-sync')
    run.save()
    code, out = pi(f'{APT_ENV} apt-get update -qq && {APT_ENV} {APT_UPGRADE} && cd /opt/nebula-sync && docker compose pull -q && docker compose up -d', timeout=1800)
    run.log(f'{item["id"]}: exit {code}\n{out[-6000:]}')
    if code:
        raise RuntimeError(f'upgrade exited {code}')
    item.update(state='verifying', detail='Checking DNS and containers')
    run.save()
    time.sleep(5)
    if pi('dig +time=3 +tries=2 +short @127.0.0.1 google.com | grep -q .')[0] != 0:
        raise RuntimeError('Pi-hole on the Pi is not answering DNS after the upgrade')
    _, states = pi("docker ps -a --format '{{.Names}} {{.State}}'")
    stopped = [l.split()[0] for l in states.splitlines() if l.split() and l.split()[-1] != 'running']
    if stopped:
        raise RuntimeError('containers not running: ' + ', '.join(stopped))
    after = pi_failed_units()
    if after is None or (before is not None and after > before):
        raise RuntimeError(f'failed services went from {before} to {after}')
    reboot = pi('test -f /var/run/reboot-required')[0] == 0
    item.update(state='done', pending=0, reboot_required=reboot, detail='Updated' + (' · reboot needed' if reboot else ''))


def update_docker(run, item):
    name = shlex.quote(item['name'])
    _, old = unraid(f"docker inspect -f '{{{{.Image}}}}' {name}", check=True)
    old = old.strip()
    _, tag = rollback_names(item['name'])
    unraid(f'docker tag {shlex.quote(old)} {shlex.quote(tag)}', check=True)
    # update_container records the image ID *before* its own pull and deletes that ID afterwards
    # (forced, so tags and stopped containers don't protect it). Pulling first makes its "old" ID the
    # new image, so nothing is deleted and the previous image survives under the rollback tag.
    code, out = unraid(f'docker pull {shlex.quote(item["image"])}', timeout=1800)
    if code:
        raise RuntimeError('docker pull failed: ' + out[-200:])
    item.update(state='updating', detail='Pulling and recreating', rollback_image=tag)
    run.save()
    # update_container is what the Unraid Update button runs: pull, then recreate from the template.
    code, out = unraid(f'{DOCKER_SCRIPTS}/update_container {name}', timeout=1800)
    run.log(f'{item["id"]}: update_container exit {code}\n{re.sub(r"<[^>]+>", " ", out)[-4000:]}')
    if unraid(f'docker image inspect {shlex.quote(tag)} >/dev/null')[0]:
        run.log(f'{item["id"]}: rollback image {tag} missing after update')
        tag = None
    item.update(state='verifying', detail='Waiting for container')
    run.save()
    deadline = time.time() + 180
    while True:
        _, info = unraid(f"docker inspect -f '{{{{.State.Running}}}}|{{{{if .State.Health}}}}{{{{.State.Health.Status}}}}{{{{end}}}}|{{{{.Image}}}}' {name}")
        running, health, image = (info.strip().split('|') + ['', '', ''])[:3]
        if running == 'true' and health in ('', 'healthy'):
            break
        if health == 'unhealthy' or time.time() > deadline:
            raise RuntimeError(f'container not healthy (running={running or "?"}, health={health or "none"})')
        time.sleep(5)
    if not image or image == old:
        raise RuntimeError('image did not change; the pull may have failed')
    item.update(state='done', pending=0, detail='Updated · previous image kept' if tag else 'Updated · previous image NOT kept', rollback_image=tag)


def run_update(run, weekly=False):
    reasons = busy_reasons()
    if reasons:
        raise Refused('Not started: ' + '; '.join(reasons) + '.')
    run_check(run)
    if weekly:
        for i in run.state['items']:
            if i['name'] in WEEKLY_EXCLUDE and i['state'] == 'pending':
                i.update(state='skipped', detail='Excluded from automatic updates; update by hand')
        run.save()
    items = run.state['items']
    queue = [i for i in items if i['state'] == 'pending']
    for i in queue:
        i['state'] = 'queued'
    run.save()
    for n, item in enumerate(queue):
        reasons = busy_reasons()
        if reasons:
            raise Refused('Paused before ' + item['name'] + ': ' + '; '.join(reasons) + '.')
        try:
            {'LXC': update_lxc, 'Pi': update_pi}.get(item['kind'], update_docker)(run, item)
            run.log(f'{item["id"]}: {item["detail"]}')
        except Exception as exc:
            hint = (f'Kuma data backed up at {item["snapshot"]} on the Pi' if item.get('kind') == 'Pi' and item.get('snapshot')
                    else f'Roll back: pct rollback {item["vmid"]} {item["snapshot"]}' if item.get('snapshot')
                    else (f'Previous image kept as {item["rollback_image"]}. Roll back: Unraid → Docker → '
                          f'{item["name"]} → Edit → Repository = {item["rollback_image"]} → Apply')
                    if item.get('rollback_image') else '')
            item.update(state='failed', detail=str(exc)[:300], rollback=hint)
            for rest in queue[n + 1:]:
                rest.update(state='not started', detail='Stopped after a failure')
            run.save()
            raise
        run.save()


def cloud_backup_busy():
    try:
        with open('/run/homelab-cloud-backup.lock', 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
    except OSError:
        return True


def ntfy(title, body, priority=2):
    m = re.search(r'^TOPIC="([^"]+)"', WATCHDOG.read_text(), re.M)
    if not m:
        return
    import urllib.request
    req = urllib.request.Request('https://ntfy.sh/' + m.group(1), data=body.encode(), method='POST',
                                 headers={'Title': title, 'Priority': str(priority), 'Tags': 'arrows_counterclockwise'})
    urllib.request.urlopen(req, timeout=15).read()


def weekly_summary(state):
    items = state.get('items') or []
    done = [i['name'] for i in items if i.get('state') == 'done']
    failed = [i['name'] for i in items if i.get('state') == 'failed']
    excluded = [i['name'] for i in items if 'Excluded from automatic' in (i.get('detail') or '')]
    lines = [f"Updated: {', '.join(done) if done else 'nothing needed updating'}"]
    if failed:
        lines.append(f"Failed: {', '.join(failed)} (alert sent separately; later items were not started)")
    if excluded:
        lines.append(f"Left for you: {', '.join(excluded)}")
    if Path('/var/run/reboot-required').exists():
        lines.append('Proxmox has a pending reboot for a new kernel (not rebooted automatically).')
    return ('Weekly updates done' if not failed else 'Weekly updates stopped after a failure'), '\n'.join(lines)


def run_weekly():
    if cloud_backup_busy():
        ntfy('Weekly updates skipped', 'The cloud backup or restore test was running. Next try: next Saturday.')
        return
    reasons = busy_reasons()
    if reasons:
        ntfy('Weekly updates skipped', 'Not started: ' + '; '.join(reasons) + '.')
        return
    with open(LOCK, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            ntfy('Weekly updates skipped', 'An update job was already running.')
            return
        run = Run('update')
        try:
            run_update(run, weekly=True)
            run.finish('complete')
        except Refused as exc:
            run.finish('refused', str(exc))
        except Exception as exc:
            run.log(f'error: {exc}')
            run.finish('failed', str(exc)[:300])
    title, body = weekly_summary(read_state())
    ntfy(title, body)


class Refused(Exception):
    pass


# ---------- entry points ----------

def spawn(kind):
    state = read_state()
    if state.get('job') and state['job'].get('status') == 'running' and locked():
        return dict(ok=False, error='An update job is already running.')
    unit = f'homelab-update-{kind}-{int(time.time())}'
    code, out = sh(['systemd-run', '--unit', unit, '--collect', '--quiet',
                    '/usr/local/sbin/homelab-update', f'run-{kind}'])
    return dict(ok=code == 0, error=None if code == 0 else 'Could not start the job.')


def locked():
    try:
        with open(LOCK, 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
    except OSError:
        return True


def run_job(kind):
    with open(LOCK, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        run = Run(kind)
        try:
            (run_check if kind == 'check' else run_update)(run)
            run.finish('complete')
        except Refused as exc:
            run.finish('refused', str(exc))
        except Exception as exc:
            run.log(f'error: {exc}')
            run.finish('failed', str(exc)[:300])


def backup_progress(state):
    """Percent, bytes and ETA for the running upload: restic's own JSON status when available,
    otherwise bytes read by the restic process against the size of its sources (first runs only)."""
    try:
        j = json.loads((state / 'progress.json').read_text())
        if time.time() - (state / 'progress.json').stat().st_mtime < 120:
            phase = (state / 'phase').read_text().strip() if (state / 'phase').exists() else None
            return dict(source='restic', phase=phase, percent=round(100 * (j.get('percent_done') or 0), 1),
                        bytes_done=j.get('bytes_done'), bytes_total=j.get('total_bytes'), eta_s=j.get('seconds_remaining'))
    except (OSError, ValueError):
        pass
    code, pid = sh(['pgrep', '-f', '^restic backup'], timeout=5)
    if code or not pid.split():
        return None
    pid = pid.split()[0]
    try:
        args = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    except OSError:
        return None
    tag = args[args.index(b'--tag') + 1].decode() if b'--tag' in args else None
    sources = [a.decode() for a in args if a.startswith(b'/mnt/')]
    if not sources:
        return dict(source='estimate', phase=tag)
    # Total = size of what is being backed up (cached 6 h); done = bytes already stored on Drive (sampled every 3 min).
    cache = state / f'total-{tag}.json'
    try:
        total = json.loads(cache.read_text())
        if total.get('sources') != sources or time.time() - total['at'] > 6 * 3600:
            raise ValueError
    except (OSError, ValueError, KeyError):
        code, out = sh(['timeout', '120', 'du', '-sbc', *sources], timeout=130)
        last = out.strip().splitlines()[-1].split() if out.strip() else []
        if not last or not last[0].isdigit():
            return dict(source='estimate', phase=tag)
        total = dict(sources=sources, bytes=int(last[0]), at=time.time())
        cache.write_text(json.dumps(total))
    sample = state / 'repo-size.json'
    try:
        samples = json.loads(sample.read_text())
    except (OSError, ValueError):
        samples = []
    now = time.time()
    if not samples or now - samples[-1]['t'] > 180:
        code, out = sh(['timeout', '60', 'rclone', 'size', 'gdrive:homelab-restic', '--json'], timeout=70)
        try:
            samples = (samples + [dict(t=now, bytes=json.loads(out)['bytes'])])[-12:]
            sample.write_text(json.dumps(samples))
        except (ValueError, KeyError):
            pass
    if not samples:
        return dict(source='estimate', phase=tag)
    done = samples[-1]['bytes']; eta = None
    old = [x for x in samples if samples[-1]['t'] - x['t'] >= 300]
    if old:
        rate = (done - old[-1]['bytes']) / (samples[-1]['t'] - old[-1]['t'])
        if rate > 0:
            eta = int(max(0, total['bytes'] - done) / rate)
    return dict(source='estimate', phase=tag, percent=min(99.9, round(100 * done / total['bytes'], 1)),
                bytes_done=min(done, total['bytes']), bytes_total=total['bytes'], eta_s=eta)


def cloud_backup_status():
    """Off-site restic backup to Google Drive (homelab-cloud-backup.service)."""
    state = Path('/var/lib/homelab-cloud-backup')
    try:
        last = int((state / 'last_success').read_text().strip())
    except (OSError, ValueError):
        last = None
    _, active = sh(['systemctl', 'is-active', 'homelab-cloud-backup.service'], timeout=10)
    _, nxt = sh(['systemctl', 'show', 'homelab-cloud-backup.timer', '-p', 'NextElapseUSecRealtime', '--value'], timeout=10)
    failed = None
    try:
        lines = [l for l in (state / 'run.log').read_text(errors='replace').splitlines() if l.strip()]
        starts = [i for i, l in enumerate(lines) if l.startswith('=== ') and l.endswith(' start')]
        if starts and not any(l.endswith(' done') for l in lines[starts[-1]:]) and active.strip() != 'activating':
            failed = lines[starts[-1]][4:29]
    except OSError:
        pass
    running = active.strip() in ('activating', 'active')
    progress = backup_progress(state) if running else None
    try:  # newest snapshot per tag, cached every 30 min by homelab-alerts; includes Unraid's own job
        snaps = json.loads((state / 'snapshots.json').read_text())
        sources = [dict(tag=t, label=l, last=snaps['latest'].get(t), stale_h=h)
                   for t, l, h in (('photos', 'Photos', 36), ('proxmox', 'Proxmox', 36), ('unraid', 'Unraid', 30), ('configs', 'Configs', 36))]
        checked = snaps['checked_at']
    except (OSError, ValueError, KeyError):
        sources, checked = None, None
    try:
        restore = json.loads((state / 'restore-test.json').read_text())
    except (OSError, ValueError):
        restore = None
    try:
        configs_local = int(Path('/var/backups/homelab-configs/last_success').read_text().strip())
    except (OSError, ValueError):
        configs_local = None
    _, rnext = sh(['systemctl', 'show', 'homelab-restore-test.timer', '-p', 'NextElapseUSecRealtime', '--value'], timeout=10)
    return dict(last_success=last, running=running, progress=progress, next_run=nxt.strip() or None,
                restore_test=restore, restore_next=rnext.strip() or None, configs_local=configs_local,
                last_failed_start=failed, destination='Google Drive (restic, encrypted)',
                scope='Photos, Proxmox backups, Unraid appdata, flash + Private, router + host configs', sources=sources, sources_checked_at=checked)


# ---------- CPU hog visibility for the fleet page (SPEC-cpu-hog-alerts-20261209 follow-up, 9 Dec 2026) ----------

CPU_HOGS_FILE = Path('/var/lib/homelab-alerts/cpu-hogs.json')  # written by homelab-alerts every 5 min
CPU_HOG_MIN_S = 7200  # the alert's own threshold: hot at least 2 h reads as an active hog

# One program samples /proc a second apart and prints the busiest processes: pid pct scope cmd, one per line.
# Runs on the Proxmox host and over SSH (Unraid, Orange Pi). Double quotes only, so remote callers can wrap
# the whole program in single quotes; cmdlines are squeezed to one line and redacted before they leave.
CPU_SAMPLE_SH = (
    "import glob, os, re, time\n"
    "def sample():\n"
    "    out = {}\n"
    "    for d in glob.glob(\"/proc/[0-9]*\"):\n"
    "        try:\n"
    "            s = open(d + \"/stat\").read()\n"
    "            c = open(d + \"/cmdline\", \"rb\").read().replace(b\"\\x00\", b\" \").decode(\"utf-8\", \"replace\")\n"
    "            c = \" \".join(c.split())\n"
    "            if not c:\n"
    "                continue\n"
    "            r = s[s.rfind(\")\") + 2:].split()\n"
    "            m = re.search(\"/lxc/(\\d+)\", open(d + \"/cgroup\").read())\n"
    "            out[d[6:]] = (int(r[11]) + int(r[12]), c, \"LXC \" + m.group(1) if m else \"host\")\n"
    "        except OSError:\n"
    "            pass\n"
    "    return out\n"
    "a = sample(); t0 = time.time(); time.sleep(1.0); b = sample(); dt = max(time.time() - t0, 0.2)\n"
    "tck = os.sysconf(\"SC_CLK_TCK\")\n"
    "rows = []\n"
    "for pid, (now_t, cmd, scope) in b.items():\n"
    "    before = a.get(pid)\n"
    "    if before is not None and int(pid) != os.getpid():\n"
    "        rows.append(((now_t - before[0]) / tck / dt * 100, int(pid), scope, cmd))\n"
    "rows.sort(key=lambda r: -r[0])\n"
    "for pct, pid, scope, cmd in rows[:5]:\n"
    "    print(str(pid) + chr(9) + str(round(pct, 1)) + chr(9) + scope + chr(9) + cmd)\n"  # tab-separated: scope has spaces
)

_SECRET_ARG = re.compile(r"(?i)([\w.-]*(?:pass|pwd|token|secret|key|auth|cred)[\w.-]*=)\S+")
_SECRET_FLAG = re.compile(r"(?i)(--[\w.-]*(?:pass|pwd|token|secret|key|auth|cred)[\w.-]*)(=|\s+)(\S+)")


def redact_cmdline(cmd):
    """The same rules as homelab-alerts: secret-looking values never reach the dashboard payload."""
    cmd = _SECRET_ARG.sub(r"\1REDACTED", cmd)
    return _SECRET_FLAG.sub(lambda m: m.group(1) + m.group(2) + "REDACTED", cmd)


def parse_cpu_top(text, limit=5):
    """CPU_SAMPLE_SH output (tab-separated: pid, pct, scope, cmd) -> [{pid, pct, scope, cmd}] busiest first,
    cmdlines redacted and truncated."""
    out = []
    for line in (text or "").splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4 and parts[0].isdigit():
            try:
                out.append(dict(pid=int(parts[0]), pct=float(parts[1]), scope=parts[2],
                                cmd=redact_cmdline(parts[3])[:140]))
            except ValueError:
                continue
    return out[:limit]


def parse_cpu_hogs(text, now=None):
    """homelab-alerts' cpu-hogs.json -> {host: [{pid, scope, pct, hours, cmd}]}: only entries still hot past
    the 2 h alert threshold. A missing or corrupt file reads as nothing ({}), never an error."""
    now = now or time.time()
    out = {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return out
    for key, entry in (data.get("procs") or {}).items():
        host, _, rest = key.partition(":")
        pid, _, _ = rest.partition(":")
        if host not in ("proxmox", "unraid", "orangepi") or not pid.isdigit() or not isinstance(entry, dict):
            continue
        hot_since = entry.get("hot_since")
        if not isinstance(hot_since, (int, float)) or now - hot_since < CPU_HOG_MIN_S:
            continue
        rate = entry.get("rate")
        rate = rate if isinstance(rate, (int, float)) and not isinstance(rate, bool) else 0
        hours = (now - hot_since) / 3600
        out.setdefault(host, []).append(dict(pid=int(pid), scope=entry.get("scope") or host,
                                             pct=int(round(rate * 100)), hours=round(hours, 1),
                                             cmd=redact_cmdline(entry.get("cmd") or "")[:140]))
    for host in out:
        out[host].sort(key=lambda h: -h["pct"])
    return out


def cpu_status(now=None):
    """{host: {hogs: [...], top: [...]}} for the three alert hosts, so one fleet.cpu.<host> object feeds one
    card. A failed top-CPU sample leaves an empty list; hogs always come from homelab-alerts' state file.
    Never raises into health()."""
    try:
        hogs = parse_cpu_hogs(CPU_HOGS_FILE.read_text(), now)
    except OSError:
        hogs = {}
    top = {}
    code, text = sh(["python3", "-c", CPU_SAMPLE_SH], timeout=20)
    if code == 0:
        top["proxmox"] = parse_cpu_top(text)
    for name, fn in (("unraid", unraid), ("orangepi", pi)):
        try:
            code, text = fn("python3 -c " + shlex.quote(CPU_SAMPLE_SH), timeout=25)
        except Exception:
            continue
        if code == 0:
            top[name] = parse_cpu_top(text)
    return {host: dict(hogs=hogs.get(host, []), top=top.get(host, []))
            for host in ("proxmox", "unraid", "orangepi")}


# ---------- dashboard code staged but not deployed (16 Dec 2026) ----------
# The repo on n100 (main) can hold commits deploy.py never pushed to the live hosts, and the two
# scripts installed on this host can differ byte-for-byte from the repo files. deploy.py records the
# repo SHA of every successful deploy in DEPLOYED_SHA (on Proxmox); health() attaches this section
# to /api/fleet so the dashboard pill and the morning digest notice it. When nothing was ever
# recorded (or the recorded SHA is gone) the answer is available=False and the UI hides the pill
# rather than guessing.

REPO = Path('/mnt/share/repos/homelab-dashboard')
DEPLOYED_SHA = Path('/var/lib/homelab-dashboard/deployed-sha')
# (repo-relative file, live path on this host, short name shown in the UI and the digest)
LIVE_DEPLOYED = (('updates/homelab_update.py', '/usr/local/sbin/homelab-update', 'homelab-update'),
                 ('alerts/homelab_alerts.py', '/usr/local/bin/homelab-alerts', 'homelab-alerts'))
# Proxmox-local alert senders tracked in git (10 Dec 2026 sender audit, alerts/SENDERS.md): same
# byte-compare as LIVE_DEPLOYED, all on this host, so no extra SSH per poll. The senders that
# hardcode an ntfy topic or token (watchdog, smart-notify, fix-unraid-mount) stay host-only.
LIVE_SENDERS = (('alerts/senders/proxmox/homelab-cloud-backup', '/usr/local/sbin/homelab-cloud-backup', 'homelab-cloud-backup'),
                ('alerts/senders/proxmox/homelab-config-backup', '/usr/local/sbin/homelab-config-backup', 'homelab-config-backup'))
STAGED_LIST_MAX = 12


def same_bytes(a, b):
    """True only when both files exist and are byte-identical; a missing side counts as different."""
    try:
        return Path(a).read_bytes() == Path(b).read_bytes()
    except OSError:
        return False


def parse_staged(deployed, head, log_text, drift, list_max=STAGED_LIST_MAX):
    """Pure builder for fleet['staged'] from: the recorded deployed SHA, the repo head, the lines of
    `git log --format=%h\x1f%s deployed..HEAD` (newest first), and the live files that differ from
    the repo. count covers every commit ahead; commits caps the subjects at list_max."""
    commits = []
    for line in (log_text or '').splitlines():
        sha, _, subject = line.partition('\x1f')
        if sha.strip():
            commits.append(dict(sha=sha.strip(), subject=subject.strip()[:100]))
    return dict(available=True, deployed_sha=deployed[:12], head=head[:12],
                count=len(commits), commits=commits[:list_max], drift=list(drift))


def staged_status(repo=REPO, deployed_file=DEPLOYED_SHA, live=LIVE_DEPLOYED + LIVE_SENDERS, list_max=STAGED_LIST_MAX):
    """How far the repo is ahead of the deployed code: commits past the recorded SHA, plus byte
    drift of the installed scripts and the Proxmox-local tracked senders. Never raises: the health probe must not fail over this check."""
    try:
        try:
            deployed = deployed_file.read_text().strip().splitlines()[0].strip().lower()
        except (OSError, IndexError):
            deployed = ''
        if not re.fullmatch(r'[0-9a-f]{7,40}', deployed):
            return dict(available=False, reason='no-record')
        code, head = sh(['git', '-C', str(repo), 'rev-parse', 'HEAD'], timeout=10)
        head = head.strip().lower() if code == 0 else ''
        if not re.fullmatch(r'[0-9a-f]{40}', head):
            return dict(available=False, reason='repo-unreachable')
        drift = [name for rel, live_path, name in live if not same_bytes(repo / rel, live_path)]
        if head.startswith(deployed):  # deployed (possibly short) is the current head: drift check only
            return parse_staged(deployed, head, '', drift, list_max)
        code, text = sh(['git', '-C', str(repo), 'log', '--format=%h\x1f%s', f'{deployed}..HEAD'], timeout=10)
        if code != 0:
            return dict(available=False, reason='unknown-sha')  # recorded commit not in this repo (gc'd, rewritten)
        return parse_staged(deployed, head, text, drift, list_max)
    except Exception:
        return dict(available=False, reason='probe-failed')


def health():
    now = int(time.time())
    out = dict(observed_at=now, guests=[], containers=None, updates=update_summary(read_state()))
    code, text = sh(['pct', 'list'], timeout=30)
    for g in parse_pct_list(text) if code == 0 else []:
        entry = dict(vmid=g['vmid'], name=g['name'], status=g['status'])
        if g['status'] == 'running':
            rc, probe = guest(g['vmid'], HEALTH_SH, timeout=45)
            entry.update(parse_guest_health(probe) if rc == 0 else dict(error='Probe failed'))
        out['guests'].append(entry)
    if code:
        out['guests'] = None
    rc, probe = pi(HEALTH_SH + PI_EXTRA_SH, timeout=45)
    if rc == 0:
        out['pi'] = dict(name='orangepi', ip='192.168.0.10', online=True, **parse_guest_health(probe), **parse_pi_extra(probe))
    else:
        out['pi'] = dict(name='orangepi', ip='192.168.0.10', online=False, error='Probe failed')
    rc, probe = c200(C200_SH, timeout=12)
    info = parse_c200(probe) if rc == 0 else None
    # An ssh that answers with nothing is not an online host: the C200 must report at least one reading.
    if info and any(info[key] is not None for key in ('uptime_s', 'disk_pct', 'sda_temp_c', 'soc_temp_c')):
        out['c200'] = dict(name='c200', ip=C200_IP, online=True, **info)
    else:
        out['c200'] = dict(name='c200', ip=C200_IP, online=False, error='Probe failed')
    out['cloud_backup'] = cloud_backup_status()
    rc, text = unraid("docker ps -a --format '{{.Names}}|{{.State}}|{{.Status}}'", timeout=20)
    if rc == 0:
        out['containers'] = [dict(zip(('name', 'state', 'status'), (line.split('|') + ['', ''])[:3]))
                             for line in text.splitlines() if line]
    rc, text = unraid('/usr/bin/python3 /mnt/disk1/.homelab-smart/homelab_smart.py status', timeout=60)
    try:
        out['smart'] = json.loads(text) if rc == 0 else None
    except ValueError:
        out['smart'] = None
    out['cpu'] = cpu_status()
    out['staged'] = staged_status()  # repo commits and live files not yet deployed (never raises)
    return out


# ---------- what changed (timeline) ----------

EVENT_DAYS = 7
TASK_KINDS = {  # Proxmox task type -> (timeline kind, verb)
    'vzdump': ('backup', 'Local backup'), 'vzstart': ('power', 'Started'), 'qmstart': ('power', 'Started'),
    'vzshutdown': ('power', 'Shut down'), 'qmshutdown': ('power', 'Shut down'), 'vzstop': ('power', 'Stopped'),
    'qmstop': ('power', 'Stopped'), 'vzreboot': ('power', 'Rebooted'), 'qmreboot': ('power', 'Rebooted'),
    'vzcreate': ('change', 'Created'), 'qmcreate': ('change', 'Created'), 'vzdestroy': ('change', 'Removed'),
    'qmdestroy': ('change', 'Removed'), 'vzrestore': ('change', 'Restored from backup'), 'qmrestore': ('change', 'Restored from backup'),
    'resize': ('change', 'Disk resized'),
}


def _iso(text):
    import datetime
    try:
        return datetime.datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def _stamp(name, fmt):
    import calendar
    try:
        return calendar.timegm(time.strptime(name, fmt))
    except ValueError:
        return None


def events(days=EVENT_DAYS, now=None):
    """Recent changes from records that already exist. Correlation only: nothing here claims a cause."""
    now = now or time.time(); since = now - days * 86400; out = []

    def add(ts, kind, title, detail='', ok=True, source=''):
        if ts and since <= ts <= now + 300:
            out.append(dict(ts=int(ts), kind=kind, title=title, detail=detail, ok=ok, source=source))

    names = {}
    for cmd in (['pct', 'list'], ['qm', 'list']):
        code, text = sh(cmd, timeout=20)
        for line in text.splitlines()[1:] if code == 0 else []:
            parts = line.split()
            if parts and parts[0].isdigit():
                names[parts[0]] = parts[-1] if cmd[0] == 'pct' else parts[1]
    code, text = sh(['pvesh', 'get', f'/nodes/{socket.gethostname()}/tasks', '--limit', '500', '--since', str(int(since)),
                     '--output-format', 'json'], timeout=30)
    try:
        tasks = json.loads(text) if code == 0 else []
    except ValueError:
        tasks = []
    for t in tasks:
        kind = TASK_KINDS.get(t.get('type'))
        if not kind:
            continue
        gid = str(t.get('id') or '')
        who = f"{names.get(gid, 'guest')} ({gid})" if gid else 'all scheduled guests'
        status = t.get('status') or 'running'
        add(t.get('endtime') or t.get('starttime'), kind[0], f'{kind[1]}: {who}', '' if status == 'OK' else status,
            ok=status == 'OK' or None if status == 'running' else status == 'OK', source='Proxmox tasks')

    for log in sorted((STATE_DIR / 'logs').glob('*-update.log')):
        ts = _stamp(log.name[:15], '%Y%m%dT%H%M%S') or log.stat().st_mtime
        ts = ts - time.localtime(ts).tm_gmtoff if ts else ts  # log names are local time
        done, failed = [], []
        for line in log.read_text(errors='replace').splitlines():
            m = re.match(r'\[[\d:]+\] (\S+): (Updated|Failed.*|Rolled back.*)$', line)
            if m:
                (done if m[2] == 'Updated' else failed).append(m[1] + ('' if m[2] == 'Updated' else f' ({m[2]})'))
        if done or failed:
            add(log.stat().st_mtime, 'update', f"Updates applied to {len(done)} item{'s' if len(done) != 1 else ''}" + (f', {len(failed)} failed' if failed else ''),
                ', '.join(done + failed)[:400], ok=not failed, source='homelab-update')

    cb = Path('/var/lib/homelab-cloud-backup')
    try:
        lines = [l for l in (cb / 'run.log').read_text(errors='replace').splitlines() if l.startswith('=== ')]
    except OSError:
        lines = []
    for i, l in enumerate(lines):
        if l.endswith(' start'):
            started = _iso(l[4:-6]); nxt = lines[i + 1] if i + 1 < len(lines) else ''
            if nxt.endswith(' done'):
                add(_iso(nxt[4:-5]), 'backup', 'Cloud backup finished (photos, Proxmox, configs)', '', True, 'homelab-cloud-backup')
            elif i + 1 < len(lines):
                add(started, 'backup', 'Cloud backup did not finish', 'See run.log on Proxmox', False, 'homelab-cloud-backup')
    try:
        for line in (cb / 'restore-tests.jsonl').read_text().splitlines():
            r = json.loads(line)
            add(r.get('finished_at'), 'backup', 'Off-site restore test ' + ('passed' if r.get('ok') else 'failed' if r.get('ok') is False else 'incomplete'),
                '; '.join(f"{c.get('label')}: {c.get('detail')}" for c in r.get('checks', []))[:400], r.get('ok'), 'homelab-restore-test')
    except (OSError, ValueError):
        pass
    try:
        snaps = json.loads((cb / 'snapshots.json').read_text()).get('recent', {})
        for ts in snaps.get('unraid', []):
            add(ts, 'backup', 'Unraid cloud backup (appdata, flash + Private)', '', True, 'restic snapshots')
    except (OSError, ValueError):
        pass

    code, text = sh(['journalctl', '-u', 'homelab-config-backup.service', '--since', f'@{int(since)}', '-o', 'json', '--no-pager'], timeout=20)
    for line in text.splitlines() if code == 0 else []:
        try:
            j = json.loads(line); msg = j.get('MESSAGE', '')
        except ValueError:
            continue
        if isinstance(msg, str) and (msg.startswith('Finished ') or 'Failed with result' in msg):
            add(int(j['__REALTIME_TIMESTAMP']) / 1e6, 'backup', 'Config backup ' + ('saved' if msg.startswith('Finished') else 'failed'),
                'router, Proxmox host, Orange Pi', msg.startswith('Finished'), 'homelab-config-backup')
    code, text = sh(['journalctl', '-t', 'unraid-mount', '--since', f'@{int(since)}', '-o', 'json', '--no-pager'], timeout=20)
    for line in text.splitlines() if code == 0 else []:
        try:
            j = json.loads(line)
        except ValueError:
            continue
        add(int(j['__REALTIME_TIMESTAMP']) / 1e6, 'repair', 'Proxmox backup share remounted', str(j.get('MESSAGE', ''))[:200], True, 'fix-unraid-mount')
    for vmid, name in names.items():
        code, text = sh(['pct', 'exec', vmid, '--', 'journalctl', '-t', 'mount-heal', '--since', f'@{int(since)}', '-o', 'json', '--no-pager'], timeout=20)
        for line in text.splitlines() if code == 0 else []:
            try:
                j = json.loads(line); msg = str(j.get('MESSAGE', ''))
            except ValueError:
                continue
            add(int(j['__REALTIME_TIMESTAMP']) / 1e6, 'repair', f'Share repaired in {name} ({vmid})', msg[:200], 'failed' not in msg, 'mount-heal')

    code, text = sh(['pct', 'exec', '104', '--', 'ls', '/opt/homelab-dashboard/backups'], timeout=20)
    for n in text.split() if code == 0 else []:
        add(_stamp(n[:15], '%Y%m%dT%H%M%S'), 'deploy', 'Homepage deployed', '', True, 'deploy.py')
    try:
        for line in (Path('/var/lib/homelab-alerts/events.jsonl')).read_text().splitlines()[-500:]:
            e = json.loads(line); add(e.get('ts'), 'alert', e.get('title', ''), e.get('detail', ''), e.get('ok'), 'homelab-alerts')
    except (OSError, ValueError):
        pass

    code, text = unraid(f"""ls /mnt/disk1/.homelab-nightly/backups 2>/dev/null | sed 's/^/NIGHTLY /'
cat /mnt/disk1/.homelab-smart/schedule.log 2>/dev/null | sed 's/^/SMART /'
docker ps -a --format 'DOCKER {{{{.Names}}}}|{{{{.Image}}}}|{{{{.CreatedAt}}}}'""", timeout=30)
    for line in text.splitlines() if code == 0 else []:
        tag, _, rest = line.partition(' ')
        if tag == 'NIGHTLY':
            add(_stamp(rest[:15], '%Y%m%dT%H%M%S'), 'deploy', 'Ask Qwen / nightly review updated on Unraid', '', True, 'nightly installers')
        elif tag == 'SMART':
            ts = time.mktime(time.strptime(rest[:16], '%Y-%m-%d %H:%M')) if re.match(r'\d{4}-\d\d-\d\d \d\d:\d\d', rest) else None
            add(ts, 'disk', 'Drive self-tests started', rest[17:], 'FAILED' not in rest, 'homelab-smart')
        elif tag == 'DOCKER':
            name, image, created = (rest.split('|') + ['', ''])[:3]
            m = re.match(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([+-]\d{4})', created)
            if m:
                import datetime
                ts = datetime.datetime.strptime(' '.join(m.groups()), '%Y-%m-%d %H:%M:%S %z').timestamp()
                add(ts, 'update', f'Container recreated: {name}', image.split('@')[0][:120], True, 'Unraid Docker')
    out.sort(key=lambda e: e['ts'], reverse=True)
    return out[:400]


def status():
    state = read_state()
    job = state.get('job')
    if job and job.get('status') == 'running' and not locked():
        job.update(status='failed', error='The job stopped unexpectedly.')
    return state


def iptv_status(probe_path='/usr/local/sbin/iptv_app_status.py'):
    """Read-only IPTV app build-progress probe (installed separately)."""
    import importlib.util
    p = Path(probe_path)
    if not p.is_file():
        return dict(ok=False, error='IPTV probe not installed.')
    spec = importlib.util.spec_from_file_location('iptv_app_status', str(p))
    if spec is None or spec.loader is None:
        return dict(ok=False, error='IPTV probe could not be loaded.')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.status()


def main(argv):
    command = argv[1] if len(argv) > 1 else ''
    if command == 'ssh':
        command = os.environ.get('SSH_ORIGINAL_COMMAND', '').strip()
        if command not in ('status', 'health', 'check', 'start', 'events', 'iptv'):
            print(json.dumps(dict(ok=False, error='Unsupported command.')))
            return 2
    if command == 'status':
        print(json.dumps(status()))
    elif command == 'health':
        print(json.dumps(health()))
    elif command == 'events':
        print(json.dumps(dict(observed_at=int(time.time()), days=EVENT_DAYS, events=events())))
    elif command == 'iptv':
        print(json.dumps(iptv_status()))
    elif command in ('check', 'start'):
        print(json.dumps(spawn('check' if command == 'check' else 'update')))
    elif command in ('run-check', 'run-update'):
        run_job(command[4:])
    elif command == 'run-weekly':
        run_weekly()
    elif command == 'weekly-dry-run':
        print(json.dumps(dict(cloud_backup_busy=cloud_backup_busy(), busy=busy_reasons(), exclude=sorted(WEEKLY_EXCLUDE))))
    else:
        print('usage: homelab-update status|health|check|start|events|iptv', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
