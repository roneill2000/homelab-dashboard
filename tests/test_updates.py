"""Update runner and proxy regressions; nothing here touches a real host."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'updates'))
import homelab_update as u
import update_proxy as proxy
import pc_net as net
from backend_patch import patch_updates


class HelperTests(unittest.TestCase):
    def test_order_puts_dns_dashboard_and_glances_last(self):
        ids = ['lxc:104', 'lxc:106', 'docker:Glances', 'lxc:103', 'docker:Jellyfin']
        self.assertEqual([i['id'] for i in u.order([{'id': x} for x in ids])],
                         ['docker:Jellyfin', 'lxc:103', 'lxc:106', 'docker:Glances', 'lxc:104'])

    def test_parsers(self):
        self.assertEqual(u.parse_pct_list('VMID Status Lock Name\n103 running kasm\n110 stopped   win\n'),
                         [dict(vmid=103, status='running', name='kasm'), dict(vmid=110, status='stopped', name='win')])
        self.assertEqual(u.parse_docker_ps('Minecraft|itzg/minecraft-server|running\nJ|ghcr.io/a/b:1.2|exited')[0]['image'],
                         'itzg/minecraft-server:latest')

    def test_docker_pending_unknown_without_digests(self):
        status = {'a:latest': dict(local='sha256:1', remote='sha256:2'), 'b:latest': dict(local='sha256:1', remote='sha256:1'),
                  'c:latest': dict(local='sha256:1', remote=None)}
        self.assertEqual([u.docker_pending(status, i) for i in ('a:latest', 'b:latest', 'c:latest', 'd:latest')],
                         [True, False, None, None])

    def test_old_snapshots_keep_newest_only(self):
        listing = '`-> preupd_202610190300 ...\n `-> preupd_202610201300 ...\n `-> manual_before_x\n current'
        self.assertEqual(u.old_snapshots(listing, 'preupd_202610201300'), ['preupd_202610190300'])


class HealthParseTests(unittest.TestCase):
    def test_probe_output(self):
        self.assertEqual(u.parse_guest_health('U\nM stale /mnt/UNRAID\nM ok /mnt/NAS\nM missing /mnt/x y'),
                         dict(failed_units=[], mounts=[dict(path='/mnt/UNRAID', state='stale'), dict(path='/mnt/NAS', state='ok'),
                                                        dict(path='/mnt/x y', state='missing')]))
        self.assertEqual(u.parse_guest_health('U tmp.mount a.timer')['failed_units'], ['tmp.mount', 'a.timer'])
        self.assertIsNone(u.parse_guest_health('garbage')['failed_units'])


class DockerRollbackTests(unittest.TestCase):
    def test_pull_happens_before_update_container_so_old_image_survives(self):
        calls = []
        def fake(cmd, timeout=120, check=False):
            calls.append(cmd)
            if cmd.startswith("docker inspect -f '{{.Image}}'"):
                return 0, 'sha256:old\n'
            if cmd.startswith("docker inspect"):
                return 0, 'true||sha256:new'
            return 0, ''
        run = SimpleNamespace(save=lambda: None, log=lambda t: None)
        item = dict(id='docker:Jellyfin', name='Jellyfin', kind='Docker', image='jellyfin/jellyfin:latest')
        with patch.object(u, 'unraid', side_effect=fake):
            u.update_docker(run, item)
        i_tag = next(i for i, c in enumerate(calls) if c.startswith('docker tag sha256:old homelab-rollback/jellyfin:pre-update'))
        i_pull = next(i for i, c in enumerate(calls) if c.startswith('docker pull jellyfin/jellyfin:latest'))
        i_update = next(i for i, c in enumerate(calls) if 'update_container' in c)
        self.assertLess(i_tag, i_pull); self.assertLess(i_pull, i_update)
        self.assertEqual(item['detail'], 'Updated · previous image kept')

    def test_failed_pull_stops_before_recreate(self):
        def fake(cmd, timeout=120, check=False):
            if cmd.startswith('docker pull'): return 1, 'denied'
            return 0, 'sha256:old'
        item = dict(id='docker:X', name='X', kind='Docker', image='x:latest')
        with patch.object(u, 'unraid', side_effect=fake) as un:
            with self.assertRaises(RuntimeError):
                u.update_docker(SimpleNamespace(save=lambda: None, log=lambda t: None), item)
        self.assertFalse(any('update_container' in c.args[0] for c in un.call_args_list))


class WakeTests(unittest.TestCase):
    def test_magic_packet_and_guard(self):
        sent = []
        class Sock:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def setsockopt(self, *a): pass
            def sendto(self, data, addr): sent.append((data, addr))
        with patch.object(net.socket, 'socket', Sock):
            proxy.wake_pc()
        self.assertEqual(len(sent[0][0]), 102)
        self.assertEqual(sent[0][0][:6], b'\xff' * 6)
        self.assertEqual(sent[0][0][6:12], bytes.fromhex('345a6001a19a'))
        codes = []
        h = SimpleNamespace(path='/api/action/wake-pc', headers={'Host': '192.168.0.2', 'Content-Length': '0'}, wfile=io.BytesIO(),
                            send_response=codes.append, send_header=lambda *a: None, end_headers=lambda: None)
        with patch.object(proxy, 'wake_pc') as w:
            self.assertTrue(proxy.handle(h, post=True))
        self.assertEqual(codes, [403]); w.assert_not_called()
        for awake, sends in ((True, False), (False, True)):  # an awake PC is not sent another wake signal
            codes.clear(); out = io.BytesIO()
            h = SimpleNamespace(path='/api/action/wake-pc', headers={'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Content-Length': '0'}, wfile=out,
                                send_response=codes.append, send_header=lambda *a: None, end_headers=lambda: None)
            with patch.object(proxy, 'wake_pc') as w, patch.object(proxy, 'pc_awake', return_value=awake), patch.object(proxy, 'sleep_pc', return_value={'ok': True, 'cancelled': True}) as sl:
                proxy.handle(h, post=True)
            self.assertEqual((codes, w.called, json.loads(out.getvalue()).get('already', False)), ([200], sends, awake))
            if awake:  # Wake on an awake PC cancels a pending sleep countdown
                sl.assert_called_once_with(command='cancel'); self.assertIs(json.loads(out.getvalue())['cancelled_sleep'], True)


class SleepTests(unittest.TestCase):
    def post(self, headers, body=b'{}'):
        codes = []
        h = SimpleNamespace(path='/api/action/sleep-pc', headers={'Content-Length': str(len(body)), **headers}, rfile=io.BytesIO(body),
                            wfile=io.BytesIO(), send_response=codes.append, send_header=lambda *a: None, end_headers=lambda: None)
        with patch.object(proxy, 'sleep_pc', return_value={'ok': True}) as s, patch.object(proxy, 'pc_awake', return_value=self.awake):
            self.assertTrue(proxy.handle(h, post=True))
        return codes, s

    awake = True

    def test_already_asleep_is_success_without_contacting_the_pc(self):
        self.awake = False
        codes, s = self.post({'Host': '192.168.0.2', 'X-Dashboard-Action': '1'})
        self.assertEqual(codes, [200]); s.assert_not_called()

    def test_guard_and_force_flag(self):
        codes, s = self.post({'Host': '192.168.0.2'}); self.assertEqual(codes, [403]); s.assert_not_called()
        ok = {'Host': '192.168.0.2', 'X-Dashboard-Action': '1'}
        codes, s = self.post(ok); self.assertEqual(codes, [200]); s.assert_called_once_with(force=False)
        codes, s = self.post(ok, b'{"force": true}'); s.assert_called_once_with(force=True)
        codes, s = self.post(ok, b'{"force": "yes"}'); s.assert_called_once_with(force=False)


class FleetCacheTests(unittest.TestCase):
    def test_answers_from_cache_and_refreshes_in_background(self):
        import threading, time as t
        proxy.FLEET.clear(); proxy.FLEET.update(at=0, body=None)
        gate = threading.Event(); calls = []
        def remote(cmd, timeout=15):
            calls.append(cmd)
            if len(calls) > 1: gate.wait(2)
            return {'n': len(calls)}
        with patch.object(proxy, 'remote', side_effect=remote):
            self.assertEqual(proxy.fleet()['n'], 1)                 # first call waits for the probe
            self.assertEqual(proxy.fleet()['n'], 1); self.assertEqual(len(calls), 1)  # fresh: cached
            proxy.FLEET['at'] -= 120
            started = t.time(); old = proxy.fleet()
            self.assertEqual(old['n'], 1); self.assertLess(t.time() - started, 0.5)   # stale: old copy at once
            self.assertEqual(old['checked_at'], int(proxy.FLEET['at']))
            proxy.fleet(); gate.set()
            for _ in range(50):
                if proxy.FLEET['body']['n'] == 2: break
                t.sleep(0.02)
        self.assertEqual(len(calls), 2)                              # one background refresh, not one per request
        self.assertEqual(proxy.FLEET['body']['n'], 2)


class FleetLoopTests(unittest.TestCase):
    def test_one_cycle_refreshes_fleet_and_events_then_sleeps(self):
        class Stop(Exception): pass
        proxy.FLEET.clear(); proxy.FLEET.update(at=0, body=None); proxy.EVENTS.clear(); proxy.EVENTS.update(at=0, body=None)
        calls, naps = [], []
        def sleep(s): naps.append(s); raise Stop
        with patch.object(proxy, 'remote', side_effect=lambda cmd, timeout=15: calls.append(cmd) or {'cloud_backup': {'running': False}}), \
             patch.object(proxy.time, 'sleep', side_effect=sleep), \
             patch.object(proxy.threading, 'Thread') as thread:
            with self.assertRaises(Stop): proxy._fleet_loop()
        self.assertEqual(calls, ['health'])
        self.assertEqual(proxy.FLEET['body'], {'cloud_backup': {'running': False}})
        thread.assert_called_once()                      # events refresh handed to a background thread
        self.assertEqual(naps, [50])

    def test_starts_once_and_only_on_the_dashboard_host(self):
        proxy._LOOP['started'] = False
        with patch.object(proxy.threading, 'Thread') as thread, patch('os.path.exists', return_value=False):
            self.assertFalse(proxy.start_fleet_loop())
        with patch.object(proxy.threading, 'Thread') as thread, patch('os.path.exists', return_value=True):
            self.assertTrue(proxy.start_fleet_loop()); self.assertFalse(proxy.start_fleet_loop())
        thread.assert_called_once()
        proxy._LOOP['started'] = False

class PiTests(unittest.TestCase):
    def test_parse_pi_extra(self):
        info = u.parse_pi_extra('C 123\nS 1.15 1.09 1.04|484|981|51092|5|600000|Ubuntu 26.04.1 LTS|6.1.31-sun50iw9|active|4\n'
                                'D uptime-kuma|running|Up 6 days (healthy)|louislam/uptime-kuma:2.5.0\nD nebula-sync|exited|Exited (1)|x')
        self.assertEqual(info['ram_pct'], 49.3); self.assertEqual(info['temp_c'], 51.1); self.assertEqual(info['disk_pct'], 5)
        self.assertEqual(info['pihole'], 'active'); self.assertEqual(info['cpu'], 12.3); self.assertEqual(info['load'], [1.15, 1.09, 1.04])
        self.assertEqual([c['state'] for c in info['containers']], ['running', 'exited'])

    def test_pi_update_refused_when_primary_dns_down(self):
        run = SimpleNamespace(save=lambda: None, log=lambda t: None)
        with patch.object(u, 'sh', return_value=(9, 'timed out')), patch.object(u, 'pi') as pi:
            with self.assertRaises(RuntimeError):
                u.update_pi(run, dict(id=u.PI_ID, name='orangepi', kind='Pi'))
            pi.assert_not_called()


class C200Tests(unittest.TestCase):
    # Recorded from the live CTERA C200 (OpenWrt 25.12.6) with C200_SH on 4 Dec 2026.
    LIVE = ('U 26984.81\nL 0.00 0.00 0.05\nR 58068|1026240\nD 6\n'
            'H d0018300.thermal||temp1|71826\nH drivetemp|sda |temp1|51000\n'
            'H drivetemp|sdb |temp1|49000\nH nct7802||temp4|47000\n')
    # The drive-health half of the same probe (SPEC-c200-health-20261204), also recorded live on 4 Dec 2026.
    HEALTH = ('V ' + ';'.join(f'[/dev/{d}].{c}    0' for d in ('sda', 'sdb')
                              for c in ('write_io_errs', 'read_io_errs', 'flush_io_errs', 'corruption_errs',
                                        'generation_errs')) + '\n'
              "W Label: 'data'  uuid: be71c5fb;\tTotal devices 2 FS bytes used 305.62GiB;"
              '\tdevid    1 size 2.73TiB used 308.03GiB path /dev/sda;\tdevid    2 size 2.73TiB used 308.03GiB '
              'path /dev/sdb;\nX ok\n'
              'Y UUID:             be71c5fb;\tno stats available;Total to scrub:   611.23GiB;'
              'Rate:             0.00B/s;Error summary:    no errors found;\n')

    def noscrub(self):
        """The health block without its scrub line, so a test can add one `btrfs scrub status` shape of its own."""
        return self.HEALTH.split('Y ')[0]

    @staticmethod
    def scrub(start=None, status=None, errors='no errors found'):
        """A `btrfs scrub status /mnt/data` line in the field layout btrfs-progs 6.11 prints."""
        fields = ['UUID:             be71c5fb']
        fields += [f'Scrub started:    {start}'] if start else []
        fields += [f'Status:           {status}'] if status else []
        fields += ['Duration:         0:35:32', 'Total to scrub:   611.23GiB', 'Rate:             1.29GiB/s',
                   f'Error summary:    {errors}']
        return 'Y ' + ';'.join(fields) + '\n'

    @staticmethod
    def smart(device, health='SMART overall-health self-assessment test result: PASSED', reallocated=0, hours=1000,
              pending=0, uncorrectable=0):
        """The lines C200_SH greps out of `smartctl -n standby -H -A`, in the table's real column layout."""
        row = lambda i, name, raw: f'{i:>4} {name:<24} 0x0033   100   100   005    Pre-fail  Always       -       {raw}'
        return ''.join(f'S {device}|{line}\n' for line in
                       (health, row(5, 'Reallocated_Sector_Ct', reallocated), row(9, 'Power_On_Hours', hours),
                        row(197, 'Current_Pending_Sector', pending), row(198, 'Offline_Uncorrectable', uncorrectable))
                       if line)

    def test_parse_c200_reads_every_sensor(self):
        info = u.parse_c200(self.LIVE)
        self.assertEqual(info['uptime_s'], 26984.81)
        self.assertEqual(info['load'], [0.0, 0.0, 0.05])
        self.assertEqual(info['ram_pct'], 5.7)
        self.assertEqual(info['disk_pct'], 6.0)
        self.assertEqual((info['sda_temp_c'], info['sdb_temp_c'], info['max_hdd_temp_c']), (51.0, 49.0, 51.0))
        self.assertEqual((info['board_temp_c'], info['soc_temp_c']), (47.0, 71.8))

    def test_parse_c200_keeps_missing_sensors_none_and_hdd_max_on_one_drive(self):
        info = u.parse_c200('U 100\nL 1 1 1\nD 84\nH drivetemp|sda |temp1|58000\n')  # no sdb, no board, no SoC
        self.assertEqual(info['sda_temp_c'], 58.0)
        self.assertIsNone(info['sdb_temp_c'])
        self.assertEqual(info['max_hdd_temp_c'], 58.0)   # one drive still gives the maximum
        self.assertIsNone(info['board_temp_c'])
        self.assertIsNone(info['soc_temp_c'])
        self.assertEqual(info['ram_pct'], None)
        self.assertEqual(info['disk_pct'], 84.0)

    def test_parse_c200_falls_back_to_probe_order_without_the_device_link(self):
        info = u.parse_c200('H drivetemp||temp1|53000\nH drivetemp||temp1|50000\n')
        self.assertEqual((info['sda_temp_c'], info['sdb_temp_c']), (53.0, 50.0))

    def test_parse_c200_drops_bogus_sensor_values(self):
        # A sensor in the wrong scale or not yet initialised must not become a reading (53000000 m°C = 53000 °C).
        info = u.parse_c200('H drivetemp|sda |temp1|53000000\nH drivetemp|sdb |temp1|-120000\nH nct7802||temp4|nope\n')
        empty = u.parse_c200('')
        self.assertEqual({k: empty[k] for k in ('uptime_s', 'load', 'ram_pct', 'disk_pct', 'sda_temp_c', 'sdb_temp_c',
                                                'max_hdd_temp_c', 'board_temp_c', 'soc_temp_c')},
                         dict(uptime_s=None, load=None, ram_pct=None, disk_pct=None, sda_temp_c=None, sdb_temp_c=None,
                              max_hdd_temp_c=None, board_temp_c=None, soc_temp_c=None))
        self.assertEqual(empty['drives']['sda']['verdict'], 'unknown')
        self.assertEqual(empty['mirror'], dict(devices=None, missing=None, degraded=None))
        self.assertEqual(empty['scrub'], dict(last_at=None, status=None, errors=None))
        self.assertIsNone(info['sda_temp_c'])
        self.assertIsNone(info['sdb_temp_c'])
        self.assertIsNone(info['board_temp_c'])

    def test_parse_c200_reads_healthy_drives_mirror_and_no_scrub(self):
        info = u.parse_c200(self.LIVE + self.smart('sda', reallocated=0, hours=39958) +
                            self.smart('sdb', reallocated=0, hours=7207) + self.HEALTH)
        self.assertEqual(info['drives']['sda'], dict(smart_ok=True, reallocated=0, pending=0, uncorrectable=0,
                                                     hours=39958, btrfs_errors=0, verdict='healthy'))
        self.assertEqual(info['drives']['sdb']['hours'], 7207)
        self.assertEqual(info['mirror'], dict(devices=2, missing=False, degraded=False))
        self.assertEqual(info['scrub'], dict(last_at=None, status=None, errors=0))   # btrfs: no stats available

    def test_parse_c200_standby_reports_nothing_rather_than_zero(self):
        # smartctl -n standby on a spun-down disk exits without a reading: the probe then has no S lines at all.
        info = u.parse_c200(self.LIVE + self.HEALTH)
        self.assertEqual(info['drives']['sda'], dict(smart_ok=None, reallocated=None, pending=None, uncorrectable=None,
                                                     hours=None, btrfs_errors=0, verdict='unknown'))
        self.assertEqual(info['drives']['sdb']['verdict'], 'unknown')

    def test_parse_c200_reads_a_failed_drive_and_its_counters(self):
        bad = self.smart('sda', health='SMART overall-health self-assessment test result: FAILED!', reallocated=2,
                         pending=3, uncorrectable=1, hours=39958)
        info = u.parse_c200(self.LIVE + bad + self.smart('sdb', hours=7207) + self.HEALTH)
        self.assertEqual(info['drives']['sda'], dict(smart_ok=False, reallocated=2, pending=3, uncorrectable=1,
                                                     hours=39958, btrfs_errors=0, verdict='failing'))
        self.assertEqual(info['drives']['sdb']['verdict'], 'healthy')

    def test_parse_c200_warns_on_counters_while_smart_still_passes(self):
        info = u.parse_c200(self.LIVE + self.smart('sda', pending=1) + self.smart('sdb') + self.HEALTH)
        self.assertEqual(info['drives']['sda']['verdict'], 'warning')
        self.assertTrue(info['drives']['sda']['smart_ok'])
        # A reallocated count at or below the baseline is not a warning; one above is.
        self.assertEqual(u.c200_verdict(dict(smart_ok=True, reallocated=u.C200_REALLOC_BASELINE)), 'healthy')
        self.assertEqual(u.c200_verdict(dict(smart_ok=True, reallocated=u.C200_REALLOC_BASELINE + 1)), 'warning')

    def test_parse_c200_reads_a_missing_mirror_device_and_a_degraded_mount(self):
        shown = self.HEALTH.replace('Total devices 2', 'Total devices 1').replace(
            '\tdevid    2 size 2.73TiB used 308.03GiB path /dev/sdb;', '\tdevid    2 size 0B used 0B path missing;')
        counters = self.HEALTH.split('\n')[0][2:].split(';')   # sda's five counters, then sdb's
        stats = 'V ' + ';'.join(counters[:5]) + '\n'             # a missing half reports no counters at all
        info = u.parse_c200(self.LIVE + self.smart('sda', hours=39958) + stats + shown.split('\n', 1)[1]
                            .replace('X ok', 'X degraded'))
        self.assertEqual(info['mirror'], dict(devices=1, missing=True, degraded=True))
        self.assertEqual(info['drives']['sda']['btrfs_errors'], 0)
        self.assertIsNone(info['drives']['sdb']['btrfs_errors'])   # no counters for it: unknown, not zero

    def test_parse_c200_reads_a_finished_scrub_and_its_error_count(self):
        # btrfs-progs 6.11 prints "Scrub started:    %s" from ctime(); the two spaces before a single-digit day are real.
        done = self.scrub(start='Fri Dec  4 02:30:12 2026', status='finished',
                          errors='read:2 write:0 flush:0 corruption:1 checksum:0 generation:0')
        info = u.parse_c200(self.LIVE + self.smart('sda') + self.smart('sdb') + self.noscrub() + done)
        self.assertEqual(info['scrub']['status'], 'finished')
        self.assertEqual(info['scrub']['errors'], 3)   # the summary's numbers are the error counts
        self.assertEqual(info['scrub']['last_at'],
                         int(time.mktime(time.strptime('Fri Dec 4 02:30:12 2026', u.C200_SCRUB_TIME))))

    def test_parse_c200_reads_a_scrub_in_progress(self):
        running = self.scrub(start='Fri Dec  4 02:30:12 2026', status='in progress')
        info = u.parse_c200(self.LIVE + self.smart('sda') + self.smart('sdb') + self.noscrub() + running)
        self.assertEqual(info['scrub'], dict(last_at=int(time.mktime(time.strptime('Fri Dec 4 02:30:12 2026',
                                                                                   u.C200_SCRUB_TIME))),
                                             status='in progress', errors=0))

    def test_c200_probe_failure_is_offline_and_never_raises(self):
        for rc, probe in ((124, 'timed out after 12s'), (255, 'ssh: connect to host 192.168.0.5 port 22: No route to host'), (0, '')):
            with self.subTest(rc=rc), patch.object(u, 'c200', return_value=(rc, probe)), \
                 patch.object(u, 'sh', return_value=(0, '')), patch.object(u, 'pi', return_value=(1, '')), \
                 patch.object(u, 'unraid', return_value=(255, 'ssh refused')), \
                 patch.object(u, 'cloud_backup_status', return_value={}):
                out = u.health()
            self.assertEqual(out['c200'], dict(name='c200', ip='192.168.0.5', online=False, error='Probe failed'))


