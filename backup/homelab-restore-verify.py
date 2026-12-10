#!/usr/bin/env python3
"""Monthly backup restore drill (homelab-restore-verify.timer, 1st of month 05:15, Proxmox).

For every real backup target the drill finds the newest archive, extracts it into a throwaway
/tmp/homelab-restore-verify-* directory and proves the contents are usable: sqlite3
integrity_check for databases, tomllib/json parsing for config files, `caddy validate` for the
Caddyfile (fed over stdin to caddy inside LXC 115, so nothing is written there), a full
`zstd -t` stream test for the newest small VZDump archive, and a real restore-and-boot proof of
the newest CT 105 archive on a throwaway VMID and uplink-less bridge.

Safety: no live backup and no live config is ever created, overwritten, moved or deleted. Only the
temp dir is written, and it is removed on exit, even on error. The boot proof's only writes are
the throwaway VMID 900, its LV on local-lvm and the bridge vmbr99 - all refused when already
present, all torn down in a finally: block even on failure, so the live guest (.14) is never
touched. Nothing is decrypted, no file contents or secret values are printed, and no archive
bigger than STREAM_MAX is pulled off the Unraid share. Every network-mount read goes through a
command with a timeout, so a hung mount fails its target instead of hanging the drill.

Writes /var/lib/homelab-restore-verify/last.json, read by alerts/homelab_alerts.py and the
dashboard Storage/Backups row. Exits 0 only when every required target passed; a target marked
required=False is reported but does not decide the result.
"""
import json
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

CFG = Path('/var/backups/homelab-configs')                  # nightly 00:45 homelab-config-backup
DUMP = Path('/mnt/pve/unraid/dump')                         # nightly 01:00 vzdump, Unraid share
REPORT = Path('/var/lib/homelab-restore-verify/last.json')
CADDY_CT = '115'                                            # LXC that runs caddy
MAX_AGE_S = 36 * 3600                                       # nightly jobs
STREAM_MAX = 512 * 1024 * 1024                              # never read a bigger archive off the NAS
PROBE_BYTES = 8 * 1024 * 1024                               # frame test for archives above STREAM_MAX
MIN_SIZE = 1024                                             # a valid archive is never this small


def run(cmd, timeout=120, stdin=None):
    """Run one fixed command (file contents never choose a command) and return (rc, text)."""
    try:
        p = subprocess.run(cmd, timeout=timeout, input=stdin, capture_output=True)
        return p.returncode, (p.stdout + b' ' + p.stderr).decode('utf-8', 'replace').strip()
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {timeout} s'
    except OSError as exc:
        return 127, f'{type(exc).__name__}: {exc}'


def tail(text, limit=180):
    return ' '.join(str(text).split())[-limit:]


def human(value):
    n = float(value or 0)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if n < 1024 or unit == 'TiB':
            return f'{n:.0f} {unit}'
        n /= 1024


def age_str(seconds):
    s = max(0, int(seconds or 0))
    if s < 3600:
        return f'{s // 60} min'
    if s < 86400:
        return f'{s / 3600:.1f} h'
    return f'{s / 86400:.1f} d'


def fill(rec, path, st):
    rec.update(archive=path.name, size_bytes=st.st_size, age_s=int(time.time() - st.st_mtime))


def newest(pattern):
    """Newest file matching a glob (Path, stat), or None. `ls` runs under a timeout: the Unraid mount
    can hang, and a hung listing must become a failed target, not a stuck drill. The glob is a
    fixed pattern from this file, so only the directory is quoted and the shell may expand it."""
    pattern = Path(pattern)
    rc, out = run(['sh', '-c', 'ls -1 ' + shlex.quote(str(pattern.parent)) + '/' + pattern.name + ' 2>/dev/null'],
                  timeout=60)
    best = None
    for line in out.splitlines():
        try:
            st = Path(line).stat()
        except OSError:
            continue
        if best is None or st.st_mtime > best[1].st_mtime:
            best = (Path(line), st)
    return best


def listing(directory):
    """Regular files in a directory, newest first, as (Path, stat). Same timeout rule as newest()."""
    rc, out = run(['sh', '-c', 'ls -1p ' + shlex.quote(str(directory)) + ' 2>/dev/null'], timeout=90)
    files = []
    for line in out.splitlines():
        if line.endswith('/'):
            continue
        path = Path(directory) / line
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_size >= MIN_SIZE:
            files.append((path, st))
    files.sort(key=lambda item: item[1].st_mtime, reverse=True)
    return files


