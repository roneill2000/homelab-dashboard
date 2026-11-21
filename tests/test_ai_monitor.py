"""backend/ai_monitor.py: what the Engine monitor panel shows.

The numbers here come from the live samples Ryan captured of Basalt 0.5.0 on the gaming PC:
/mnt/share/homelab/design/basalt-monitor-20261120/metrics-sample.json (GET :8090/metrics) and slots-sample.json
(GET :8090/slots). No request is made by these tests: every read is a fake, so nothing touches the gaming PC, the
GPU queue or a model endpoint.
"""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import ai_monitor as a
import engine_metrics as em

SAMPLE = Path('/mnt/share/homelab/design/basalt-monitor-20261120')
METRICS = json.loads((SAMPLE / 'metrics-sample.json').read_text())
SLOTS = json.loads((SAMPLE / 'slots-sample.json').read_text())
GPU = {'name': 'NVIDIA GeForce RTX 5070 Ti', 'power_w': 136.2, 'power_limit_w': 330.0, 'temperature_c': 55,
       'utilization_pct': 100, 'vram_used_mib': 15010, 'vram_total_mib': 16303, 'fan_pct': 62,
       'clock_mhz': 2452, 'sm_clock_mhz': 2452, 'mem_clock_mhz': 17501, 'pstate': 0, 'clock_reasons': 0,
       'pcie_gen': 5.0, 'pcie_gen_max': 5.0, 'pcie_width': 16, 'pcie_width_max': 16,
       'cpu_pct': 72.6, 'ram_used_mib': 32246, 'ram_total_mib': 32361, 'disk_read_mb': 395.3}
LOGS = {'last': 7, 'lines': [{'t': 1795219260, 'lvl': 'warn', 'src': 'kv', 'msg': 'slot 0 cache evicted'}]}
PAGE = 'basalt:experts_vram{engine="local",model="qwen3.8-flash-basalt",slot="0"} 40\n' \
       'basalt_experts_host{engine="local",model="qwen3.8-flash-basalt"} 12\n' \
       'basalt_moe_routed_experts_total{engine="local",model="qwen3.8-flash-basalt"} 100\n' \
       'basalt_moe_expert_cache_hits_total{engine="local",model="qwen3.8-flash-basalt"} 75\n'


def dead(url, **kw):
    """Every read fails: the gaming PC is asleep."""
    raise OSError('the PC is asleep')


def served(url, **kw):
    """The fake reads: the two captured samples, the log window and the PC's own exporter."""
    if url == a.BASALT_METRICS:
        return METRICS
    if url == a.BASALT_SLOTS:
        return SLOTS
    if url.startswith(a.BASALT_LOGS):
        return LOGS
    if url == a.PC_GPU_URL:
        return GPU
    raise AssertionError(f'the panel must not ask for {url}')


