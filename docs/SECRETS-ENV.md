# Dashboard credentials come from the environment

Changed 2026-12-01. Before this, `homelab-dashboard.py` on LXC 104 had nine API keys
and two web passwords written into its source. That file is the only copy of the
backend (`scripts/deploy.py` patches the live file in place; the repo holds no copy),
so the values were also in every deploy backup LXC 104 keeps.

## How it works now

| Piece | Where | What it holds |
| --- | --- | --- |
| `_sec(name)` | top of `/usr/local/bin/homelab-dashboard.py` | reads `os.environ`, empty string if unset |
| `EnvironmentFile=` | `/etc/systemd/system/homelab-dashboard.service.d/secrets.conf` | points at the env file |
| values | `/etc/homelab-dashboard/secrets.env` on LXC 104, `0600` root | `NAME=value`, one per line |
| source of truth | `/root/secrets/store.json.age` on LXC 116 | SOPS+age store, edited with `secret` |
| regeneration | `scripts/dash_secret_env.py` (run on LXC 116) | pipes values to LXC 104, restarts the service |

Names in use: `JELLYFIN_API_KEY`, `NETALERTX_API_KEY`, `ORANGEPI_WEB_PASSWORD`,
`PIHOLE_WEB_PASSWORD`, `PROWLARR_API_KEY`, `PROXMOX_API_TOKEN`, `READARR_API_KEY`,
`SABNZBD_API_KEY`, `SPEEDTEST_TRACKER_API_KEY`. A probe whose name is missing from
the store (for example `SONARR_API_KEY`, whose service is gone) reads an empty string
and reports down - the same result as a dead service, and no credential stored.

## To rotate a value

1. On LXC 116: `secret add <name>` (replaces the value in place, keeps the name).
2. `python3 scripts/dash_secret_env.py --install` - regenerates the env file on
   LXC 104 and restarts the service.
3. Check the dashboard renders and the card for that service is online.

## Rules

- Never write a credential into `homelab-dashboard.py`, `backend/backend_patch.py`,
  `index.html` or any file in this repo. Add the name to the store and read it with
  `_sec('NAME')`.
- `/etc/homelab-dashboard/secrets.env` is machine-local and must not be committed,
  copied into the repo, or printed.
- Still outside the store, and still in live config on LXC 104 (each one needs the
  same treatment, or a move into `secrets.env`): `ai.json`, `prowlarr.json`,
  `qwen.json`, `rdt.json`, `realdebrid.json`, `torbox.json` in
  `/etc/homelab-dashboard/`.

## Left behind on purpose, delete when happy

- `/usr/local/bin/homelab-dashboard.py.bak-20261201-env-secrets` on LXC 104 - the
  pre-change file, so the change is undoable. It still holds the old values.
- Every other copy under `/opt/homelab-dashboard/backups/`, `/opt/homepage/` and the
  older `homelab-dashboard.py.bak-*` had its values replaced with `<secret:name>`.