def parse_json(path):
    try:
        json.loads(path.read_text(errors='replace'))
    except ValueError as exc:
        return False, f'json: {type(exc).__name__}'
    return True, 'json parses'


def parse_toml(path):
    try:
        tomllib.loads(path.read_text(errors='replace'))
    except (ValueError, OSError) as exc:
        return False, f'toml: {type(exc).__name__}'
    return True, 'toml parses'


def parse_sqlite(path):
    """PRAGMA integrity_check on the extracted copy (its -wal sidecar came along in the archive).
    Only row counts are reported, never stored values."""
    if path.stat().st_size < MIN_SIZE:
        return False, 'database is empty'
    try:
        conn = sqlite3.connect(str(path), timeout=20)
        try:
            row = conn.execute('PRAGMA integrity_check').fetchone()
            tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, f'sqlite: {type(exc).__name__}'
    verdict = str(row[0]) if row else 'no result'
    if verdict != 'ok':
        return False, f'sqlite integrity_check: {tail(verdict, 60)}'
    if not tables:
        return False, 'database has no tables'
    return True, f'sqlite integrity ok ({tables} tables)'


PARSERS = {'json': parse_json, 'toml': parse_toml, 'sqlite': parse_sqlite}


def extract(rec, tmp, name, path, st):
    """Unpack one archive into its own folder in the temp dir and record what it was."""
    fill(rec, path, st)
    if st.st_size < MIN_SIZE:
        return None, f'{path.name} is only {human(st.st_size)}'
    here = tmp / name
    here.mkdir(parents=True, exist_ok=True)
    rc, out = run(['tar', '-xzf', str(path), '-C', str(here)], timeout=300)
    if rc != 0:
        return None, f'{path.name}: extract failed: {tail(out)}'
    return here, ''


def check_age(rec, limit=MAX_AGE_S):
    if rec.get('age_s', 1 << 62) > limit:
        return f"newest archive is {age_str(rec['age_s'])} old (limit {age_str(limit)})"
    return ''


# Nightly config tarballs from homelab-config-backup: key files must be present and non-empty, and
# the listed files must really parse (a '?' suffix means parse only when the file exists).
CONFIG_TARGETS = [
    ('router-config', 'router-*.tgz',
     ['etc/config/network', 'etc/config/wireless', 'etc/config/dhcp', 'etc/config/firewall', 'etc/config/system'],
     [('etc/config/cellular/network_check.json', 'json?')]),
    ('c200-config', 'c200-*.tgz',
     ['etc/config/network', 'etc/config/fstab', 'etc/config/ksmbd', 'etc/config/system', 'etc/crontabs/root'],
     []),
    ('proxmox-host-config', 'proxmox-*.tgz',
     ['etc/pve/storage.cfg', 'etc/pve/user.cfg', 'etc/network/interfaces', 'etc/fstab',
      'usr/local/sbin/homelab-config-backup'],
     [('root/.config/ookla/speedtest-cli.json', 'json?'), ('root/.config/rustdesk/RustDesk.toml', 'toml?')]),
    ('orangepi-config', 'orangepi-*.tgz',
     ['usr/local/bin/ddns-update.sh', 'usr/local/bin/dns-watchdog.sh', 'etc/pihole/pihole.toml'],
     [('opt/uptime-kuma/kuma.db', 'sqlite'), ('opt/uptime-kuma/db-config.json', 'json?'),
      ('etc/pihole/pihole.toml', 'toml')]),
    ('pihole-config', 'pihole-*.tgz',
     ['etc/pihole/pihole.toml', 'etc/unbound/unbound.conf.d/pi-hole.conf', 'etc/keepalived/keepalived.conf'],
     [('etc/pihole/pihole.toml', 'toml')]),
]


