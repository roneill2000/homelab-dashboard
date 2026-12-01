#!/usr/bin/env python3
"""Push the dashboard's probe credentials to LXC 104 as an EnvironmentFile.

The dashboard backend (/usr/local/bin/homelab-dashboard.py on LXC 104) holds no
credential: every probe reads os.environ through _sec(). systemd loads the values
from /etc/homelab-dashboard/secrets.env (0600, root). This script regenerates that
file from the SOPS+age secret store, so a rotation on LXC 116 is one command away
from being live.

Run on LXC 116 (the host that holds the store and its age key):

    ssh proxmox                      # from LXC 116, .3 is reachable as 'proxmox'
    python3 scripts/dash_secret_env.py --names     # what the backend asks for
    python3 scripts/dash_secret_env.py --install   # regenerate + restart the service

Values never appear in this program's output, in argv, or in a local temp file:
they are piped over ssh straight into the target file. Files written on the target
are mode 0600.

Added 2026-12-01 with docs/SECRETS-ENV.md.
"""

import json
import re
import subprocess
import sys

STORE = '/root/secrets/store.json.age'
AGE_KEY = '/root/secrets/keys/age-agent'
TARGET = 'proxmox'                      # ssh alias: the Proxmox host
LXC = '104'
REMOTE_FILE = '/etc/homelab-dashboard/secrets.env'
SERVICE = 'homelab-dashboard.service'
LOCAL_LIVE = '/usr/local/bin/homelab-dashboard.py'   # read over ssh, on LXC 104


def wanted_names():
    """Every _sec('NAME') the backend asks for - the single source of truth."""
    out = subprocess.run(
        ['ssh', TARGET, 'pct', 'exec', LXC, '--', 'cat', LOCAL_LIVE],
        capture_output=True, text=True, timeout=60, check=True).stdout
    return sorted(set(re.findall(r"_sec\(['\"]([A-Z_]+)['\"]\)", out)))


def emit(want):
    """KEY=VALUE lines for the names in `want`, taken from the decrypted store."""
    dec = subprocess.run(
        ['sops', '--output-type', 'json', '-d', STORE],
        capture_output=True, text=True, timeout=60,
        env={'SOPS_AGE_KEY': open(AGE_KEY).read().strip(), 'PATH': '/usr/bin:/bin'})
    if dec.returncode:
        sys.exit('store did not decrypt: %s' % dec.stderr.strip()[:200])
    data = json.loads(dec.stdout)
    lines, have = [], set()
    for key, val in sorted(data.items()):
        name = key.upper().replace('-', '_')
        if name not in want:
            continue
        if any(c in val for c in '\n\r "') or '\\' in val:
            print('SKIP %s: value has a space or quote, handle by hand' % name,
                  file=sys.stderr)
            continue
        lines.append('%s=%s' % (name, val))
        have.add(name)
    for missing in sorted(set(want) - have):
        print('left unset (no such name in the store): %s' % missing, file=sys.stderr)
    return ('\n'.join(lines) + '\n').encode()


def install(payload):
    """Write the file on LXC 104 and restart the service."""
    remote = ('pct exec %s -- sh -c '
              '"umask 077; cat > %s && systemctl restart %s"' % (LXC, REMOTE_FILE, SERVICE))
    subprocess.run(['ssh', TARGET, remote], input=payload, check=True, timeout=120)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else '--names'
    want = wanted_names()
    if mode == '--names':
        print('\n'.join(want))
        return
    if mode == '--install':
        payload = emit(want)
        install(payload)
        print('wrote %s on LXC %s (%d values) and restarted %s'
              % (REMOTE_FILE, LXC, payload.count(b'\n'), SERVICE))
        return
    sys.exit('usage: %s --names | --install' % sys.argv[0])


if __name__ == '__main__':
    main()
