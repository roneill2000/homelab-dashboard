#!/usr/bin/env python3
"""Read-only IPTV app build-progress probe for Proxmox.

Collects, with no side effects:
  - newest APK in /mnt/share/homelab/apk matching IPTV-<version>-vc<number>.apk
  - latest commit on the currently checked-out branch of /mnt/share/repos/iptv-android
  - current plan step heading from /mnt/share/notes/reports/iptv-v130-status.md
    (only when unambiguously parsed; never guesses a total session count)
  - whether PiP conversation 126 has a running pi.* task in LXC 116's pocket.sqlite (read-only)

Pure stdlib. Prints one JSON object on stdout. Every source degrades independently.
"""
import json
import re
import subprocess
import time
from pathlib import Path

APK_DIR = Path('/mnt/share/homelab/apk')
REPO_DIR = Path('/mnt/share/repos/iptv-android')
STATUS_MD = Path('/mnt/share/notes/reports/iptv-v130-status.md')
AGENTS_LXC = 116
PIP_CONVERSATION_ID = 126
POCKET_DB = '/root/.pi-pocket/pocket.sqlite'

APK_RE = re.compile(r'^IPTV-(\d+(?:\.\d+)+)-vc(\d+)\.apk$')
PLAN_H2_RE = re.compile(r'^##\s+v?(\d+(?:\.\d+)+)\s+session\s+(\d+)\b', re.IGNORECASE)
PLAN_H3_RE = re.compile(r'^###\s+(.+?)\s*$')
FIELD_CAP = 120


def _clean(text, limit=FIELD_CAP):
    s = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(text or '')).strip()
    return s[:limit]


def parse_newest_apk(apk_dir=APK_DIR):
    try:
        entries = list(Path(apk_dir).iterdir())
    except OSError:
        return None
    best = None
    for p in entries:
        m = APK_RE.match(p.name)
        if not m:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        vc = int(m.group(2))
        key = (vc, st.st_mtime)
        if best is None or key > best[0]:
            best = (key, {
                'version': m.group(1),
                'version_code': vc,
                'built_at': int(st.st_mtime),
                'size_bytes': int(st.st_size),
            })
    return best[1] if best else None


def read_last_commit(repo_dir=REPO_DIR):
    try:
        b = subprocess.run(
            ['git', '-C', str(repo_dir), 'symbolic-ref', '--short', 'HEAD'],
            capture_output=True, text=True, timeout=5,
        )
        branch = b.stdout.strip() if b.returncode == 0 else ''
        if not branch:
            r = subprocess.run(
                ['git', '-C', str(repo_dir), 'rev-parse', '--abbrev-ref', 'HEAD'],
                capture_output=True, text=True, timeout=5,
            )
            branch = r.stdout.strip() if r.returncode == 0 else ''
        log = subprocess.run(
            ['git', '-C', str(repo_dir), 'log', '-1', '--format=%h%x00%ct%x00%s'],
            capture_output=True, text=True, timeout=5,
        )
        if log.returncode != 0 or not log.stdout.strip():
            return None
        parts = log.stdout.rstrip('\n').split('\x00', 2)
        if len(parts) < 3:
            return None
        try:
            committed_at = int(parts[1])
        except ValueError:
            committed_at = None
        return {
            'branch': _clean(branch, 48) or None,
            'sha': _clean(parts[0], 16),
            'at': committed_at,
            'subject': _clean(parts[2], FIELD_CAP),
        }
    except (OSError, subprocess.SubprocessError):
        return None


def parse_plan_step(text):
    """Extract the latest '## vX.Y.Z session N' heading and its latest '### ...' item.
    Returns None when no unambiguous session heading exists; never invents a total count."""
    if not text:
        return None
    last_h2 = None
    last_h3 = None
    for raw in str(text).splitlines():
        line = raw.strip()
        if line.startswith('## '):
            m = PLAN_H2_RE.match(line)
            if m:
                last_h2 = f'v{m.group(1)}, session {m.group(2)}'
                last_h3 = None
            else:
                # A newer non-session top-level section (e.g. a release summary) means we
                # shouldn't present an older session as the active step.
                last_h2 = None
                last_h3 = None
        elif last_h2 is not None and line.startswith('### '):
            m3 = PLAN_H3_RE.match(line)
            if m3:
                # Strip trailing parenthetical notes like "(cause: ...)" for brevity.
                item = re.sub(r'\s*\([^)]*\)\s*$', '', m3.group(1)).strip()
                last_h3 = _clean(item, 80) or None
    if not last_h2:
        return None
    out = {'step': last_h2}
    if last_h3:
        out['item'] = last_h3
    return out


def read_plan_step(status_md=STATUS_MD):
    try:
        text = Path(status_md).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    return parse_plan_step(text)


def read_pip_working(lxc_id=AGENTS_LXC, conv_id=PIP_CONVERSATION_ID, db_path=POCKET_DB):
    """Check whether PiP conversation has an active pi.* task in pocket.sqlite (read-only).
    Note: pocket.pip-follow stays 'running' permanently and pocket.schedule stays 'sleeping',
    so only kind LIKE 'pi.%' with status='running' indicates active model/tool work."""
    script = (
        "import json, sqlite3\n"
        f"c = sqlite3.connect('file:{db_path}?mode=ro', uri=True, timeout=2)\n"
        f"n = c.execute(\"SELECT COUNT(*) FROM tasks WHERE conversation_id=? AND kind LIKE 'pi.%' AND status='running'\", ({int(conv_id)},)).fetchone()[0]\n"
        "c.close()\n"
        "print(json.dumps({'working': bool(n)}))\n"
    )
    try:
        r = subprocess.run(
            ['pct', 'exec', str(lxc_id), '--', 'python3', '-c', script],
            capture_output=True, text=True, timeout=8,
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout.strip())
        if isinstance(data, dict) and isinstance(data.get('working'), bool):
            return data['working']
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def status():
    return {
        'observed_at': int(time.time()),
        'apk': parse_newest_apk(),
        'commit': read_last_commit(),
        'plan': read_plan_step(),
        'pip_conversation': PIP_CONVERSATION_ID,
        'pip_working': read_pip_working(),
    }


if __name__ == '__main__':
    print(json.dumps(status()))