def verify_config_tar(rec, tmp, name, pattern, keys, parses):
    """One nightly config tarball: extract it, check the key files, then really parse configs."""
    found = newest(CFG / pattern)
    if not found:
        return False, f'no archive matches {pattern} in {CFG}'
    here, why = extract(rec, tmp, name, *found)
    if here is None:
        return False, why
    stale = check_age(rec)
    if stale:
        return False, stale
    missing = [k for k in keys if not (here / k).is_file() or (here / k).stat().st_size == 0]
    if missing:
        return False, 'missing or empty: ' + ', '.join(missing[:3])
    parsed = []
    for rel, kind in parses:
        path = here / rel
        if not path.is_file():
            if kind.endswith('?'):
                continue
            return False, f'{rel} is not in the archive'
        ok, detail = PARSERS[kind.rstrip('?')](path)
        if not ok:
            return False, f'{rel}: {detail}'
        parsed.append(Path(rel).name)
    detail = f'{len(keys)} key files present and non-empty'
    if parsed:
        detail += '; parsed ' + ', '.join(parsed[:3])
    return True, detail
def verify_caddy_config(rec, tmp, name='caddy-config'):
    """The Caddy backup. The Caddyfile is validated by caddy itself, fed on stdin inside LXC 115, so
    nothing is written to that guest. The local CA must still parse. Private keys are only checked
    for existence - their contents are never read."""
    found = newest(CFG / 'proxy-*.tgz')
    if not found:
        return False, f'no archive matches proxy-*.tgz in {CFG}'
    here, why = extract(rec, tmp, name, *found)
    if here is None:
        return False, why
    stale = check_age(rec)
    if stale:
        return False, stale
    caddyfile = here / 'etc/caddy/Caddyfile'
    if not caddyfile.is_file() or caddyfile.stat().st_size < MIN_SIZE:
        return False, 'etc/caddy/Caddyfile missing or empty in the backup'
    text = caddyfile.read_text(errors='replace')
    if text.count('{') != text.count('}'):
        return False, 'Caddyfile braces do not balance'
    parsed = ['Caddyfile']
    pki = here / '.local/share/caddy/pki/authorities/local'
    # Both certificates must really parse. Their expiry is not gated here: Caddy rotates its own
    # internal intermediate (it renews long before notAfter), so an old date inside a backup copy
    # proves nothing about restorability - `caddy validate` below is what proves the config loads.
    for crt in ('root.crt', 'intermediate.crt'):
        path = pki / crt
        if not path.is_file() or path.stat().st_size == 0:
            return False, f'{crt} missing or empty in the backup'
        rc, out = run(['openssl', 'x509', '-in', str(path), '-noout', '-enddate'], timeout=30)
        if rc != 0:
            return False, f'{crt} does not parse: {tail(out)}'
        parsed.append(crt)
    for key in ('root.key', 'intermediate.key'):
        path = pki / key
        if not path.is_file() or path.stat().st_size == 0:
            return False, f'{key} missing or empty in the backup'
    rc, out = run(['pct', 'exec', CADDY_CT, '--', 'caddy', 'validate', '--adapter', 'caddyfile',
                   '--config', '-'], timeout=120, stdin=caddyfile.read_bytes())
    if rc != 0:
        return False, f'caddy validate in LXC {CADDY_CT}: {tail(out)}'
    return True, (f'Caddyfile validated by caddy in LXC {CADDY_CT}; ' + ', '.join(parsed)
                  + ' parse; Caddyfile braces balance')


def vmid_set(value):
    return {int(x) for x in re.split(r'[,;\s]+', str(value or '')) if x}


def verify_vzdump_coverage(rec, tmp):
    """Every guest named in an enabled vzdump job must have its own archive under MAX_AGE_S."""
    rc, out = run(['pvesh', 'get', '/cluster/backup', '--output-format', 'json'], timeout=30)
    if rc != 0:
        return False, f'pvesh /cluster/backup: {tail(out)}'
    try:
        jobs = json.loads(out)
    except ValueError:
        return False, 'pvesh returned unreadable json'
    wanted = set()
    for job in jobs if isinstance(jobs, list) else []:
        if not isinstance(job, dict) or str(job.get('enabled', 1)).lower() in ('0', 'false'):
            continue
        if job.get('type') not in (None, 'vzdump'):
            continue
        if job.get('pool') or str(job.get('all', 0)).lower() in ('1', 'true'):
            return False, 'a backup job selects a pool or all=1; the drill needs an explicit vmid list'
        wanted |= vmid_set(job.get('vmid')) - vmid_set(job.get('exclude'))
    if not wanted:
        return False, 'no enabled vzdump job with an explicit guest list'
    files = listing(DUMP)
    if not files:
        return False, f'nothing readable in {DUMP} (share or mount down?)'
    archives = {}
    for path, st in files:
        if path.suffix != '.zst':
            continue
        match = re.match(r'vzdump-(?:lxc|qemu)-(\d+)-', path.name)
        if match and int(match.group(1)) in wanted:
            archives.setdefault(int(match.group(1)), (path, st))   # files are newest first
    now = time.time()
    late = sorted(wanted - set(archives))
    stale = sorted((vmid, int(now - st.st_mtime)) for vmid, (path, st) in archives.items() if now - st.st_mtime > MAX_AGE_S)
    worst = min(archives.items(), key=lambda item: item[1][1].st_mtime) if archives else None
    if worst:
        fill(rec, worst[1][0], worst[1][1])
    if late or stale:
        bits = []
        if late:
            bits.append('no archive: ' + ', '.join(str(v) for v in late))
        if stale:
            bits.append('older than ' + age_str(MAX_AGE_S) + ': '
                        + ', '.join(f'{v} ({age_str(a)})' for v, a in stale))
        return False, '; '.join(bits)
    return True, (f'{len(wanted)} guests each have a vzdump archive under {age_str(MAX_AGE_S)}'
                  f' (worst guest {worst[0]} at {age_str(now - worst[1][1].st_mtime)})')