class EngineMonitorTests(unittest.TestCase):
 def test_gpu_card_comes_from_the_pc_exporter_and_keeps_basalt_sparklines(self):
  gpu = a.basalt_gpu(METRICS)
  self.assertEqual(gpu['temperature_c'], 55)                       # hardware.gpus[0].temp
  self.assertEqual((gpu['vram_used_mib'], gpu['vram_total_mib']), (15010, 16303))   # bytes -> whole MiB
  # Basalt reports the width in use but no maximum width, so the card must fall back to the width it sees.
  self.assertEqual((gpu['pcie_gen'], gpu['pcie_gen_max'], gpu['pcie_width'], gpu['pcie_width_max']), (5, 5, 16, None))
  self.assertEqual(len(gpu['hist']['load']), 60)                   # Basalt's own one-second arrays
  self.assertEqual(gpu['hist']['power'][-1], 136.17)              # the chart keeps two decimals (136.172 in the sample)
  payload = {'gpu': dict(gpu), 'system': a.basalt_system(METRICS)}
  a.monitor_exporter(payload, {k: v for k, v in GPU.items() if k in a.GPU_KEYS}, None, a.monitor_history(1000.0))
  self.assertEqual(payload['gpu']['fan_pct'], 62)                  # the exporter's fan, which Basalt does not send
  self.assertEqual(payload['gpu']['sm_clock_mhz'], 2452)
  self.assertEqual(payload['gpu']['pcie_width_max'], 16)          # the exporter knows it, Basalt does not
  self.assertEqual(payload['gpu']['hist']['power'][-1], 136.17)    # the engine's own samples are kept, not replaced
 def test_expert_card_splits_the_last_request_and_names_the_spill(self):
  ex = a.basalt_experts(METRICS, a.basalt_requests(METRICS))
  self.assertEqual(ex['kind'], 'experts')
  self.assertEqual([label for label, _ in ex['tiers']], ['VRAM', 'CPU', 'SSD'])   # no peer tier: pcie_share 0
  self.assertEqual([round(f, 3) for _, f in ex['tiers']], [0.362, 0.57, 0.068])   # hit_rate, then what is left
  self.assertEqual(ex['spill'], {'experts': 6059, 'bytes': 10764364800})
  self.assertEqual(ex['note'], 'SSD in use')
 def test_context_speed_and_totals_come_from_the_sample(self):
  requests = a.basalt_requests(METRICS)
  ctx = a.basalt_context(METRICS, SLOTS)
  self.assertEqual((ctx['used'], ctx['max'], ctx['pct']), (81012, 131072, 62))
  speed = a.basalt_speed(METRICS, requests)
  self.assertEqual(speed['decode'], 85.4)                          # live.tok_s while generating
  self.assertEqual(speed['decode_note'], 'Decode')
  self.assertAlmostEqual(speed['prefill'], 643 / 1.9088)          # (prompt - reused) / prompt_ms of the last request
  self.assertEqual(speed['prefill_note'], 'Prefill · Last request')
  self.assertEqual(speed['hit_pct'], 99)                           # 79559 of 80202 prompt tokens
  self.assertEqual(len(speed['decode_hist']), 60)
  totals = a.basalt_totals(METRICS)
  self.assertEqual((totals['requests'], totals['written'], totals['reused']), (48, 31660, 2053368))
  state = a.basalt_state(METRICS)
  self.assertEqual((state['state'], state['label']), ('generating', 'Thinking'))   # live.phase
 def test_request_rows_keep_first_byte_and_cache_hit(self):
  row = a.basalt_requests(METRICS)[0]
  self.assertEqual((row['id'], row['out'], row['tps'], row['prompt'], row['reused']), ('r_0048', 554, 62.2, 80202, 79559))
  self.assertEqual((row['hit'], row['ttfb'], row['finish']), (0.362, 1.94, 'stop'))
  self.assertEqual(row['slot'], 0)                                # the slot that served it, for the Slots column
 def test_collect_builds_the_panel_from_the_reads(self):
  em.ENGINE_CACHE.clear(); em.ENGINE_CUM.clear()
  latest = {'desktop': {'online': True, 'models': [{'state': 'loaded'}], 'active_model': 'qwen3.8-flash-basalt',
                        'active_speed': 85.4, 'is_active': True, 'is_recent': True}}
  with patch.object(a, 'fetch', served), patch.object(a, 'strata', return_value={'loaded': True}), \
       patch.object(a, '_latest', latest), patch.object(a, '_live_until', 1000.0 + 30), \
       patch.object(a, '_monitor', {'at': 0.0, 'payload': None, 'logs': [], 'log_last': 0, 'logs_reset': None}), \
       patch.object(a, '_pc_gpu', {'latest': None, 'history': [], 'error': None, 'last_try': 0}), \
       patch.object(em, 'fetch_text', lambda url: PAGE):
   a.monitor_collect(1000.0)
   payload = a.monitor_snapshot()
  self.assertIsNone(payload['error'])
  self.assertEqual((payload['engine'], payload['host'], payload['model'], payload['version']),
                   ('basalt', '192.168.0.12:8090', 'qwen3.8-flash-basalt', '0.5.0'))
  self.assertEqual(payload['label'], 'Thinking')
  self.assertEqual(payload['system']['cpu_pct'], 72.6)
  self.assertEqual(payload['system']['ram_total_mib'], 32361)     # the exporter's own counter
  self.assertEqual(payload['logs'][0]['msg'], 'slot 0 cache evicted')
  self.assertEqual(payload['slots'][0]['ctx_used'], 81012)
  self.assertEqual(payload['experts']['totals']['hit_rate'], 0.75)  # the engine's own /metrics counters
  self.assertEqual(payload['experts']['totals']['rates'], {})       # a first read has no previous read to differ from
 def test_the_panel_is_still_readable_with_an_asleep_pc_and_no_engine(self):
  with patch.object(a, 'fetch', dead), patch.object(a, 'strata', side_effect=OSError('asleep')), \
       patch.object(a, '_latest', {'desktop': {'online': False}, 'kv': {}, 'strata': {}, 'coder': {}}), \
       patch.object(a, '_live_until', 1000.0 + 30), \
       patch.object(a, '_monitor', {'at': 0.0, 'payload': None, 'logs': [], 'log_last': 0, 'logs_reset': None}), \
       patch.object(a, '_pc_gpu', {'latest': None, 'history': [], 'error': 'GPU metrics unavailable', 'last_try': 0}):
   a.monitor_collect(1000.0)
   payload = a.monitor_snapshot()
  self.assertEqual(payload['engine'], None)
  self.assertEqual(payload['label'], 'No engine loaded')
  self.assertEqual(payload['gpu']['error'], 'GPU metrics unavailable')
  self.assertIsNone(payload['speed'])
  self.assertEqual(payload['requests'], [])
 def test_snapshot_before_the_first_read_says_so(self):
  with patch.object(a, '_monitor', {'at': 0.0, 'payload': None, 'logs': [], 'log_last': 0, 'logs_reset': None}):
   self.assertEqual(a.monitor_snapshot(), {'at': 0, 'error': 'Waiting for the first reading'})
 def test_a_closed_page_stops_the_polling(self):
  with patch.object(a, 'fetch', served), patch.object(a, '_live_until', 0.0), \
       patch.object(a, '_monitor', {'at': 900.0, 'payload': {'engine': 'basalt'}}):
   a.monitor_collect(1000.0)
   self.assertEqual(a.monitor_snapshot()['engine'], 'basalt')     # the last payload, nothing fetched


if __name__ == '__main__':
 unittest.main()
