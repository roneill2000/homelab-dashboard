"""Flash RAM tier and PC free RAM (docs spec dashboard-flash-ram-tier, 16 Dec 2026).

Basalt sizes its RAM expert tier once at load time, so the dashboard reads the `loaded ... ram=X.XGiB` line out of
the engine's own log window and the PC's free RAM out of its exporter. Every read here is a fake: no test touches
the gaming PC, and an unreachable PC must leave every field None rather than raise or block.
"""
import copy
import unittest
from unittest.mock import patch
import ai_monitor as a

LOAD = 'loaded qwen3.8-flash-smart-basalt cuda0=11.2GiB ram=14.3GiB ctx=131072'


class RamTierTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: copy.deepcopy(getattr(a, k)) for k in ('_flash_ram', '_latest', '_pc_gpu')}
        a._flash_ram.update(at=0.0, seen_at=0.0, free_mib=None, total_mib=None, tier_gib=None, log_cursor=0, error=None)
        a._latest.clear()
        a._latest['flash'] = {'online': True, 'loaded': True, 'model': 'qwen3.8-flash-smart-basalt'}
        a._pc_gpu['latest'] = None
        for target, kw in (('pc_awake', {'return_value': True}), ('game_paused_cached', {'return_value': False})):
            p = patch.object(a, target, **kw); p.start(); self.addCleanup(p.stop)

    def tearDown(self):
        for k, v in self._saved.items():
            getattr(a, k).clear()
            getattr(a, k).update(v)

    # --- the log line parser ---------------------------------------------------------------
    def test_tier_is_read_from_the_loaded_line(self):
        self.assertEqual(a.parse_ram_tier([{'t': 1, 'msg': LOAD}]), 14.3)
        self.assertEqual(a.parse_ram_tier(['loaded qwen ram=9.0GiB']), 9.0)
        self.assertEqual(a.parse_ram_tier(['LOADED q ram=11 GiB']), 11.0)

    def test_the_newest_loaded_line_wins(self):
        rows = [{'t': 5, 'msg': 'loaded old ram=9.0GiB'}, {'t': 9, 'msg': 'loaded new ram=15.2GiB'}]
        self.assertEqual(a.parse_ram_tier(list(reversed(rows))), 15.2)
        # No engine timestamps: Basalt sends the window oldest first, so the last line is the newest.
        self.assertEqual(a.parse_ram_tier(['loaded old ram=9.0GiB', 'loaded new ram=15.2GiB']), 15.2)

    def test_other_lines_and_shapes_are_not_a_tier(self):
        self.assertIsNone(a.parse_ram_tier([]))
        self.assertIsNone(a.parse_ram_tier(None))
        self.assertIsNone(a.parse_ram_tier([{'t': 1, 'msg': 'RAM floor of 28.1 GiB free'}]))
        self.assertIsNone(a.parse_ram_tier([{'msg': 'loaded q ram=14.3MiB'}, 7, None, {'msg': None}]))

    # --- the fields the card reads ---------------------------------------------------------
    def test_low_ram_flag_needs_a_loaded_engine_and_a_small_tier(self):
        loaded = {'online': True, 'loaded': True}
        a._flash_ram.update(tier_gib=9.4, free_mib=3000, total_mib=32361, seen_at=1700000000.0)
        self.assertEqual(a.ram_block(loaded), {'pc_ram_free_gib': 2.9, 'pc_ram_total_gib': 31.6,
                                              'flash_ram_tier_gib': 9.4, 'flash_ram_low': True,
                                              'observed_at': 1700000000, 'error': None})
        a._flash_ram['tier_gib'] = 14.3
        self.assertEqual(a.ram_block(loaded)['flash_ram_tier_gib'], 14.3)
        self.assertFalse(a.ram_block(loaded)['flash_ram_low'])
        a._flash_ram['tier_gib'] = 11.0            # exactly the threshold is not low
        self.assertFalse(a.ram_block(loaded)['flash_ram_low'])

    def test_unloaded_engine_reports_no_tier_and_no_warning(self):
        a._flash_ram.update(tier_gib=9.4, free_mib=28000, total_mib=32361, seen_at=1700000000.0)
        self.assertEqual(a.ram_block({'online': True, 'loaded': False}),
                         {'pc_ram_free_gib': 27.3, 'pc_ram_total_gib': 31.6, 'flash_ram_tier_gib': None,
                          'flash_ram_low': False, 'observed_at': 1700000000, 'error': None})
        self.assertEqual(a.ram_block(None)['flash_ram_tier_gib'], None)

    def test_unknown_readings_stay_none(self):
        block = a.ram_block({'online': True, 'loaded': True})
        self.assertEqual({k: block[k] for k in ('pc_ram_free_gib', 'pc_ram_total_gib', 'flash_ram_tier_gib')},
                         {'pc_ram_free_gib': None, 'pc_ram_total_gib': None, 'flash_ram_tier_gib': None})
        self.assertFalse(block['flash_ram_low'])

    # --- the probe: cache, awake-only, fail-soft -------------------------------------------
    def test_asleep_pc_is_never_probed(self):
        with patch.object(a, 'pc_awake', return_value=False), patch.object(a, 'fetch', side_effect=AssertionError('would wake the PC')) as f:
            a.ram_probe(1000.0)                     # must return before the first read
        self.assertIsNone(a._flash_ram['tier_gib'])
        self.assertEqual(f.call_count, 0)
        self.assertIsNone(a.ram_block(a._latest['flash'])['observed_at'])   # nothing was read: nothing to timestamp

    def test_probe_is_cached_for_its_ttl(self):
        urls = []
        def served(url, **kw):
            urls.append(url)
            if '/metrics' in url:
                return {}                                # an engine with no tier key: the log window is asked instead
            return {'last': 3, 'lines': [{'t': 3, 'msg': LOAD}]} if '/api/logs' in url else {'ram_used_mib': 4096, 'ram_total_mib': 32768}
        with patch.object(a, 'fetch', side_effect=served):
            a.ram_probe(1000.0); a.ram_probe(1010.0)   # 10 s apart: the second is served from the cache
        self.assertEqual(len(urls), 3)                  # metrics, the log fallback and the exporter, once each
        block = a.ram_block(a._latest['flash'])
        self.assertEqual(block['flash_ram_tier_gib'], 14.3)
        self.assertEqual(block['pc_ram_free_gib'], 28.0)
        self.assertFalse(block['flash_ram_low'])

    def test_unreachable_pc_fails_soft_and_keeps_the_card_silent(self):
        with patch.object(a, 'fetch', side_effect=OSError('the PC is asleep')):
            a.ram_probe(1000.0)                       # must not raise: the collector loop calls it every 1.2 s
        block = a.ram_block(a._latest['flash'])
        self.assertEqual({k: block[k] for k in ('pc_ram_free_gib', 'pc_ram_total_gib', 'flash_ram_tier_gib')},
                         {'pc_ram_free_gib': None, 'pc_ram_total_gib': None, 'flash_ram_tier_gib': None})
        self.assertFalse(block['flash_ram_low'])
        self.assertEqual(block['error'], 'engine readings unavailable')

    def test_exporter_failure_leaves_the_tier_it_already_read(self):
        a._flash_ram['tier_gib'] = 14.3
        def served(url, **kw):
            if '/metrics' in url:
                return {}
            return {'last': 1, 'lines': []} if '/api/logs' in url else (_ for _ in ()).throw(OSError('exporter down'))
        with patch.object(a, 'fetch', side_effect=served):
            a.ram_probe(1000.0)
        block = a.ram_block(a._latest['flash'])
        self.assertEqual(block['flash_ram_tier_gib'], 14.3)   # the tier of the running load, not lost
        self.assertIsNone(block['pc_ram_free_gib'])
        self.assertEqual(block['error'], 'PC RAM unavailable')

    def test_a_log_cursor_moving_backwards_restarts_the_window(self):
        a._flash_ram['log_cursor'] = 40
        with patch.object(a, 'fetch', side_effect=lambda url, **kw: {'last': 2, 'lines': []} if '/api/logs' in url else {'ram_used_mib': 1, 'ram_total_mib': 2}):
            a.ram_probe(1000.0)
        self.assertEqual(a._flash_ram['log_cursor'], 0)       # the engine restarted: read from the start next time
        self.assertEqual(a.ram_block(a._latest['flash'])['observed_at'], 1000)   # the engine did answer

    def test_unloading_clears_the_tier_of_the_load_that_ended(self):
        a._flash_ram.update(tier_gib=9.4, log_cursor=12)
        a._latest['flash'] = {'online': True, 'loaded': False}
        with patch.object(a, 'fetch', side_effect=lambda url, **kw: {'ram_used_mib': 4096, 'ram_total_mib': 32768}):
            a.ram_probe(1000.0)
        self.assertIsNone(a._flash_ram['tier_gib'])
        self.assertEqual(a._flash_ram['log_cursor'], 0)

    def test_the_pc_exporter_is_reused_while_fresh(self):
        a._pc_gpu['latest'] = {'observed_at': 1000.0, 'ram_used_mib': 4096, 'ram_total_mib': 32768}
        urls = []
        with patch.object(a, 'fetch', side_effect=lambda url, **kw: (urls.append(url), {} if '/metrics' in url else {'last': 1, 'lines': []})[1]):
            a.ram_probe(1010.0)
        self.assertEqual(urls, [a.basalt_base(a.FLASH_PORT) + '/metrics',           # no second exporter read: the
                                a.basalt_base(a.FLASH_PORT) + '/api/logs?after=0'])  # sample above is still fresh

    # --- where the tier comes from (checked live on the gaming PC, 16 Dec 2026) ----------------------------
    def test_the_tier_comes_from_the_running_engine_when_it_reports_it(self):
        # Basalt 0.8.0 answers 13946 MiB for the load this PC booted with; that is the allocation, not a gauge.
        urls = []
        def served(url, **kw):
            urls.append(url)
            if url.endswith('/metrics'):
                return {'engine': {'ram_experts_mib': 13946, 'arena_mib': 13946}}
            return {'last': 9, 'lines': [{'t': 9, 'msg': LOAD}]}
        with patch.object(a, 'fetch', side_effect=served):
            a.ram_probe(1000.0)
        block = a.ram_block(a._latest['flash'])
        self.assertEqual(block['flash_ram_tier_gib'], 13.6)
        self.assertFalse(block['flash_ram_low'])
        self.assertEqual(urls, [a.basalt_base(a.FLASH_PORT) + '/metrics', a.PC_GPU_URL])

    def test_an_engine_with_no_tier_key_falls_back_to_its_log_window(self):
        urls = []
        def served(url, **kw):
            urls.append(url)
            if url.endswith('/metrics'):
                return {'engine': {'expert_slots': 3579}}          # Basalt 0.5.x: no ram_experts_mib
            return {'last': 9, 'lines': [{'t': 9, 'msg': LOAD}]}
        with patch.object(a, 'fetch', side_effect=served):
            a.ram_probe(1000.0)
        self.assertEqual(a.ram_block(a._latest['flash'])['flash_ram_tier_gib'], 14.3)
        self.assertEqual(urls[1], a.basalt_base(a.FLASH_PORT) + '/api/logs?after=0')

    def test_a_zero_or_absent_tier_key_is_unknown_not_zero(self):
        for engine in ({'ram_experts_mib': 0}, {}, None, 'wrong'):
            a._flash_ram.update(tier_gib=None, at=0.0, seen_at=0.0)
            with patch.object(a, 'fetch', side_effect=lambda url, **kw: {'engine': engine} if url.endswith('/metrics') else {'last': 1, 'lines': []}):
                a.ram_probe(1000.0)
            self.assertIsNone(a.ram_block(a._latest['flash'])['flash_ram_tier_gib'], engine)

    # --- the block reaches the payload the card reads --------------------------------------
    def test_snapshot_carries_the_ram_block(self):
        a._flash_ram.update(tier_gib=9.4, free_mib=2048, total_mib=32768, seen_at=1700000000.0)
        with patch.object(a, 'pc_awake_detail', return_value=(True, 'flash', 1700000000)):
            snap = a.snapshot()
        self.assertEqual(snap['ram']['flash_ram_tier_gib'], 9.4)
        self.assertTrue(snap['ram']['flash_ram_low'])
        self.assertEqual(snap['ram']['pc_ram_free_gib'], 2.0)


if __name__ == '__main__':
    unittest.main()