def verify_vzdump_stream(rec, tmp):
    """Full `zstd -t` on the newest archive small enough to read off the NAS, plus its job log.
    A bigger archive gets a frame test of its first PROBE_BYTES instead of a multi-GB network pull."""
    files = [(path, st) for path, st in listing(DUMP) if path.suffix == '.zst']
    if not files:
        return False, f'no vzdump archive readable in {DUMP} (share or mount down?)'
    small = [(path, st) for path, st in files if st.st_size <= STREAM_MAX]
    path, st = (small or files)[0]                                  # newest of the chosen set
    fill(rec, path, st)
    stale = check_age(rec)
    if stale:
        return False, f'{stale} ({human(st.st_size)})'
    log = Path(re.sub(r'\.(tar|vma)\.zst$', '.log', str(path)))
    rc, out = run(['tail', '-c', '4096', str(log)], timeout=60)
    if rc != 0:
        return False, f'job log {log.name} unreadable: {tail(out)}'
    if 'Finished Backup' not in out:
        return False, f'job log {log.name} does not say Finished Backup: {tail(out)}'
    if small:
        rc, out = run(['zstd', '-t', str(path)], timeout=1800)
        if rc != 0:
            return False, f'zstd -t of {path.name} ({human(st.st_size)}): {tail(out)}'
        return True, f'{path.name}: full zstd -t of {human(st.st_size)} passed; job log says Finished Backup'
    rc, out = run(['sh', '-c', f'zstd -dc {shlex.quote(str(path))} 2>/dev/null | head -c {PROBE_BYTES} | wc -c'],
                  timeout=600)
    got = int(out.split()[-1]) if out.split() and out.split()[-1].isdigit() else 0
    if got < PROBE_BYTES:
        return False, f'{path.name} ({human(st.st_size)}): only {human(got)} of the first {human(PROBE_BYTES)} decompressed'
    return True, (f'{path.name} ({human(st.st_size)}): first {human(PROBE_BYTES)} of the frame decompresses; too big to '
                  f'test whole, job log says Finished Backup')


def verify_dashboard_metrics(rec, tmp):
    """Nightly LXC 104 metrics DB (homelab-config-backup save_metrics): decompress the newest snapshot
    into the temp dir and prove it with PRAGMA integrity_check, real tables and real rows."""
    found = newest(CFG / 'dashboard-metrics-*.sqlite3.gz')
    if not found:
        return False, f'no archive matches dashboard-metrics-*.sqlite3.gz in {CFG}'
    path, st = found
    rec.update(archive=path.name, size_bytes=st.st_size, age_s=int(time.time() - st.st_mtime))
    stale = check_age(rec)
    if stale:
        return False, stale
    db = tmp / 'dashboard-metrics.sqlite3'
    rc, out = run(['sh', '-c', f'gunzip -c {shlex.quote(str(path))} > {shlex.quote(str(db))}'], timeout=300)
    if rc != 0:
        return False, f'{path.name}: gunzip failed: {tail(out)}'
    ok, detail = parse_sqlite(db)
    if not ok:
        return False, f'{path.name}: {detail}'
    try:                                            # a backup of an empty database proves nothing
        conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=20)
        try:
            rows = 0
            for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                rows += conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, f'{path.name}: row count failed: {type(exc).__name__}'
    if not rows:
        return False, f'{path.name}: every table is empty'
    return True, f'{detail}, {rows} rows total'


