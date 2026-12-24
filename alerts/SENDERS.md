# ntfy senders (inventory 21 October 2026)

All post to the same private ntfy.sh topic. Before adding an alert, check this list.

| Sender | Where | What it alerts on |
| --- | --- | --- |
| Proxmox notification system | `/etc/pve/notifications.cfg`, webhook target `Ntfy`, matcher `ntfy-matcher` (mode all) | Every Proxmox notification: backup job results, replication, package updates, fencing |
| homelab-health-watchdog | Proxmox `/usr/local/bin/homelab-health-watchdog.sh`, `homelab-watchdog.timer` every 3 min | Primary Pi-hole DNS (.11), secondary Pi-hole DNS on the Orange Pi (.10, also means Pi unreachable), DuckDNS mismatch, WireGuard server (LXC 117, ping .30), Proxmox root disk ≥85% |
| smart-notify | Proxmox `/usr/local/bin/smart-notify.sh` | Proxmox SMART warnings |
| fix-unraid-mount | Proxmox `/usr/local/bin/fix-unraid-mount.sh`, cron every 5 min | Proxmox → Unraid backup mount went stale and was remounted |
| Unraid notifications | Unraid `/boot/config/plugins/dynamix/notifications/agents/ntfy.sh` (normal, warning, alert on) | Array and parity events, disk usage warning 70% / critical 90%, disk temperature hot 60 °C / max 65 °C, Docker update notices, Unraid notices |
| Scrutiny | Unraid `appdata/scrutiny/config/scrutiny.yaml` `notify.urls` | Drive SMART failures |
| Uptime Kuma | Orange Pi, its only notification "ntfy via Orange Pi relay" - a webhook to kuma-ntfy-relay below (since 30 Oct 2026, replaces the direct "Ntfy Alert") - on all monitors (10) | Proxmox ping, Proxmox UI, Proxmox SMB 445, Unraid ping, Unraid UI, Unraid SMB 445, DuckDNS DNS, CTERA C200 ping, Stream (stream.lan) http x2 |
| ddns-update | Orange Pi `/usr/local/bin/ddns-update.sh`, cron every 5 min | Public IP changed, DuckDNS update failed |
| NetAlertX | LXC 102 `/opt/netalertx/data/config/app.conf` (`NTFY_RUN='on_notification'`, `NTFPRCS_INCLUDED_SECTIONS=['new_devices']`) | A device it has never seen joins 192.168.0.0/24. Turned on 21 Oct 2026; the 55 existing devices were marked known and connect/disconnect alerts are off. |
| homelab-alerts | Proxmox `/usr/local/bin/homelab-alerts`, timer every 5 min | Only gaps: stale/missing shares in LXCs, failed systemd units in LXCs, stopped Unraid Docker apps (except the GPU benchmark and the Minecraft server, which Ryan stops on purpose), Audiobookshelf or RdtClient not answering the dashboard port check (catches crash loops; `app:*`, 11 Nov 2026), Flash Smart (:8090, `basalt-down`), llama-server (:8080) or the KV-streaming 27B server (:8092, `kvllama-down`, 18 Nov 2026) down while the gaming PC is awake (the llama-servers only when no game is running), the GPU broker (:8000 /health, every AI client's one URL) not answering, failed update runs, speed tests older than 12 h, Google Drive backup older than 36 h (Proxmox job), Unraid snapshot on Google Drive older than 30 h, config backup (router / Proxmox host / Orange Pi) older than 36 h, Unraid SMART self-test failed or overdue, Homepage data stale, Orange Pi failed units, Uptime Kuma or nebula-sync stopped, Pi SD card ≥85%, Pi ≥75 °C, C200 drive temperature and fullness, and since 4 Dec 2026 the C200's drive health: mirror degraded (`c200-mirror`, critical), SMART failed or a pending/uncorrectable/reallocated sector (`c200-smart`), Btrfs device error counters (`c200-btrfs-errors`) and a monthly scrub that reported errors or has not finished in 40 days (`c200-scrub`). Since 9 Dec 2026 also runaway CPU hogs (`cpu-hog:proxmox` / `cpu-hog:unraid` / `cpu-hog:orangepi`): any process burning ≥70% of a core for 2 h straight, measured as CPU burned between consecutive 5-min runs on Proxmox (host or any LXC), Unraid and the Orange Pi - notify only, never killed; iptv-dvr (LXC 102 :8791, 21 Dec 2026): service down, low disk, or a recording that failed, was missed or was interrupted in the last 24 h (`dvr-down` / `dvr-low-disk` / `dvr-rec:<id>`) |

Configured but **off**: Speedtest Tracker ntfy (`ntfy_enabled=false`).
Not ntfy: Proxmox and Orange Pi crons each ping healthchecks.io every 15 min (separate dead-man tokens). Monitoring that never reaches ntfy: Proxmox `dns-health-check.timer` (every minute, probes both Pi-holes, logs to syslog for the syslog-monitor), `homelab-restore-test.timer` (monthly, 15th 10:00, samples restores from the Google Drive restic repo), LXC 104 `homelab-pc-log-chaser.timer`, Orange Pi `dns-watchdog.service` (restarts pihole-FTL after 5 consecutive local DNS failures; the Pi-hole is a replica, so this cannot take LAN DNS down) and `net-watchdog.service` (router+Proxmox unreachable 3x → NIC bounce, 6x → reboot; syslog only).

| homelab-digest | Proxmox `homelab-alerts --digest`, `homelab-digest.timer` 07:00 | One morning summary: backups (photos, Proxmox, Unraid, configs), storage, logs, internet, pending updates, SMART problems, active alerts, plus a two-sentence Ask Qwen note. Priority 2 when all good, 3 when something needs attention. Replaces the old "Backups OK" message. |
| homelab-cloud-backup | Proxmox `/usr/local/sbin/homelab-cloud-backup`, `homelab-cloud-backup.timer` daily 02:00 | Google Drive off-site backup: one message per failed run only (error trap; unreadable/wrong repository, restic errors), Priority 4 with the Ask AI button; staleness of a run that stopped firing is caught by homelab-alerts ("Google Drive backup older than 36 h") |
| homelab-why | Proxmox `homelab-why.service` on :8997 | Answers the **Ask AI** button on homelab-alerts notifications: asks Ask Qwen about that alert and posts "Why: <alert>". Only fires when you tap the button (phone on LAN or WireGuard). |
| homelab-weekly-update | Proxmox homelab-weekly-update.timer, Sat 07:30 | One summary after the weekly update run, or one "skipped" message. Failures also raise the existing updates-failed alert. |
| homelab-dashboard downloads | LXC 104 dashboard backend (`/usr/local/bin/homelab-dashboard.py`, download tick) | One message per download when it ends, not when the bytes land: "Added: <title>" (size in duration · folder, Priority 2, only once Jellyfin has the item) or "Download failed: <title>" with the reason the panel shows (Priority 3). A season grab sends one message for the whole grab ("10 files", or "8 of 10 files"). Silent for a download you stopped yourself, and the alert snooze never holds these. Click opens Downloads; `X-Sequence-ID: dl-<name>` means a retry's result replaces the failure. Topic and server live in LXC 104 `/etc/homelab-dashboard/ntfy.json` (0600); with no file, the feature is off. |

## Ask AI button (failures only, 23 Oct 2026)

Failure alerts carry the button; recoveries and info don't. homelab-why accepts `?key=` (homelab-alerts, cloud backup) or `?title=&detail=` (senders on other hosts).

| Sender | How |
| --- | --- |
| homelab-alerts | `down` alerts, `?key=` |
| homelab-cloud-backup | failures, `?key=cloud-backup` (title + run-log tail in details.json) |
| homelab-health-watchdog | `high` priority (ALERT:) messages |
| smart-notify | always |
| Unraid notifications | warning and alert levels |
| ddns-update (Orange Pi) | DDNS UPDATE FAILED only |
| Proxmox notifications | matcher `ntfy-fail-matcher` (severity error) → webhook `NtfyFail`, title only; other severities stay on `Ntfy` |

Not covered: Uptime Kuma and Scrutiny (no custom action support in their ntfy senders).

## Alert snooze (30 Oct 2026)

Quick actions → **Snooze alerts** (30 min, 2 h, 4 h) on the dashboard. State: LXC 104 `/var/lib/homelab-dashboard/maintenance.json`, read by senders at `GET http://192.168.0.2/api/maintenance` (fails open: no answer = not snoozed).

| Sender | During a snooze |
| --- | --- |
| homelab-alerts | New problems are held and alert on the first run after the snooze if still bad; recoveries still send |
| homelab-health-watchdog | Same (newly failed services are not recorded until the snooze ends) |
| Unraid notifications | Normal and warning notices are dropped (still in Unraid's own list); critical alerts still send |
| Uptime Kuma | through the relay: downs are held and sent when the snooze ends unless they recovered meanwhile (last known snooze end time, works while Proxmox reboots) |
| Everything else (Scrutiny, Proxmox notifications, NetAlertX, ddns-update) | Unaffected |

Backups of the patched scripts: `homelab-health-watchdog.sh.bak-20261030-snooze` (Proxmox), `ntfy.sh.bak-20261030-snooze` (Unraid agents).

## Tap to open, Snooze button, one notification per problem (30 Oct 2026)

homelab-alerts, the Proxmox watchdog and the Unraid ntfy agent set:

- `Click: homelab://view/<page>`: tapping the notification opens the Android app (v1.6+) on the matching page (homelab-alerts maps keys to pages in `PAGES`; the watchdog opens Services; Unraid opens Storage).
- A **Snooze 2 h** button on problem alerts (`http` action to `POST /api/action/maintenance` with `X-Dashboard-Action: 1`), next to Ask AI. Like Ask AI, it works only from the phone on home Wi-Fi or WireGuard.
- `X-Sequence-ID` from the alert key (homelab-alerts, watchdog): the recovery replaces the problem's notification instead of adding a second one.

The other three also open the app (30 Oct), each still sending every event once:

- **Uptime Kuma** (Orange Pi): its only notification is now a webhook to `kuma-ntfy-relay` on the same Pi (`alerts/kuma_ntfy_relay.py`, installed at `/usr/local/bin/kuma-ntfy-relay.py`, unit `kuma-ntfy-relay.service`, topic in `/etc/kuma-ntfy-relay/topic`, listens on the Docker bridge `172.17.0.1:8998`). The relay adds Click (Hosts; shares open Storage, DuckDNS opens Network), a per-monitor `X-Sequence-ID`, and Ask AI plus Snooze 2 h on downs. It stays on the Pi so a Proxmox outage still alerts. It honours the snooze with the last known end time (works while Proxmox reboots): downs are held and sent when the snooze ends unless they recovered meanwhile. Kuma DB backup `kuma.db.bak-20261030-relay`.
- **Scrutiny** (Unraid): the shoutrrr URL in `appdata/scrutiny/config/scrutiny.yaml` has `?click=homelab://view/storage&title=…&tags=floppy_disk` (backup `.bak-20261030-click`). Drive failures ignore the snooze, like critical Unraid alerts.
- **NetAlertX** (LXC 102): `NTFY_CUSTOM_HEADERS=['Click: homelab://view/network']` (backup `app.conf.bak-20261030-click`); its own Open Dashboard button stays.

The Android app's own 15-minute problem check is off by default since v1.6 (pref `app_alerts`). Backups: the relay files are in the Orange Pi config backup; Scrutiny and the Unraid agent are in unraid-restic (appdata, flash); NetAlertX in the LXC 102 vzdump.

## Tracked in git (sender audit, 10 Dec 2026)

Every live alert script was audited for hardcoded ntfy topics, tokens and WAN IPs. Clean scripts are
committed under `alerts/senders/` and byte-compared live-vs-repo by `homelab-update`
(`staged.drift` in `/api/fleet`, Proxmox-local only — no SSH per poll). After changing a tracked
script on the host, commit the new copy; the drift check then reports it until the repo matches.

| Sender | Live path | Repo path |
| --- | --- | --- |
| homelab-cloud-backup | Proxmox `/usr/local/sbin/homelab-cloud-backup` | `alerts/senders/proxmox/homelab-cloud-backup` |
| homelab-config-backup | Proxmox `/usr/local/sbin/homelab-config-backup` | `alerts/senders/proxmox/homelab-config-backup` |

Host-only (hardcoded ntfy topic or token; tracked only after the secret is externalized to a 0600
env/config file on the host): `homelab-health-watchdog.sh` and `smart-notify.sh` and
`fix-unraid-mount.sh` (Proxmox, topic in the script — the watchdog's `TOPIC=` is also read by
homelab-cloud-backup at runtime), `ddns-update.sh` (Orange Pi, DuckDNS token + topic), Unraid
`.../dynamix/notifications/agents/ntfy.sh` (topic in the script). homelab-alerts, homelab-why and
kuma-ntfy-relay were already tracked above.
