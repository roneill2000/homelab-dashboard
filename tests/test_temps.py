"""Unified 24 h temperature history: normalization, freshness, gaps and pruning. In-memory DB, no network."""
import sqlite3
import unittest

import storage_monitor as sm

# Bucket-aligned ('700000' % 600 == 0) so history tests land in the bucket they name.
T = 1_000_000_200


def telemetry(**over):
    """A Homepage /api/telemetry answer with both monitored hosts reporting (40 °C and 50 °C)."""
    out = {'updated_at': T - 5, 'pve': {'online': True, 'last_success_at': T - 5, 'cpu_temp': 40.0},
           'unraid': {'online': True, 'last_success_at': T - 5, 'cpu_temp': 50.0}}
    out.update(over)
    return out


def fleet(**over):
    """A cached /api/fleet answer: C200 and Orange Pi reporting, Unraid parity (sda) in standby."""
    out = {'checked_at': T - 30, 'observed_at': T - 20,
           'pi': {'online': True, 'temp_c': 45.3},
           'c200': {'online': True, 'sda_temp_c': 51.0, 'sdb_temp_c': 49.0, 'board_temp_c': 48.0, 'soc_temp_c': 71.8},
           'smart': {'observed_at': T - 30, 'disks': [
               {'device': 'sda', 'attrs': {'temp_c': None, 'power_on_hours': 54245}},
               {'device': 'sdb', 'attrs': {'temp_c': 34.0, 'power_on_hours': 26751}},
               {'device': 'sdc', 'attrs': {'temp_c': 33.0, 'power_on_hours': 27243}},
               {'device': 'sdd', 'attrs': {'temp_c': 33.0, 'power_on_hours': 27244}}]}}
    out.update(over)
    return out


def memory_db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute(sm.TEMP_TABLE)
    return db


class TempReadingsTests(unittest.TestCase):
    def test_every_source_is_normalized_to_one_device_name_per_sensor(self):
        self.assertEqual(sm.temp_readings(telemetry(), fleet(), T), {
            'proxmox_cpu': 40.0, 'unraid_cpu': 50.0, 'orangepi': 45.3,
            'c200_sda': 51.0, 'c200_sdb': 49.0, 'c200_board': 48.0, 'c200_soc': 71.8,
            'unraid_sdb': 34.0, 'unraid_sdc': 33.0, 'unraid_sdd': 33.0})

    def test_offline_and_stale_sources_give_no_readings_at_all(self):
        # A missing key means a gap in the history; a 0 would be a lie about a cold sensor.
        # Each source goes stale on its own: an old Homepage answer must not blank out the fleet probe.
        self.assertEqual(set(sm.temp_readings(telemetry(updated_at=T - sm.TEMP_FRESH_S - 1), None, T)), set())
        self.assertEqual(set(sm.temp_readings(telemetry(updated_at=T - sm.TEMP_FRESH_S - 1), fleet(), T)),
                         set(sm.TEMP_DEVICES) - {'proxmox_cpu', 'unraid_cpu'})
        stale = fleet(observed_at=T - sm.TEMP_FRESH_S - 1, checked_at=T - sm.TEMP_FRESH_S - 1)
        self.assertEqual(set(sm.temp_readings(telemetry(), stale, T)), {'proxmox_cpu', 'unraid_cpu'})
        down = telemetry(pve={'online': False, 'error': 'homepage probe failed'},
                         unraid={'online': True, 'last_success_at': T - 5, 'cpu_temp': 50.0})
        self.assertEqual(sm.temp_readings(down, None, T), {'unraid_cpu': 50.0})
        # A host that is online but whose last successful probe is old is treated as down too.
        quiet = telemetry(pve={'online': True, 'last_success_at': T - sm.TEMP_FRESH_S - 60, 'cpu_temp': 40.0})
        self.assertNotIn('proxmox_cpu', sm.temp_readings(quiet, None, T))

    def test_a_stamp_written_in_this_second_is_not_read_as_the_future(self):
        # Regression: the sample tick uses int(time.time()) while the dashboard writes float stamps, so a
        # reading written during the same second sits up to a second "ahead". Without that tolerance the two
        # CPU series would be dropped for most samples of the day, silently.
        ahead = telemetry(updated_at=T + 0.9, pve={'online': True, 'last_success_at': T + 0.4, 'cpu_temp': 40.0})
        self.assertEqual(sm.temp_readings(ahead, None, T)['proxmox_cpu'], 40.0)
        self.assertNotIn('proxmox_cpu', sm.temp_readings(telemetry(updated_at=T + sm.TEMP_FUTURE_S + 1), None, T))

    def test_a_spun_down_disk_and_a_missing_c200_leave_their_devices_out(self):
        # SMART attrs.temp_c is null when the disk is in standby; the C200 key is absent when the probe failed.
        self.assertNotIn('unraid_sda', sm.temp_readings(None, fleet(), T))
        self.assertNotIn('c200_sda', sm.temp_readings(None, fleet(c200={'online': False}), T))

    def test_only_sane_numbers_are_kept(self):
        readings = sm.temp_readings(telemetry(pve={'online': True, 'last_success_at': T, 'cpu_temp': -100}),
                                    fleet(c200={'online': True, 'soc_temp_c': 999.0, 'sda_temp_c': 50.0}), T)
        self.assertEqual(readings['c200_sda'], 50.0)
        self.assertNotIn('proxmox_cpu', readings)     # -100 is a dead sensor, not a temperature
        self.assertNotIn('c200_soc', readings)


class TempHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.connect = lambda: self.db
        self.addCleanup(self.db.close)

    def test_record_watches_only_the_listed_devices_and_prunes_after_90_days(self):
        sm._temps_pruned_at = 0
        old = T - sm.TEMP_KEEP_S - 600
        sm.record_temps(self.connect, {'proxmox_cpu': 39.0, 'c200_sda': 50.0, 'unraid_sda': 30.0}, old)
        rows = lambda: [tuple(r) for r in self.db.execute('SELECT device, ts, temp_c FROM temp_samples ORDER BY device, ts')]
        # 'unraid_sda' is not a watched device: parity temperature comes from SMART, never invented here.
        self.assertEqual(rows(), [('c200_sda', old, 50.0), ('proxmox_cpu', old, 39.0)])
        sm.record_temps(self.connect, {'proxmox_cpu': 41.0}, T - 86400 * 2)   # 2 days old: well inside 90 days
        sm.record_temps(self.connect, {'proxmox_cpu': 40.0}, T)   # past 90 days for the first rows: pruned
        self.assertEqual(rows(), [('proxmox_cpu', T - 86400 * 2, 41.0), ('proxmox_cpu', T, 40.0)])

    def test_pruning_runs_at_most_hourly(self):
        sm._temps_pruned_at = 0
        sm.record_temps(self.connect, {'proxmox_cpu': 39.0}, T - sm.TEMP_KEEP_S - 10)
        sm.record_temps(self.connect, {'proxmox_cpu': 40.0}, T - sm.TEMP_KEEP_S + 3000)  # prunes nothing yet
        sm.record_temps(self.connect, {'proxmox_cpu': 41.0}, T)  # > 1 h after the last prune: old row goes
        count = self.db.execute('SELECT count(*) FROM temp_samples').fetchone()[0]
        self.assertEqual(count, 2)

    def test_history_merges_devices_into_one_point_per_bucket_with_explicit_gaps(self):
        rows = [('proxmox_cpu', T - 600, 40.0), ('proxmox_cpu', T - 590, 42.0), ('c200_sda', T - 600, 50.0),
                ('proxmox_cpu', T - 300, 44.0)]
        blank = dict.fromkeys(sm.TEMP_DEVICES, None)
        self.assertEqual(sm.temp_history(rows, bucket=300), [
            {**blank, 'ts': T - 600, 'proxmox_cpu': 41.0, 'c200_sda': 50.0},   # two samples -> one mean
            # The chart breaks a line at a null, so the minute the C200 stopped reporting stays a gap.
            {**blank, 'ts': T - 300, 'proxmox_cpu': 44.0}])

    def test_snapshot_reports_the_newest_reading_per_device(self):
        sm.record_temps(self.connect, {'proxmox_cpu': 40.0, 'c200_sda': 51.0}, T - 600)
        sm.record_temps(self.connect, {'proxmox_cpu': 43.0}, T)
        payload = sm.temps_snapshot(self.connect, window=86400, bucket=600, now=T)
        self.assertEqual(payload['latest']['proxmox_cpu'], {'temp_c': 43.0, 'sampled_at': T, 'fresh': True})
        self.assertFalse(payload['latest']['c200_sda']['fresh'])   # 10 minutes without a sample
        self.assertEqual([p['proxmox_cpu'] for p in payload['history']], [40.0, 43.0])
        self.assertEqual([p['c200_sda'] for p in payload['history']], [51.0, None])
        self.assertEqual(payload['history_since'], T - 600)


class TempCadenceTests(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.connect = lambda: self.db
        self._at = sm._temps_at
        sm._temps_at = T - 3600
        self.addCleanup(self.db.close)

    def tearDown(self):
        sm._temps_at = self._at

    def test_sampling_is_about_once_a_minute(self):
        self.assertTrue(sm.temps_due(T))
        readings = sm.collect_temps(self.connect, T, telemetry(), fleet())
        self.assertEqual(readings['c200_soc'], 71.8)
        self.assertFalse(sm.temps_due(T + sm.TEMP_SAMPLE_SECONDS - 1))
        self.assertTrue(sm.temps_due(T + sm.TEMP_SAMPLE_SECONDS))

    def test_a_tick_where_neither_source_answered_is_retried_next_tick(self):
        self.assertIsNone(sm.collect_temps(self.connect, T, None, None))
        self.assertTrue(sm.temps_due(T))


if __name__ == '__main__':
    unittest.main()
