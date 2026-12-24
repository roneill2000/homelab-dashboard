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
import sqlite3
import subprocess
import time
from pathlib import Path

APK_DIR = Path('/mnt/share/homelab/apk')
REPO_DIR = Path('/mnt/share/repos/iptv-android')
STATUS_MD = Path('/mnt/share/notes/reports/iptv-v130-status.md')
AGENTS_LXC = 116
PIP_CONVERSATION_ID = 126
POCKET_DB = '/root/.pi-pocket/pocket.sqlite'
IPTV_REPO_STR = '/mnt/share/repos/iptv-android'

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


def _replay_sessions(conn):
    """Replay pocket.sessions snapshot + JSON patch ops into {int(cid): {'title': ..., 'cwd': ...}}."""
    row = conn.execute(
        "SELECT id FROM documents WHERE kind='pocket.sessions' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row:
        return {}
    revs = conn.execute(
        "SELECT content FROM document_revisions WHERE document_id=? ORDER BY seq ASC",
        (row[0],),
    ).fetchall()
    items = {}
    for (content,) in revs:
        try:
            obj = json.loads(content)
        except (TypeError, ValueError):
            continue
        if isinstance(obj, dict) and isinstance(obj.get('items'), dict):
            items = {str(k): dict(v) for k, v in obj['items'].items() if isinstance(v, dict)}
        elif isinstance(obj, list):
            for op in obj:
                if not isinstance(op, list) or len(op) < 2 or not isinstance(op[1], list):
                    continue
                kind, path = op[0], op[1]
                if len(path) == 2 and path[0] == 'items':
                    cid = str(path[1])
                    if kind == 's' and len(op) >= 3 and isinstance(op[2], dict):
                        items[cid] = dict(op[2])
                    elif kind == 'd':
                        items.pop(cid, None)
                elif len(path) == 3 and path[0] == 'items':
                    cid, field = str(path[1]), str(path[2])
                    if cid in items and kind == 's' and len(op) >= 3:
                        items[cid][field] = op[2]
                    elif cid in items and kind == 'd':
                        items[cid].pop(field, None)
    out = {}
    for k, v in items.items():
        try:
            out[int(k)] = v
        except ValueError:
            pass
    return out


def _read_agent_meta(conn, conv_id):
    row = conn.execute(
        "SELECT r.content FROM documents d JOIN document_revisions r ON r.document_id=d.id "
        "WHERE d.owner_id=? AND d.kind='pi.agent' ORDER BY r.seq DESC LIMIT 1",
        (int(conv_id),),
    ).fetchone()
    if not row:
        return {}
    try:
        obj = json.loads(row[0])
        return obj if isinstance(obj, dict) else {}
    except (TypeError, ValueError):
        return {}


def _is_iptv_cwd(cwd):
    s = str(cwd or '').strip().rstrip('/')
    return s == IPTV_REPO_STR or s.startswith(IPTV_REPO_STR + '/')


def _is_iptv_title(title):
    return str(title or '').strip().upper().startswith('IPTV')


def detect_iptv_working(conn, pip_conv_id=PIP_CONVERSATION_ID):
    """Return {'working': bool, 'sessions': [{'title': ..., 'model': ...}]}.

    Matches any conversation with a running pi.* task that is either:
      - the PiP conversation (126), OR
      - working in /mnt/share/repos/iptv-android (from pi.agent or pocket.sessions), OR
      - titled starting with 'IPTV' (from pocket.sessions).
    Ignores pocket.pip-follow (stays running) and unrelated Pi sessions.
    """
    running = [
        int(r[0]) for r in conn.execute(
            "SELECT DISTINCT conversation_id FROM tasks WHERE kind LIKE 'pi.%' AND status='running'"
        ).fetchall()
    ]
    if not running:
        return {'working': False, 'sessions': []}
    sessions_meta = _replay_sessions(conn)
    matched = []
    for cid in sorted(running):
        smeta = sessions_meta.get(cid) or {}
        agent = _read_agent_meta(conn, cid)
        cwd = agent.get('cwd') or smeta.get('cwd') or ''
        title = _clean(smeta.get('title') or '', 80)
        if cid == int(pip_conv_id) or _is_iptv_cwd(cwd) or _is_iptv_title(title):
            model_obj = agent.get('model') if isinstance(agent.get('model'), dict) else {}
            model = _clean(model_obj.get('modelId') or '', 64)
            entry = {'title': title or ('PiP' if cid == int(pip_conv_id) else 'IPTV session')}
            if model:
                entry['model'] = model
            matched.append(entry)
    return {'working': bool(matched), 'sessions': matched}


def read_pip_working(lxc_id=AGENTS_LXC, conv_id=PIP_CONVERSATION_ID, db_path=POCKET_DB):
    """Run detect_iptv_working read-only inside LXC 116 against pocket.sqlite."""
    remote_code = (
        "import json, re, sqlite3\n"
        f"IPTV_REPO_STR = {IPTV_REPO_STR!r}\n"
        "def _clean(t, limit=80): return re.sub(r'[\\x00-\\x1f\\x7f]+', ' ', str(t or '')).strip()[:limit]\n"
        "def _replay_sessions(conn):\n"
        "  row = conn.execute(\"SELECT id FROM documents WHERE kind='pocket.sessions' ORDER BY id DESC LIMIT 1\").fetchone()\n"
        "  if not row: return {}\n"
        "  items = {}\n"
        "  for (content,) in conn.execute('SELECT content FROM document_revisions WHERE document_id=? ORDER BY seq ASC', (row[0],)).fetchall():\n"
        "    try: obj = json.loads(content)\n"
        "    except Exception: continue\n"
        "    if isinstance(obj, dict) and isinstance(obj.get('items'), dict):\n"
        "      items = {str(k): dict(v) for k, v in obj['items'].items() if isinstance(v, dict)}\n"
        "    elif isinstance(obj, list):\n"
        "      for op in obj:\n"
        "        if not isinstance(op, list) or len(op) < 2 or not isinstance(op[1], list): continue\n"
        "        k, p = op[0], op[1]\n"
        "        if len(p) == 2 and p[0] == 'items':\n"
        "          cid = str(p[1])\n"
        "          if k == 's' and len(op) >= 3 and isinstance(op[2], dict): items[cid] = dict(op[2])\n"
        "          elif k == 'd': items.pop(cid, None)\n"
        "        elif len(p) == 3 and p[0] == 'items':\n"
        "          cid, f = str(p[1]), str(p[2])\n"
        "          if cid in items and k == 's' and len(op) >= 3: items[cid][f] = op[2]\n"
        "          elif cid in items and k == 'd': items[cid].pop(f, None)\n"
        "  return {int(k): v for k, v in items.items() if k.isdigit()}\n"
        "def _agent(conn, cid):\n"
        "  r = conn.execute(\"SELECT r.content FROM documents d JOIN document_revisions r ON r.document_id=d.id WHERE d.owner_id=? AND d.kind='pi.agent' ORDER BY r.seq DESC LIMIT 1\", (cid,)).fetchone()\n"
        "  if not r: return {}\n"
        "  try: o = json.loads(r[0]); return o if isinstance(o, dict) else {}\n"
        "  except Exception: return {}\n"
        f"c = sqlite3.connect('file:{db_path}?mode=ro', uri=True, timeout=2)\n"
        "running = [int(r[0]) for r in c.execute(\"SELECT DISTINCT conversation_id FROM tasks WHERE kind LIKE 'pi.%' AND status='running'\").fetchall()]\n"
        "matched = []\n"
        "if running:\n"
        "  sm = _replay_sessions(c)\n"
        "  for cid in sorted(running):\n"
        "    s = sm.get(cid) or {}\n"
        "    a = _agent(c, cid)\n"
        "    cwd = str(a.get('cwd') or s.get('cwd') or '').strip().rstrip('/')\n"
        "    title = _clean(s.get('title') or '', 80)\n"
        f"    if cid == {int(conv_id)} or cwd == IPTV_REPO_STR or cwd.startswith(IPTV_REPO_STR + '/') or title.upper().startswith('IPTV'):\n"
        "      mo = a.get('model') if isinstance(a.get('model'), dict) else {}\n"
        "      m = _clean(mo.get('modelId') or '', 64)\n"
        f"      e = {{'title': title or ('PiP' if cid == {int(conv_id)} else 'IPTV session')}}\n"
        "      if m: e['model'] = m\n"
        "      matched.append(e)\n"
        "c.close()\n"
        "print(json.dumps({'working': bool(matched), 'sessions': matched}))\n"
    )
    try:
        r = subprocess.run(
            ['pct', 'exec', str(lxc_id), '--', 'python3', '-c', remote_code],
            capture_output=True, text=True, timeout=8,
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout.strip())
        if isinstance(data, dict) and isinstance(data.get('working'), bool):
            return data
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def status():
    pip_state = read_pip_working()
    return {
        'observed_at': int(time.time()),
        'apk': parse_newest_apk(),
        'commit': read_last_commit(),
        'plan': read_plan_step(),
        'pip_conversation': PIP_CONVERSATION_ID,
        'pip_working': pip_state['working'] if isinstance(pip_state, dict) else None,
        'active_sessions': pip_state.get('sessions', []) if isinstance(pip_state, dict) else [],
    }


if __name__ == '__main__':
    print(json.dumps(status()))