class C200SmartCacheTests(unittest.TestCase):
    """The cache rule inside C200_SH: a drive fault must replace the cached reading, and only a standby or an
    unreadable device may keep it. Runs the probe's real shell string under sh against a stub smartctl."""

    PASSED = ('SMART overall-health self-assessment test result: PASSED\n'
              '  5 Reallocated_Sector_Ct   0x0033   100   100   005    Pre-fail  Always       -       0\n'
              '  9 Power_On_Hours          0x0012   095   095   000    Old_age   Always       -       1111\n')
    FAILING = PASSED.replace('PASSED', 'FAILED!').replace('1111', '4242')
    STANDBY = 'Device is in STANDBY mode, exit(2)\n'

    def probe(self, exit_code, output, cached=None):
        """Run C200_SH with a stub smartctl that exits `exit_code` and prints `output`. `cached` seeds the
        hour-old reading the probe would otherwise refresh. Returns parse_c200's view of the probe's output."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stub = root / 'smartctl'
            stub.write_text("#!/bin/sh\ncat <<'STUBEND'\n" + output + "\nSTUBEND\nexit " + str(exit_code) + "\n")
            stub.chmod(0o755)
            script = u.C200_SH.replace('/tmp/c200-smart-', str(root / 'c200-smart-'))
            self.assertIn(str(root / 'c200-smart-'), script)   # the probe really writes into the temp dir
            if cached is not None:
                cache = root / 'c200-smart-sda.txt'
                cache.write_text(cached)
                old = int(time.time()) - 7200                  # past the hour the probe caches a reading for
                os.utime(cache, (old, old))
            done = subprocess.run(['sh', '-c', script], capture_output=True, text=True, timeout=60,
                                  env=dict(os.environ, PATH=f'{root}{os.pathsep}{os.environ["PATH"]}'))
            return u.parse_c200(done.stdout)

    def test_a_failing_drive_replaces_the_cached_passed_reading(self):
        # Exit bit 3 (8, DISK FAILING) is a real fault. Throwing the new output away here left a drive that had
        # started failing reporting the hour-old PASSED for up to an hour.
        parsed = self.probe(8, self.FAILING, cached=self.PASSED)
        self.assertFalse(parsed['drives']['sda']['smart_ok'])
        self.assertEqual(parsed['drives']['sda']['verdict'], 'failing')
        self.assertEqual(parsed['drives']['sda']['hours'], 4242)   # the new reading, not the cached 1111

    def test_other_fault_bits_are_promoted_too(self):
        for code in (4, 32, 64, 128, 12):
            with self.subTest(rc=code):
                parsed = self.probe(code, self.FAILING, cached=self.PASSED)
                self.assertFalse(parsed['drives']['sda']['smart_ok'])
                self.assertEqual(parsed['drives']['sda']['verdict'], 'failing')

    def test_a_clean_read_is_cached_and_reported(self):
        parsed = self.probe(0, self.PASSED)
        self.assertTrue(parsed['drives']['sda']['smart_ok'])
        self.assertEqual(parsed['drives']['sda']['hours'], 1111)
        self.assertEqual(parsed['drives']['sda']['verdict'], 'healthy')

    def test_standby_keeps_the_last_reading_and_invents_nothing(self):
        kept = self.probe(2, self.STANDBY, cached=self.PASSED)
        self.assertTrue(kept['drives']['sda']['smart_ok'])       # bit 2: no reading, so the cache survives
        self.assertEqual(kept['drives']['sda']['hours'], 1111)
        cold = self.probe(2, self.STANDBY)
        self.assertIsNone(cold['drives']['sda']['smart_ok'])     # and a cold cache stays Unknown, never PASSED
        self.assertEqual(cold['drives']['sda']['verdict'], 'unknown')

    def test_a_cli_error_is_not_a_drive_fault(self):
        parsed = self.probe(1, 'smartctl: Unknown argument\n', cached=self.PASSED)
        self.assertTrue(parsed['drives']['sda']['smart_ok'])
        self.assertEqual(parsed['drives']['sda']['verdict'], 'healthy')

    def test_a_fault_that_prints_no_health_line_keeps_the_cache_rather_than_guessing(self):
        # Nothing to parse in the new output, so the last reading stands; the drive is not called failing.
        parsed = self.probe(64, 'smartctl: Unable to read SMART Attributes Data Structure\n', cached=self.PASSED)
        self.assertTrue(parsed['drives']['sda']['smart_ok'])
        self.assertEqual(parsed['drives']['sda']['hours'], 1111)


class SshGateTests(unittest.TestCase):
    def test_only_three_commands_reach_the_runner(self):
        for cmd in ('run-update', 'status; rm -rf /', 'bash', '', 'health; id'):
            with patch.dict('os.environ', {'SSH_ORIGINAL_COMMAND': cmd}), patch.object(u, 'spawn') as spawn, \
                 patch.object(u, 'run_job') as job, patch('sys.stdout', new=io.StringIO()):
                self.assertEqual(u.main(['x', 'ssh']), 2)
                spawn.assert_not_called(); job.assert_not_called()
        with patch.dict('os.environ', {'SSH_ORIGINAL_COMMAND': 'start'}), \
             patch.object(u, 'spawn', return_value={'ok': True}) as spawn, patch('sys.stdout', new=io.StringIO()):
            self.assertEqual(u.main(['x', 'ssh']), 0)
            spawn.assert_called_once_with('update')


class RunTests(unittest.TestCase):
    def run_with(self, items, update):
        run = SimpleNamespace(state={'items': items}, save=lambda: None, log=lambda t: None)
        with patch.object(u, 'busy_reasons', return_value=[]), patch.object(u, 'run_check'), \
             patch.object(u, 'update_lxc', side_effect=update), patch.object(u, 'update_docker', side_effect=update):
            try:
                u.run_update(run)
            except Exception as exc:
                return exc
        return None

    def test_first_failure_stops_the_rest_with_rollback_hint(self):
        items = [dict(id='lxc:103', vmid=103, name='kasm', kind='LXC', state='pending'),
                 dict(id='lxc:105', vmid=105, name='speed', kind='LXC', state='pending'),
                 dict(id='lxc:113', vmid=113, name='memos', kind='LXC', state='current')]
        def update(run, item):
            item['snapshot'] = 'preupd_202610201300'
            raise RuntimeError('apt-get upgrade exited 100')
        self.assertIsInstance(self.run_with(items, update), RuntimeError)
        self.assertEqual(items[0]['state'], 'failed')
        self.assertEqual(items[0]['rollback'], 'Roll back: pct rollback 103 preupd_202610201300')
        self.assertEqual(items[1]['state'], 'not started')
        self.assertEqual(items[2]['state'], 'current')

    def test_busy_host_refuses_before_any_change(self):
        run = SimpleNamespace(state={'items': []}, save=lambda: None, log=lambda t: None)
        with patch.object(u, 'busy_reasons', return_value=['Qwen is running']), patch.object(u, 'run_check') as check:
            with self.assertRaises(u.Refused):
                u.run_update(run)
            check.assert_not_called()


class ProxyTests(unittest.TestCase):
    def call(self, headers, body=b'{"action":"start"}'):
        codes = []
        h = SimpleNamespace(path='/api/updates', headers={'Content-Length': str(len(body)), **headers},
                            rfile=io.BytesIO(body), wfile=io.BytesIO(), connection=SimpleNamespace(settimeout=lambda t: None),
                            send_response=codes.append, send_header=lambda *a: None, end_headers=lambda: None)
        with patch.object(proxy, 'remote', return_value={'ok': True}) as remote:
            self.assertTrue(proxy.handle(h, post=True))
        return codes, remote

    def test_cross_site_and_bad_actions_never_reach_proxmox(self):
        for headers in ({'Host': '192.168.0.2'}, {'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Origin': 'http://evil.example'}):
            codes, remote = self.call(headers)
            self.assertEqual(codes, [403]); remote.assert_not_called()
        codes, remote = self.call({'Host': '192.168.0.2', 'X-Dashboard-Action': '1'}, b'{"action":"run-update"}')
        self.assertEqual(codes, [400]); remote.assert_not_called()
        codes, remote = self.call({'Host': '192.168.0.2', 'X-Dashboard-Action': '1', 'Origin': 'http://192.168.0.2'})
        self.assertEqual(codes, [200]); remote.assert_called_once_with('start')

    def test_route_patch_is_idempotent(self):
        src = ('class DashboardHandler:\n    def do_POST(self):\n        import qwen_proxy\n        if qwen_proxy.handle(self, post=True): return\n'
               '    def do_GET(self):\n        import qwen_proxy\n        if qwen_proxy.handle(self, post=False): return\n')
        once = patch_updates(src)
        self.assertEqual(patch_updates(once), once)
        self.assertEqual(once.count('update_proxy.handle'), 2)


class WeeklyTests(unittest.TestCase):
    def test_weekly_summary_done_and_skipped(self):
        state = {'items': [{'name': 'memos', 'state': 'done'},
                           {'name': 'kasm', 'state': 'skipped', 'detail': 'Excluded from automatic updates; update by hand'}]}
        title, body = u.weekly_summary(state)
        self.assertEqual(title, 'Weekly updates done')
        self.assertIn('Updated: memos', body)
        self.assertIn('Left for you: kasm', body)

    def test_weekly_summary_stopped_on_failure(self):
        state = {'items': [{'name': 'memos', 'state': 'done'},
                           {'name': 'kasm', 'state': 'failed'}]}
        title, body = u.weekly_summary(state)
        self.assertEqual(title, 'Weekly updates stopped after a failure')

    def test_run_weekly_cloud_backup_busy_skips(self):
        with patch.object(u, 'cloud_backup_busy', return_value=True),              patch.object(u, 'ntfy') as ntfy,              patch.object(u, 'run_update') as run_update:
            u.run_weekly()
            ntfy.assert_called_once_with('Weekly updates skipped',
                                         'The cloud backup or restore test was running. Next try: next Saturday.')
            run_update.assert_not_called()


class VersionCheckTests(unittest.TestCase):
    """Detection-only app/host version checks: they surface drift and are never queued by run_update."""

    def test_parse_and_compare(self):
        self.assertEqual(u.parse_version('v2.38.0'), (2, 38, 0))
        self.assertIsNone(u.parse_version('abc'))
        self.assertEqual(u.version_state('2.5.8', '2.5.13'), 'outdated')
        self.assertEqual(u.version_state('12.4.0', 'v12.4'), 'current')        # zero-padded: 12.4.0 == 12.4
        self.assertEqual(u.version_state('2.39.0', 'v2.38.0'), 'current')      # ahead of latest is still current
        self.assertEqual(u.version_state(None, 'v1'), 'unknown')
        self.assertEqual(u.version_state('1.0', None), 'unknown')

    def test_github_latest_parses_pretty_printed_json(self):
        # The API returns indented JSON ("tag_name": "…" with a space); a no-space grep would miss it.
        with patch.object(u, 'sh', return_value=(0, '{\n  "tag_name": "26.11.3",\n  "prerelease": false\n}')):
            self.assertEqual(u.github_latest('usememos/memos'), '26.11.3')
        with patch.object(u, 'sh', return_value=(0, '{"message":"Not Found"}')):
            self.assertIsNone(u.github_latest('x/y'))
        with patch.object(u, 'sh', return_value=(124, 'timed out')):
            self.assertIsNone(u.github_latest('x/y'))

    def test_run_where_dispatch(self):
        with patch.object(u, 'guest', return_value=(0, 'x')) as g, patch.object(u, 'unraid', return_value=(0, 'y')) as un, \
             patch.object(u, 'pi', return_value=(0, 'z')) as p:
            self.assertEqual(u._run_where('lxc:113', 'cmd'), (0, 'x'))
            g.assert_called_once_with(113, 'cmd', timeout=30)
            self.assertEqual(u._run_where('unraid', 'cmd'), (0, 'y'))
            self.assertEqual(u._run_where('pi', 'cmd'), (0, 'z'))
            self.assertEqual(u._run_where('bogus', 'cmd'), (1, ''))

    def test_check_app_states(self):
        memos = next(a for a in u.APP_CHECKS if a['id'] == 'app:memos')
        with patch.object(u, '_run_where', return_value=(0, '26.11.3\n')), patch.object(u, 'github_latest', return_value='26.11.3'):
            item = u.check_app(memos)
        self.assertEqual((item['kind'], item['state'], item['detail'], item['pending']), ('App', 'current', '26.11.3', None))
        with patch.object(u, '_run_where', return_value=(0, '2.5.8')), patch.object(u, 'github_latest', return_value='2.5.13'):
            item = u.check_app(memos)
        self.assertEqual((item['state'], item['detail']), ('outdated', '2.5.8 → 2.5.13'))
        with patch.object(u, '_run_where', return_value=(1, 'boom')), patch.object(u, 'github_latest', return_value='26.11.3'):
            item = u.check_app(memos)
        self.assertEqual((item['state'], item['detail']), ('unknown', 'Version check failed'))
        with patch.object(u, '_run_where', return_value=(0, '26.11.3')), patch.object(u, 'github_latest', return_value=None):
            item = u.check_app(memos)
        self.assertEqual((item['state'], item['detail']), ('unknown', '26.11.3 · newest version unknown'))

    def test_open_webui_reads_the_image_tag(self):
        owu = next(a for a in u.APP_CHECKS if a['id'] == 'app:open-webui')
        with patch.object(u, '_run_where', return_value=(0, 'ghcr.io/open-webui/open-webui:v0.13.5\n')), \
             patch.object(u, 'github_latest', return_value='v0.13.5'):
            item = u.check_app(owu)
        self.assertEqual((item['state'], item['detail']), ('current', 'v0.13.5'))

    def test_check_proxmox_host(self):
        def fake(args, timeout=120, check=False):
            if args[:1] == ['pveversion']:
                return 0, 'pve-manager/9.3.1/4cbab754a7da645d (running kernel: 7.0.14-31-pve)'
            return 0, 'Listing...\norb/stable 1.7.1-1~bookworm amd64 [upgradable from: 1.7.0-1]\n'
        with patch.object(u, 'sh', side_effect=fake):
            state, detail = u.check_proxmox_host()
        self.assertEqual(state, 'outdated')
        self.assertIn('orb', detail)
        self.assertIn('PVE 9.3.1', detail)

        def clean(args, timeout=120, check=False):
            if args[:1] == ['pveversion']:
                return 0, 'pve-manager/9.3.1/x (running kernel: y)'
            return 0, 'Listing...\n'
        with patch.object(u, 'sh', side_effect=clean):
            self.assertEqual(u.check_proxmox_host(), ('current', 'PVE 9.3.1 · up to date'))

    def test_check_versions_swallows_a_broken_probe_and_is_never_pending(self):
        run = SimpleNamespace(save=lambda: None, log=lambda t: None)
        with patch.object(u, 'check_proxmox_host', return_value=('current', 'PVE 9.3.1 · up to date')), \
             patch.object(u, 'check_app', side_effect=RuntimeError('probe exploded')), \
             patch.object(u, 'check_dockerlxc_image', side_effect=RuntimeError('probe exploded')):
            items = u.check_versions(run)
        self.assertEqual(items[0]['id'], 'host:proxmox')
        self.assertEqual(len(items), 1 + len(u.APP_CHECKS) + len(u.DOCKERLXC_CHECKS))
        for it in items[1:]:
            self.assertEqual(it['state'], 'unknown')
            self.assertIsNone(it['pending'])

    def test_run_check_appends_versions_and_run_update_never_queues_them(self):
        run = SimpleNamespace(state={'items': []}, save=lambda: None, log=lambda t: None)
        versions = [dict(id='host:proxmox', name='Proxmox host', kind='Host', state='outdated', detail='PVE 9.3.1 · 1 update: orb', pending=None),
                    dict(id='app:memos', name='Memos', kind='App', state='outdated', detail='26.11.0 → 26.11.3', pending=None),
                    dict(id='app:openspeedtest', name='OpenSpeedTest', kind='App', state='outdated', detail='Newer image on Docker Hub · update by hand (pull + recreate)', pending=None)]
        with patch.object(u, 'inventory', return_value=[]), patch.object(u, 'check_docker'), \
             patch.object(u, 'check_versions', return_value=versions):
            u.run_check(run)
        self.assertEqual([i['id'] for i in run.state['items']], ['host:proxmox', 'app:memos', 'app:openspeedtest'])
        with patch.object(u, 'busy_reasons', return_value=[]), patch.object(u, 'run_check'), \
             patch.object(u, 'update_lxc') as ul, patch.object(u, 'update_docker') as ud, patch.object(u, 'update_pi') as up:
            u.run_update(run)
        ul.assert_not_called(); ud.assert_not_called(); up.assert_not_called()   # detection-only: nothing queued

    def test_update_summary_lists_outdated(self):
        state = {'items': [dict(name='Memos', kind='App', state='outdated', detail='26.11.0 → 26.11.3'),
                           dict(name='kasm', kind='LXC', state='pending', detail='2 packages'),
                           dict(name='x', kind='Docker', state='current', detail='1.0')]}
        s = u.update_summary(state)
        self.assertEqual(s['outdated'], [dict(name='Memos', kind='App', detail='26.11.0 → 26.11.3')])
        self.assertEqual(len(s['pending']), 1)

    def test_check_proxmox_host_apt_failure_is_unknown_not_current(self):
        # A broken or timed-out apt index must not read as a green "up to date" — the failure-masking this ends.
        def fake(args, timeout=120, check=False):
            if args[:1] == ['pveversion']:
                return 0, 'pve-manager/9.3.1/x (running kernel: y)'
            return 124, 'timed out'
        with patch.object(u, 'sh', side_effect=fake):
            state, detail = u.check_proxmox_host()
        self.assertEqual(state, 'unknown')
        self.assertIn('apt check failed', detail)

    def test_check_app_rejects_digest_and_latest_tags(self):
        owu = next(a for a in u.APP_CHECKS if a['id'] == 'app:open-webui')
        digest = 'ghcr.io/open-webui/open-webui@sha256:' + '0123456789abcdef' * 4  # 64 hex chars
        with patch.object(u, '_run_where', return_value=(0, digest + '\n')), patch.object(u, 'github_latest', return_value='v0.13.5'):
            item = u.check_app(owu)
        self.assertEqual(item['state'], 'unknown')
        self.assertIn('not a version tag', item['detail'])
        with patch.object(u, '_run_where', return_value=(0, 'ghcr.io/open-webui/open-webui:latest\n')), \
             patch.object(u, 'github_latest', return_value='v0.13.5'):
            item = u.check_app(owu)
        self.assertEqual((item['state'], item['detail']), ('unknown', 'latest · not a version tag'))

    def test_dockerlxc_verdict(self):
        self.assertEqual(u.dockerlxc_verdict('sha256:aaa', 'sha256:aaa'),
                         ('current', 'Up to date · matches Docker Hub latest'))
        self.assertEqual(u.dockerlxc_verdict('sha256:aaa', 'sha256:bbb')[0], 'outdated')
        self.assertEqual(u.dockerlxc_verdict(None, 'sha256:bbb'), ('unknown', 'Version check failed'))
        self.assertEqual(u.dockerlxc_verdict('sha256:aaa', None), ('unknown', 'Docker Hub latest unknown'))

    def test_running_image_digest_picks_the_repo(self):
        j = '["openspeedtest/latest@sha256:aaa", "other/repo@sha256:bbb"]'
        self.assertEqual(u.running_image_digest(j, 'openspeedtest/latest'), 'sha256:aaa')
        self.assertIsNone(u.running_image_digest('["other/repo@sha256:bbb"]', 'openspeedtest/latest'))
        self.assertIsNone(u.running_image_digest('not json', 'openspeedtest/latest'))
        self.assertIsNone(u.running_image_digest(None, 'openspeedtest/latest'))

    def test_dockerhub_latest_digest_parses(self):
        # The API answers with indented JSON; a missing digest (Not Found) or a timeout reads None.
        with patch.object(u, 'sh', return_value=(0, '{\n  "digest": "sha256:ba63",\n  "last_updated": "2026-11-21"\n}')):
            self.assertEqual(u.dockerhub_latest_digest('openspeedtest/latest'), 'sha256:ba63')
        with patch.object(u, 'sh', return_value=(0, '{"message":"Not Found"}')):
            self.assertIsNone(u.dockerhub_latest_digest('x/y'))
        with patch.object(u, 'sh', return_value=(124, 'timed out')):
            self.assertIsNone(u.dockerhub_latest_digest('x/y'))

    def test_check_dockerlxc_image_states(self):
        cfg = next(c for c in u.DOCKERLXC_CHECKS if c['id'] == 'app:openspeedtest')
        def running(vmid, cmd, timeout=120, check=False):
            if 'RepoDigests' in cmd:
                return (0, '["openspeedtest/latest@sha256:aaa"]')
            return (0, 'sha256:imgid')
        with patch.object(u, 'guest', side_effect=running), \
             patch.object(u, 'dockerhub_latest_digest', return_value='sha256:aaa'):
            item = u.check_dockerlxc_image(cfg)
        self.assertEqual((item['kind'], item['state'], item['pending']), ('App', 'current', None))
        with patch.object(u, 'guest', side_effect=running), \
             patch.object(u, 'dockerhub_latest_digest', return_value='sha256:bbb'):
            self.assertEqual(u.check_dockerlxc_image(cfg)['state'], 'outdated')
        def missing(vmid, cmd, timeout=120, check=False):
            return (1, 'No such object')
        with patch.object(u, 'guest', side_effect=missing), \
             patch.object(u, 'dockerhub_latest_digest', return_value='sha256:aaa'):
            item = u.check_dockerlxc_image(cfg)
        self.assertEqual((item['state'], item['detail']), ('unknown', 'Version check failed'))

    def test_openspeedtest_is_tracked(self):
        cfg = next(c for c in u.DOCKERLXC_CHECKS if c['id'] == 'app:openspeedtest')
        self.assertEqual((cfg['vmid'], cfg['container'], cfg['hub']),
                         (102, 'openspeedtest', 'openspeedtest/latest'))


class CpuSectionTests(unittest.TestCase):
    """CPU hog visibility on the fleet host cards (SPEC-cpu-hog-alerts-20261209 follow-up, 9 Dec 2026)."""

    def test_parse_cpu_top_redacts_and_truncates(self):
        rows = u.parse_cpu_top("123\t93.0\tLXC 116\tpython3 --api-key abc123 run.py\n456\t12.5\thost\tsshd: root\nnot-a-line\n")
        self.assertEqual([r['pid'] for r in rows], [123, 456])
        self.assertEqual((rows[0]['scope'], rows[0]['pct']), ('LXC 116', 93.0))
        self.assertIn('--api-key REDACTED', rows[0]['cmd'])
        self.assertNotIn('abc123', rows[0]['cmd'])
        self.assertEqual(u.parse_cpu_top(''), [])

    def test_parse_cpu_top_truncates_long_cmdlines(self):
        self.assertEqual(len(u.parse_cpu_top('1\t5.0\thost\t' + 'x' * 300)[0]['cmd']), 140)

    def test_parse_cpu_hogs_only_over_threshold_and_redacted(self):
        now = 1_000_000
        data = {"procs": {
            "proxmox:100:5": {"hot_since": now - 9000, "rate": 0.93, "scope": "LXC 116", "cmd": "./miner --token abc"},
            "proxmox:101:5": {"hot_since": now - 600, "rate": 0.9},   # hot but under 2 h: not an active hog yet
            "unraid:200:1": {"hot_since": now - 8000, "rate": 0.8, "cmd": "python --password=hunter2 x"},
            "orangepi:5:1": {"rate": 0.9},                             # never hot
            "garbage": {"hot_since": 0}}}
        hogs = u.parse_cpu_hogs(json.dumps(data), now)
        self.assertEqual(sorted(hogs), ['proxmox', 'unraid'])
        hog = hogs['proxmox'][0]
        self.assertEqual((hog['pid'], hog['scope'], hog['pct'], hog['hours']), (100, 'LXC 116', 93, 2.5))
        self.assertIn('--token REDACTED', hog['cmd'])
        self.assertNotIn('hunter2', hogs['unraid'][0]['cmd'])
        self.assertEqual(u.parse_cpu_hogs('not json', now), {})
        self.assertEqual(u.parse_cpu_hogs('{"procs": {}}', now), {})

    def test_cpu_status_omits_hosts_that_fail_and_keeps_reachable_empty_lists(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'cpu-hogs.json'
            f.write_text(json.dumps({"procs": {"unraid:9:1": {"hot_since": time.time() - 8000, "rate": 0.75, "cmd": "x"}}}))
            with patch.object(u, 'CPU_HOGS_FILE', f), \
                 patch.object(u, 'sh', return_value=(0, "3\t50.0\thost\tbusy\n")), \
                 patch.object(u, 'unraid', return_value=(124, 'timed out')), \
                 patch.object(u, 'pi', return_value=(0, "7\t2.0\thost\tdnsmasq\n")):
                cpu = u.cpu_status()
        self.assertEqual(cpu['unraid']['top'], [])                     # Unraid timed out: no top list, not an error
        self.assertEqual(cpu['proxmox']['top'][0]['cmd'], 'busy')
        self.assertEqual(cpu['unraid']['hogs'][0]['pid'], 9)           # hogs come from the state file, not live SSH
        self.assertEqual(cpu['orangepi']['hogs'], [])                  # reachable host, nothing hot: an empty list


class StagedDeployTests(unittest.TestCase):
    """fleet['staged']: repo commits past the SHA deploy.py recorded, plus live-vs-repo drift. Uses a
    throwaway git repo in tmp; no live host, no /mnt/share."""

    def make_repo(self, d):
        repo = Path(d) / 'repo'
        (repo / 'updates').mkdir(parents=True)
        (repo / 'alerts').mkdir(parents=True)
        (repo / 'updates' / 'homelab_update.py').write_text('one\n')
        (repo / 'alerts' / 'homelab_alerts.py').write_text('A\n')
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True, env=env)
        git('init', '-q', '-b', 'main')
        git('add', '-A')
        git('commit', '-qm', 'first: base commit')
        return repo, git

    def commit(self, repo, git, subject):
        (repo / 'extra.txt').write_text(subject + '\n')
        git('add', '-A')
        git('commit', '-qm', subject)
        return git('rev-parse', 'HEAD').stdout.strip()

    def live_files(self, repo, d, differ=()):
        """Two fake installed scripts; the named ones drift from the repo copy."""
        out = []
        for rel, name in (('updates/homelab_update.py', 'homelab-update'), ('alerts/homelab_alerts.py', 'homelab-alerts')):
            p = Path(d) / name
            text = (repo / rel).read_text()
            p.write_text('tampered\n' if name in differ else text)
            out.append((rel, str(p), name))
        return tuple(out)

    def test_missing_record_hides_the_section(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'nope', live=self.live_files(repo, d))
        self.assertEqual(s, dict(available=False, reason='no-record'))

    def test_all_deployed_and_identical_reports_nothing_staged(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (Path(d) / 'deployed-sha').write_text(git('rev-parse', 'HEAD').stdout.strip() + '\n')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d))
        self.assertTrue(s['available'])
        self.assertEqual((s['count'], s['commits'], s['drift']), (0, [], []))

    def test_commits_ahead_are_counted_with_subjects_newest_first(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            deployed = git('rev-parse', 'HEAD').stdout.strip()
            (Path(d) / 'deployed-sha').write_text(deployed + '\n')
            self.commit(repo, git, 'alerts: watch C200 temps')
            head = self.commit(repo, git, 'backend: faster storage probe')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d))
        self.assertEqual((s['available'], s['count'], s['deployed_sha'], s['head']), (True, 2, deployed[:12], head[:12]))
        self.assertEqual([c['subject'] for c in s['commits']], ['backend: faster storage probe', 'alerts: watch C200 temps'])

    def test_subject_list_caps_but_count_covers_every_commit(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (Path(d) / 'deployed-sha').write_text(git('rev-parse', 'HEAD').stdout.strip() + '\n')
            self.commit(repo, git, 'a'); self.commit(repo, git, 'b')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d), list_max=1)
        self.assertEqual((s['count'], len(s['commits'])), (2, 1))

    def test_short_deployed_sha_is_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (Path(d) / 'deployed-sha').write_text(git('rev-parse', 'HEAD').stdout.strip()[:8] + '\n')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d))
        self.assertTrue(s['available']); self.assertEqual(s['count'], 0)

    def test_drifted_live_file_is_named_even_at_head(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (Path(d) / 'deployed-sha').write_text(git('rev-parse', 'HEAD').stdout.strip() + '\n')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d, differ=('homelab-alerts',)))
        self.assertEqual((s['count'], s['drift']), (0, ['homelab-alerts']))

    def test_recorded_sha_that_is_gone_from_the_repo_hides_the_section(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (Path(d) / 'deployed-sha').write_text('deadbeef' * 5 + '\n')
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=self.live_files(repo, d))
        self.assertEqual(s, dict(available=False, reason='unknown-sha'))

    def test_unreadable_repo_hides_the_section(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'deployed-sha').write_text('a' * 40 + '\n')
            s = u.staged_status(repo=Path(d) / 'not-a-repo', deployed_file=Path(d) / 'deployed-sha', live=())
        self.assertEqual(s, dict(available=False, reason='repo-unreachable'))

    def test_parse_staged_truncates_long_subjects(self):
        s = u.parse_staged('a' * 40, 'b' * 40, 'abc1234\x1f' + 'x' * 300, ['homelab-update'])
        self.assertEqual(len(s['commits'][0]['subject']), 100)

    def test_tracked_senders_join_the_default_drift_check(self):
        # Proxmox-local senders are byte-compared like the deployed scripts (10 Dec 2026 audit).
        self.assertEqual([rel for rel, _, _ in u.LIVE_SENDERS],
                         ['alerts/senders/proxmox/homelab-cloud-backup',
                          'alerts/senders/proxmox/homelab-config-backup'])
        self.assertEqual(u.staged_status.__defaults__[2], u.LIVE_DEPLOYED + u.LIVE_SENDERS)

    def test_sender_drift_is_named_next_to_deployed_scripts(self):
        with tempfile.TemporaryDirectory() as d:
            repo, git = self.make_repo(d)
            (repo / 'alerts' / 'senders').mkdir()
            (repo / 'alerts' / 'senders' / 'homelab-config-backup').write_text('save router ...\n')
            git('add', '-A'); git('commit', '-qm', 'senders: track config backup')
            (Path(d) / 'deployed-sha').write_text(git('rev-parse', 'HEAD').stdout.strip() + '\n')
            live = self.live_files(repo, d) + (('alerts/senders/homelab-config-backup',
                                                str(Path(d) / 'sender'), 'homelab-config-backup'),)
            Path(d, 'sender').write_text('tampered\n')  # live sender drifted from the repo copy
            s = u.staged_status(repo=repo, deployed_file=Path(d) / 'deployed-sha', live=live)
        self.assertEqual((s['count'], s['drift']), (0, ['homelab-config-backup']))

    def test_health_attaches_the_staged_section(self):
        marker = dict(available=True, count=1, commits=[dict(sha='abc1234', subject='x')], drift=[], deployed_sha='a' * 12, head='b' * 12)
        with patch.object(u, 'sh', return_value=(1, '')), patch.object(u, 'pi', return_value=(1, '')), \
             patch.object(u, 'c200', return_value=(1, '')), patch.object(u, 'unraid', return_value=(1, '')), \
             patch.object(u, 'cloud_backup_status', return_value={}), patch.object(u, 'cpu_status', return_value={}), \
             patch.object(u, 'staged_status', return_value=marker):
            out = u.health()
        self.assertEqual(out['staged'], marker)


if __name__ == '__main__':
    unittest.main()