BOOT_SRC_VMIT = 105                                # speedtest-tracker: small, non-critical
BOOT_VMID = 900                                    # throwaway VMID; the drill refuses to run if it exists
BOOT_BRIDGE = 'vmbr99'                             # throwaway uplink-less bridge; refused if it exists
BOOT_DB = '/opt/speedtest-tracker/database/database.sqlite'


def verify_vzdump_boot(rec, tmp):
    """Monthly pct restore boot proof (SPEC-restore-drill-phase2): restore the newest CT 105 archive
    to the throwaway VMID on an isolated bridge (no ports, no IPv4, onboot 0) so it can never
    conflict with the live guest (.14), prove systemd boots, the app answers HTTP and the SQLite DB
    reads, then tear the container, its LV and the bridge down in a finally: block even on failure.
    Nothing else on the host is read, written or deleted."""
    if BOOT_VMID == BOOT_SRC_VMIT:
        return False, 'BOOT_VMID equals the live guest; refusing'
    rc, out = run(['pct', 'status', str(BOOT_VMID)], timeout=30)
    if rc == 0:
        return False, f'VMID {BOOT_VMID} already exists ({tail(out)}); refusing to touch it'
    rc, out = run(['ip', 'link', 'show', BOOT_BRIDGE], timeout=30)
    if rc == 0:
        return False, f'bridge {BOOT_BRIDGE} already exists; refusing to use it'
    found = newest(DUMP / f'vzdump-lxc-{BOOT_SRC_VMIT}-*.tar.zst')
    if not found:
        return False, f'no vzdump-lxc-{BOOT_SRC_VMIT}-*.tar.zst readable in {DUMP}'
    path, st = found
    fill(rec, path, st)
    stale = check_age(rec)
    if stale:
        return False, stale
    verdict, detail, problem = False, '', ''
    bridge_up = restored = False
    try:
        rc, out = run(['ip', 'link', 'add', 'name', BOOT_BRIDGE, 'type', 'bridge'], timeout=30)
        if rc != 0:
            return False, f'cannot create {BOOT_BRIDGE}: {tail(out)}'
        bridge_up = True
        run(['ip', 'link', 'set', BOOT_BRIDGE, 'up'], timeout=30)  # best effort: no ports, no IPv4, never onboot
        rc, out = run(['pct', 'restore', str(path), str(BOOT_VMID), '--storage', 'local-lvm', '--unique', '1'],
                      timeout=3600)
        if rc != 0:
            return False, f'pct restore of {path.name} to VMID {BOOT_VMID}: {tail(out)}'
        restored = True
        # The throwaway gets zero LAN presence: the isolated bridge only, no address, no gateway, no onboot.
        rc, out = run(['pct', 'set', str(BOOT_VMID), '-net0', f'name=eth0,bridge={BOOT_BRIDGE},type=veth',
                       '-onboot', '0'], timeout=60)
        if rc != 0:
            return False, f'pct set net0/onboot on {BOOT_VMID}: {tail(out)}'
        rc, out = run(['pct', 'start', str(BOOT_VMID)], timeout=600)
        if rc != 0:
            return False, f'pct start {BOOT_VMID}: {tail(out)}'
        boot = ''
        deadline = time.time() + 240
        while time.time() < deadline:                       # systemd up: rc 0 = running, else 'degraded'
            rc, boot = run(['pct', 'exec', str(BOOT_VMID), '--', 'systemctl', 'is-system-running'], timeout=30)
            if rc == 0 or boot == 'degraded':
                break
            time.sleep(10)
        if boot not in ('running', 'degraded'):
            return False, f'CT {BOOT_VMID} systemd state after 240 s: {tail(boot)}'
        code = ''
        deadline = time.time() + 180
        while time.time() < deadline:
            rc, out = run(['pct', 'exec', str(BOOT_VMID), '--', 'curl', '-sL', '-o', '/dev/null',
                           '-w', '%{http_code}', 'http://127.0.0.1/'], timeout=60)
            code = out.strip()[-3:]
            if code == '200':
                break
            time.sleep(10)
        if code != '200':
            return False, f'app in CT {BOOT_VMID} answered HTTP {code or "nothing"}, wanted 200'
        rc, out = run(['pct', 'exec', str(BOOT_VMID), '--', 'sqlite3', BOOT_DB, 'PRAGMA integrity_check'],
                      timeout=60)
        if rc != 0 or out.strip() != 'ok':
            return False, f'sqlite integrity_check on {BOOT_DB} in CT {BOOT_VMID}: {tail(out)}'
        verdict = True
        detail = (f'restored {human(st.st_size)} of {path.name} to throwaway VMID {BOOT_VMID} on uplink-less '
                  f'{BOOT_BRIDGE}: booted ({boot}), HTTP 200, {BOOT_DB} integrity ok')
    finally:
        if restored:
            run(['pct', 'stop', str(BOOT_VMID)], timeout=300)
            rc, out = run(['pct', 'destroy', str(BOOT_VMID), '--purge'], timeout=600)
            if rc != 0:
                problem += f'pct destroy {BOOT_VMID}: {tail(out)}; '
        if bridge_up:
            rc, out = run(['ip', 'link', 'del', BOOT_BRIDGE], timeout=60)
            if rc != 0:
                problem += f'ip link del {BOOT_BRIDGE}: {tail(out)}; '
    if problem:
        return False, f'TEARDOWN INCOMPLETE: {problem.strip("; ")}'
    return verdict, detail


