#!/bin/bash
# Nightly config backup (00:45, before vzdump and the 02:00 cloud backup, which uploads this folder as tag "configs").
# Router (GL.iNet sysupgrade backup: WireGuard keys, forwards, reservations), the C200 NAS (OpenWrt sysupgrade
# backup: fstab, the ksmbd user DB, the Btrfs boot scan and its hotplug hook, /etc/crontabs/root), Proxmox host
# config, Orange Pi (Uptime Kuma data, nebula-sync, its scripts and crontab). Keeps 14 of each locally.
# Root-only files: the C200 tarball holds password hashes, so it stays in this 0700 folder like the router's.
set -euo pipefail
D=/var/backups/homelab-configs
STAMP=$(date +%Y%m%d)
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10)
install -d -m 700 "$D"
fail=()

save() {  # save <name> <command producing a .tgz on stdout>
  local out="$D/$1-$STAMP.tgz"
  if bash -c "$2" > "$out.part" 2>/dev/null && tar -tzf "$out.part" >/dev/null 2>&1 && [ "$(stat -c %s "$out.part")" -gt 1024 ]; then
    chmod 600 "$out.part"; mv "$out.part" "$out"
    ls -1t "$D/$1"-*.tgz | tail -n +15 | xargs -r rm -f
  else
    rm -f "$out.part"; fail+=("$1")
  fi
}

save_metrics() {  # dashboard metrics.sqlite3 from LXC 104: consistent snapshot, gzipped, 14 kept
  local out="$D/dashboard-metrics-$STAMP.sqlite3.gz" tmpf="/tmp/hcb-metrics-$$.sqlite3"
  pct exec 104 -- rm -f /tmp/metrics-backup.sqlite3
  if pct exec 104 -- sqlite3 /var/lib/homelab-dashboard/metrics.sqlite3 ".backup /tmp/metrics-backup.sqlite3" 2>/dev/null \
     && pct pull "104:/tmp/metrics-backup.sqlite3" "$tmpf" 2>/dev/null \
     && [ "$(head -c 15 "$tmpf")" = "SQLite format 3" ] \
     && gzip -c "$tmpf" > "$out.part" && gunzip -t "$out.part" 2>/dev/null && [ "$(stat -c %s "$out.part")" -gt 1024 ]; then
    chmod 600 "$out.part"; mv "$out.part" "$out"
    ls -1t "$D"/dashboard-metrics-*.sqlite3.gz | tail -n +15 | xargs -r rm -f
  else
    rm -f "$out.part"; fail+=("dashboard-metrics")
  fi
  rm -f "$tmpf"
  pct exec 104 -- rm -f /tmp/metrics-backup.sqlite3
}

save router "${SSH[*]} root@192.168.0.1 'sysupgrade -b /tmp/homelab-cfg.tgz >/dev/null 2>&1 && cat /tmp/homelab-cfg.tgz; rm -f /tmp/homelab-cfg.tgz'"
save c200 "${SSH[*]} root@192.168.0.5 'sysupgrade -b /tmp/homelab-cfg.tgz >/dev/null 2>&1 && cat /tmp/homelab-cfg.tgz; rm -f /tmp/homelab-cfg.tgz'"
save proxmox "tar -czf - --ignore-failed-read --exclude=/root/.config/restic/gdrive.pass /etc/pve /etc/network/interfaces /etc/hosts /etc/fstab /etc/sysctl.d /etc/tmpfiles.d /etc/udev/rules.d /etc/rsyslog.d /etc/logrotate.d /etc/cron.d /etc/systemd/system /usr/local/bin /usr/local/sbin /root/.config /root/.ssh/config 2>/dev/null"
save orangepi "${SSH[*]} root@192.168.0.10 'crontab -l > /tmp/root.crontab 2>/dev/null; tar -czf - --ignore-failed-read /opt/uptime-kuma /opt/nebula-sync /etc/unbound /etc/pihole/pihole.toml /etc/pihole/hosts /etc/default/cpufrequtils /usr/lib/orangepi/orangepi-hardware-optimization /etc/sysctl.d /etc/systemd/system.conf.d /usr/local/bin/ddns-update.sh /usr/local/bin/dns-watchdog.sh /usr/local/bin/net-watchdog.sh /etc/systemd/system/net-watchdog.service /etc/systemd/system/net-watchdog.timer /usr/local/bin/kuma-ntfy-relay.py /etc/kuma-ntfy-relay /etc/systemd/system/kuma-ntfy-relay.service /etc/rsyslog.d /var/lib/kuma-ntfy-relay /etc/keepalived /etc/default/keepalived /tmp/root.crontab 2>/dev/null; rm -f /tmp/root.crontab'"
save pihole "pct exec 106 -- tar -czf - --ignore-failed-read /etc/pihole/pihole.toml /etc/pihole/hosts /etc/pihole/custom.list /etc/dnsmasq.d /etc/unbound /etc/keepalived /etc/default/keepalived 2>/dev/null"
save proxy "pct exec 115 -- tar -czf - -C /var/lib/caddy .local/share/caddy /etc/caddy 2>/dev/null"
save_metrics

if [ ${#fail[@]} -eq 0 ]; then date +%s > "$D/last_success"; else echo "failed: ${fail[*]}" >&2; exit 1; fi