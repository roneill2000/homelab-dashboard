"""backend/engine_metrics.py: an engine's Prometheus metrics page.

There is no captured metrics page in /mnt/share/homelab/design/basalt-monitor-20261120/ (that folder holds Basalt's
JSON /metrics and /slots samples only), so the page below is written by hand in Prometheus's own text format, with
llama.cpp's real names from its server README (llamacpp:prompt_tokens_total, llamacpp:predicted_tokens_seconds,
GET /metrics needs --metrics) and Basalt's expert counters spelled both ways (basalt:experts_vram,
basalt_experts_host). Which expert names the live engine really reports is unverified: a name it does not report
gives no row, which is what the dense-model test checks.
"""
import unittest
from unittest.mock import patch
import engine_metrics as em
import ai_monitor

PAGE = '''# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total{engine="local",model="Dense-7B"} 1000
llamacpp:tokens_predicted_total{engine="local",model="Dense-7B"} 4000
llamacpp:predicted_tokens_seconds{engine="local",model="Dense-7B"} 87.5
# TYPE basalt:experts_vram gauge
basalt:experts_total{engine="local",model="MoE-30B"} 128
basalt_expert_slots_total{engine="local",model="MoE-30B"} 64
basalt_expert_slots_used{engine="local",model="MoE-30B"} 64
basalt:experts_vram{engine="local",model="MoE-30B",slot="0"} 40
basalt:experts_vram{engine="local",model="MoE-30B",slot="1"} 20
basalt_experts_host{engine="local",model="MoE-30B"} 48
basalt_experts_ssd{engine="local",model="MoE-30B"} 20
basalt_moe_routed_experts_total{engine="local",model="MoE-30B"} 1000
basalt_moe_expert_cache_hits_total{engine="local",model="MoE-30B"} 750
basalt_moe_routed_experts_created{engine="local",model="MoE-30B"} 1760000000
python_gc_objects_collected_total{generation="0"} 12
llamacpp:ttft_seconds_bucket{engine="local",model="MoE-30B",le="1.0"} 2
llamacpp:ttft_seconds_bucket{engine="local",model="MoE-30B",le="5.0"} 6
llamacpp:ttft_seconds_bucket{engine="local",model="MoE-30B",le="+Inf"} 8
llamacpp:ttfg_sum_unused 1
llamacpp:ttft_seconds_sum{engine="local",model="MoE-30B"} 40
llamacpp:ttft_seconds_count{engine="local",model="MoE-30B"} 8
garbage line without a number
'''
MOE = 'local/MoE-30B'