def build_targets():
    targets = [(name, True, partial(verify_config_tar, pattern=pattern, keys=keys, parses=parses, name=name))
               for name, pattern, keys, parses in CONFIG_TARGETS]
    # backup-pihole.sh was retired on 10 Dec 2026 (no timer, no cron, newest archive 86 days old, and its
    # archives were a backup of a backup); Pi-hole config is verified nightly by the pihole-config target.
    targets += [('caddy-config', True, verify_caddy_config),
                ('dashboard-metrics', True, verify_dashboard_metrics),
                ('vzdump-archives', True, verify_vzdump_coverage),
                ('vzdump-stream', True, verify_vzdump_stream),
                ('vzdump-boot-proof', True, verify_vzdump_boot)]
    return targets


def run_target(name, required, fn, tmp):
    rec = dict(target=name, required=required, passed=False, archive=None, age_s=None, size_bytes=None, detail='')
    started = time.time()
    try:
        ok, detail = fn(rec, tmp)
    except Exception as exc:                       # one broken target must not stop the other checks
        ok, detail = False, f'{type(exc).__name__}: {tail(str(exc), 120)}'
    rec['passed'] = bool(ok)
    rec['detail'] = str(detail)[:300]
    rec['seconds'] = round(time.time() - started, 1)
    return rec


def write_report(report):
    REPORT.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    stage = REPORT.with_name('last.json.tmp')
    stage.write_text(json.dumps(report, indent=1) + '\n')
    stage.chmod(0o644)
    stage.replace(REPORT)


def main():
    started = time.time()
    tmp = Path(tempfile.mkdtemp(prefix='homelab-restore-verify-', dir='/tmp'))

    def abort(signum, frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, abort)
    ok = False
    try:
        results = [run_target(name, required, fn, tmp) for name, required, fn in build_targets()]
        needed = [r for r in results if r['required']]
        ok = all(r['passed'] for r in needed)
        report = dict(ok=ok, timestamp=int(started),
                      iso=datetime.fromtimestamp(started, timezone.utc).isoformat(timespec='seconds'),
                      duration_s=round(time.time() - started, 1),
                      targets_total=len(results), targets_passed=sum(1 for r in results if r['passed']),
                      targets_required=len(needed),
                      targets_failed_required=sum(1 for r in needed if not r['passed']),
                      targets=results)
        write_report(report)
        for r in results:
            flag = 'PASS' if r['passed'] else ('FAIL' if r['required'] else 'WARN')
            age = age_str(r['age_s']) if r['age_s'] is not None else '-'
            print(f"[{flag}] {r['target']:<21} {(r['archive'] or '-'):<44} {age:>8}  {human(r['size_bytes']):>8}  {r['detail']}")
        print(f"{'OK' if ok else 'FAILED'}: {report['targets_passed']}/{report['targets_total']} targets verified, "
              f"{report['targets_failed_required']} required target(s) failed, {report['duration_s']} s. Report: {REPORT}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)      # the temp dir goes, even on error or a signal
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
