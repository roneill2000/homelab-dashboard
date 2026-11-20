#!/usr/bin/env python3
"""Read-only agent-fleet probe (SPEC 2026-11-19 Part 3).

Runs on Proxmox, wired into /usr/local/sbin/homelab-update as the `agents` command at deploy time
(one elif branch calling status(), one backup of homelab-update). The dashboard reaches it through
update_proxy.remote('agents') over the restricted key.

Collects, with no side effects:
  - pi-queue (pq) jobs on the agents LXC 116: running / pending / done / failed, the PAUSED flag and the
    transient runner unit (systemd-run --unit=pi-queue).
  - systemd agent units on Proxmox and on the agents LXC (pi-pocket, paseo, pi-queue, agy-*, claude-*,
    sync-agent-*).
  - the last five entries of /mnt/share/hermes-changes.md (the agent change log), sanitised.

Pure stdlib. Prints one JSON object on stdout. Every source degrades: a missing file, a dead container or a
unit list that cannot be read leaves its section empty, it never raises into the caller.
"""
import json
import re
import subprocess
import time
from pathlib import Path

AGENTS_LXC = 116
QUEUE_DIR = '/root/workspace/queue'
CHANGES_FILE = Path('/mnt/share/hermes-changes.md')
CHANGES_KEEP = 5
JOB_CAP = 10        # newest jobs kept per state
FIELD_CAP = 120     # longest a job name / model / change text may show up as
# systemd units that belong to the agent fleet (pi, Pi Pocket, Paseo, agy, Claude, context/prompt sync).
UNIT_RE = re.compile(r'^(pi-pocket|paseo|pi-queue|agy|claude|sync-agent)(-[a-z0-9]+)*\.(service|timer)$')
# One change-log line: YYYY-MM-DD HH:MM | what | where | backup
CHANGE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*\|\s*(.+?)\s*\|\s*(.+?)(?:\s*\|\s*(.+?))?\s*$')

# Single sh round-trip on the agents LXC. The name is the LAST field (it may contain spaces):
# SVC|<runner unit state>|<paused 0/1> and JOB|<state>|<id>|<model>|<mtime>|<name>.
QUEUE_SCRIPT = (
    'Q=%s\n'
    # is-active prints "inactive" AND exits non-zero, so an "|| echo" fallback would print a second word.
    'S=$(systemctl is-active pi-queue 2>/dev/null)\n'
    'echo "SVC|${S:-unknown}|$([ -e "$Q/PAUSED" ] && echo 1 || echo 0)"\n'
    'for d in running pending done failed; do\n'
    '  for f in $(ls -t "$Q/$d" 2>/dev/null | head -%d); do\n'
    '    p="$Q/$d/$f"; [ -f "$p" ] || continue\n'
    '    printf "JOB|%%s|%%s|%%s|%%s|%%s\\n" "$d" "${f%%.job}" "$(sed -n 1p "$p")" "$(stat -c %%Y "$p")" "$(sed -n 2p "$p")"\n'
    '  done\n'
    'done' % (QUEUE_DIR, JOB_CAP))


def _pct_exec(command, timeout=12):
    r = subprocess.run(['pct', 'exec', str(AGENTS_LXC), '--', 'sh', '-c', command],
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or '')


def parse_queue(text):
    """SVC/JOB lines from QUEUE_SCRIPT into the queue section. Unknown lines are ignored."""
    queue = dict(paused=False, service='unknown', running=[], pending=[], done=[], failed=[])
    for line in str(text or '').splitlines():
        parts = line.split('|')
        if not parts:
            continue
        if parts[0] == 'SVC' and len(parts) >= 3:
            queue['service'] = parts[1].strip() or 'unknown'
            queue['paused'] = parts[2].strip() == '1'
        elif parts[0] == 'JOB' and len(parts) >= 6:
            state, job_id, model, mtime, name = parts[1].strip(), parts[2].strip(), parts[3].strip(), parts[4].strip(), '|'.join(parts[5:]).strip()
            try:
                mtime = int(mtime)
            except ValueError:
                mtime = 0
            row = dict(id=job_id[:80], name=(name or job_id)[:FIELD_CAP], model=(model or 'no model')[:FIELD_CAP])
            if state == 'running':
                row['started_at'] = mtime
                queue['running'].append(row)
            elif state == 'pending':
                queue['pending'].append(row)
            elif state in ('done', 'failed'):
                row['finished_at'] = mtime
                queue[state].append(row)
    return queue


def parse_units(text):
    """systemctl list-units --plain --no-legend lines into agent-unit rows. Only fleet units are kept."""
    units, seen = [], set()
    for line in str(text or '').splitlines():
        f = line.split()
        if len(f) < 4:
            continue
        name, active, sub = f[0], f[2], f[3]
        if not UNIT_RE.match(name) or name in seen:
            continue
        seen.add(name)
        units.append(dict(unit=name, active=active, sub=sub))
    units.sort(key=lambda u: u['unit'])
    return units


def parse_changes(text):
    """Change-log lines into {ts, what, where} rows (last CHANGES_KEEP, newest last). Malformed lines are
    skipped; texts are capped so the payload stays small and no secret can hide in a long line."""
    out = []
    for line in str(text or '').splitlines():
        m = CHANGE_RE.match(line.strip())
        if not m:
            continue
        out.append(dict(ts=m.group(1), what=m.group(2)[:FIELD_CAP], where=m.group(3)[:FIELD_CAP]))
    return out[-CHANGES_KEEP:]


def _empty_queue(reason):
    return dict(paused=False, service=reason, running=[], pending=[], done=[], failed=[])


def status():
    out = dict(observed_at=int(time.time()))
    try:
        rc, text = _pct_exec(QUEUE_SCRIPT)
        out['queue'] = parse_queue(text) if rc == 0 else _empty_queue('unreachable')
    except Exception:
        out['queue'] = _empty_queue('unreachable')
    units = []
    try:
        r = subprocess.run(['systemctl', 'list-units', '--type=service', '--type=timer', '--all', '--plain',
                            '--no-legend'], capture_output=True, text=True, timeout=12)
        units.extend(parse_units(r.stdout))
    except Exception:
        pass
    try:
        rc, text = _pct_exec('systemctl list-units --type=service --type=timer --all --plain --no-legend')
        if rc == 0:
            units.extend(parse_units(text))
    except Exception:
        pass
    seen = set()
    out['units'] = [u for u in sorted(units, key=lambda u: u['unit']) if not (u['unit'] in seen or seen.add(u['unit']))]
    try:
        out['recent_changes'] = parse_changes(CHANGES_FILE.read_text())
    except Exception:
        out['recent_changes'] = []
    return out


def main():
    print(json.dumps(status()))


if __name__ == '__main__':
    main()