class EngineMetricsTests(unittest.TestCase):
 def test_rows_group_by_model_and_drop_noise(self):
  rows = em.parse(PAGE)
  # A metric with no labels at all is a row of its own, and it gets no expert totals.
  self.assertEqual(sorted(rows), ['/', 'local/Dense-7B', MOE])
  # Where the experts sit is a gauge reported once per slot, so the slots are added up into the model's figure.
  self.assertEqual(rows[MOE]['gauges']['basalt:experts_vram'], 60)
  self.assertEqual(rows['local/Dense-7B']['gauges'], {'llamacpp:predicted_tokens_seconds': 87.5})   # a gauge is not a counter
  self.assertNotIn('python_gc_objects_collected_total', rows[MOE]['counters'])   # IGNORED prefix
  self.assertNotIn('basalt_moe_routed_experts_created', rows[MOE]['counters'])   # _created is a timestamp
 def test_expert_totals_fractions_and_hit_rate(self):
  row = em.experts(em.parse(PAGE))[MOE]
  self.assertEqual(row['counts'], {'VRAM': 60.0, 'CPU': 48.0, 'SSD': 20.0, 'experts': 128.0})
  self.assertEqual(row['fractions'], {'VRAM': 0.46875, 'CPU': 0.375, 'SSD': 0.15625})
  self.assertEqual((row['total'], row['capacity'], row['resident']), (128.0, 64.0, 64.0))
  self.assertEqual((row['routed'], row['hit'], row['hit_rate']), (1000.0, 750.0, 0.75))
  # The most specific name wins: the routed counter is not mistaken for the model's expert total.
  self.assertEqual(row['names']['total'], 'basalt:experts_total')
  self.assertEqual(row['names']['routed'], 'basalt_moe_routed_experts_total')
 def test_dense_model_reports_no_experts_and_gets_no_row(self):
  self.assertNotIn('local/Dense-7B', em.experts(em.parse(PAGE)))
 def test_percentiles_come_from_the_buckets(self):
  # 8 requests: 2 under 1 s, 6 under 5 s, 8 under +Inf, sum 40 s. Median rank 4 sits in the 1..5 bucket.
  t = em.ttft(em.parse(PAGE))[MOE]
  self.assertEqual(t['requests'], 8)
  self.assertEqual(t['mean'], 5.0)                        # 40 / 8
  self.assertEqual(t['median'], 3.0)                      # 1 + (5-1) * (4-2) / (6-2)
  self.assertEqual(t['p95'], 5.0)                         # rank 7.6 is in the open bucket: its lower edge
  self.assertIsNone(em.percentile([], 0.5))
  self.assertIsNone(em.percentile([(1.0, 0.0), (None, 0.0)], 0.5))
  self.assertEqual(t['metric'], 'llamacpp:ttft_seconds')
 def test_rate_is_the_work_between_two_reads(self):
  first = em.sample(PAGE)
  later = PAGE.replace('basalt_moe_routed_experts_total{engine="local",model="MoE-30B"} 1000',
                       'basalt_moe_routed_experts_total{engine="local",model="MoE-30B"} 1600')
  second = em.sample(later, first['counters'], seconds=5.0)
  # A counter that did not move reads 0 per second; a gauge (how many experts sit in VRAM now) has no rate at all.
  self.assertEqual(second['experts'][MOE]['rates'], {'total': 0.0, 'capacity': 0.0, 'routed': 120.0, 'hit': 0.0})
  self.assertNotIn('resident', second['experts'][MOE]['rates'])
  # An engine that restarted counts down from the previous read: no rate rather than a false one.
  down = em.sample(PAGE, dict(first['counters'], **{f'basalt_moe_routed_experts_total|{MOE}': 5000.0}), 5.0)
  self.assertNotIn('routed', down['experts'][MOE]['rates'])
 def test_read_is_capped_by_interval_and_sends_the_model(self):
  seen, calls = [], []
  def opener(url):
   calls.append(url); return PAGE
  em.ENGINE_CACHE.clear(); em.ENGINE_CUM.clear()
  with patch.object(em, 'fetch_text', opener), patch.dict(em.ENGINE_METRICS, {'basalt': 'http://e/metrics'}):
   a = em.read('basalt', model='MoE 30B', now=1000.0)
   b = em.read('basalt', model='MoE 30B', now=1002.0)                  # inside ENGINE_INTERVAL: cached
   c = em.read('basalt', model='MoE 30B', now=1006.0)
  self.assertEqual(len(calls), 2)
  self.assertEqual(calls[0], 'http://e/metrics?model=MoE%2030B')        # llama.cpp router mode needs the model
  self.assertIs(b['sample'], a['sample'])
  self.assertEqual(sorted(c['sample']['experts']), [MOE])
  with patch.object(em, 'fetch_text', side_effect=OSError('unreachable')), patch.dict(em.ENGINE_METRICS, {'basalt': 'http://e/metrics'}):
   em.ENGINE_CACHE.clear()
   bad = em.read('basalt', now=2000.0)
  self.assertIsNone(bad['sample']); self.assertIn('unreachable', bad['error'])
 def test_monitor_payload_gets_totals_and_ttft(self):
  payload = {'engine': 'basalt', 'model': 'MoE-30B', 'experts': {'kind': 'experts', 'tiers': [['VRAM', 0.5]]}, 'speed': {'decode': 40.0}}
  em.ENGINE_CACHE.clear(); em.ENGINE_CUM.clear()
  with patch.object(em, 'fetch_text', lambda url: PAGE), patch.dict(em.ENGINE_METRICS, {'basalt': 'http://e/metrics'}):
   ai_monitor.engine_metrics(payload)
  totals = payload['experts']['totals']
  self.assertEqual(totals['counts']['VRAM'], 60.0)
  self.assertEqual(totals['hit_rate'], 0.75)
  self.assertEqual(payload['speed']['ttft']['median'], 3.0)
  self.assertEqual(payload['speed']['ttft']['models'], ['MoE-30B'])
  # A dense model on the same page adds nothing to the experts card, and an engine with no page is left alone.
  dense = {'engine': 'basalt', 'model': 'Dense-7B', 'experts': {'kind': 'weights'}, 'speed': {}}
  em.ENGINE_CACHE.clear(); em.ENGINE_CUM.clear()
  with patch.object(em, 'fetch_text', lambda url: PAGE), patch.dict(em.ENGINE_METRICS, {'basalt': 'http://e/metrics'}):
   ai_monitor.engine_metrics(dense)
  self.assertNotIn('totals', dense['experts'])
  other = {'engine': 'llama', 'model': 'x', 'experts': None, 'speed': None}
  ai_monitor.engine_metrics(other)
  self.assertEqual(other, {'engine': 'llama', 'model': 'x', 'experts': None, 'speed': None})


if __name__ == '__main__':
 unittest.main()
