"""Build the Engine monitor fixture the browser check serves: the captured Basalt 0.5.0 samples run through the
real backend mapping (backend/ai_monitor.py + backend/engine_metrics.py), merged with one gaming PC exporter
reading, so the check reads the same payload shape the dashboard serves. Run:
  python3 checks/fixtures/engine-monitor-fixture.py > checks/fixtures/engine-monitor-basalt.json
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
import ai_monitor as a          # noqa: E402
import engine_metrics as em     # noqa: E402

SAMPLE = Path('/mnt/share/homelab/design/basalt-monitor-20261120')
PAGE = '''# TYPE basalt:experts_vram gauge
basalt:experts_vram{engine="local",model="qwen3.8-flash-basalt",slot="0"} 24
basalt:experts_vram{engine="local",model="qwen3.8-flash-basalt",slot="1"} 24
basalt:experts_host{engine="local",model="qwen3.8-flash-basalt"} 56
basalt:experts_ssd{engine="local",model="qwen3.8-flash-basalt"} 24
basalt:moe_experts_total{engine="local",model="qwen3.8-flash-basalt"} 128
basalt_moe_routed_experts_total{engine="local",model="qwen3.8-flash-basalt"} 10000
basalt_moe_expert_cache_hits_total{engine="local",model="qwen3.8-flash-basalt"} 8400
# TYPE basalt_ttft_seconds histogram
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="0.25"} 6
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="0.5"} 18
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="1"} 30
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="2"} 40
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="5"} 46
basalt_ttft_seconds_bucket{engine="local",model="qwen3.8-flash-basalt",le="+Inf"} 48
basalt_ttft_seconds_sum{engine="local",model="qwen3.8-flash-basalt"} 41.6
basalt_ttft_seconds_count{engine="local",model="qwen3.8-flash-basalt"} 48
'''

# What the PC's exporter (pc/gpu_metrics.py, NVML) sends and Basalt does not: the fan and the system counters.
EXPORTER = {'name': 'NVIDIA GeForce RTX 5070 Ti', 'power_w': 136.2, 'power_limit_w': 330.0, 'temperature_c': 55,
            'utilization_pct': 100, 'vram_used_mib': 15010, 'vram_total_mib': 16303, 'fan_pct': 62,
            'clock_mhz': 2452, 'sm_clock_mhz': 2452, 'mem_clock_mhz': 17501, 'pstate': 0, 'clock_reasons': 0,
            'pcie_gen': 5.0, 'pcie_gen_max': 5.0, 'pcie_width': 16, 'pcie_width_max': 16,
            'cpu_pct': 72.6, 'ram_used_mib': 32246, 'ram_total_mib': 32361, 'disk_read_mb': 395.3}
LOGS = {'last': 7, 'lines': [{'t': 1795219260, 'lvl': 'warn', 'src': 'kv', 'msg': 'slot 0 cache evicted'},
                            {'t': 1795219259, 'lvl': 'info', 'src': 'gpu', 'msg': 'request r_0048 finished (stop)'}]}


def build():
    metrics = json.loads((SAMPLE / 'metrics-sample.json').read_text())
    slots = json.loads((SAMPLE / 'slots-sample.json').read_text())
    requests = a.basalt_requests(metrics)
    live = metrics.get('live') or {}
    payload = {'engine': 'basalt', 'host': '192.168.0.12:8090', 'at': 1795219300,
               'model': (metrics.get('engine') or {}).get('model'), 'version': (metrics.get('engine') or {}).get('version'),
               **a.basalt_state(metrics),
               'gpu': a.basalt_gpu(metrics), 'system': a.basalt_system(metrics),
               'experts': a.basalt_experts(metrics, requests), 'speed': a.basalt_speed(metrics, requests),
               'context': a.basalt_context(metrics, slots), 'totals': a.basalt_totals(metrics), 'requests': requests,
               'queue': {'count': a.monitor_num(live.get('queued')) or 0,
                         'rows': [{**{k: a.monitor_num(q.get(k)) for k in ('prompt_tokens', 'waited_s')},
                                   'api': q.get('api')} for q in (live.get('queue') or [])],
                         'note': None, 'holder': None},
               'logs': LOGS['lines'], 'logs_reset': None, 'slots': slots}
    # The engine's own Prometheus page: the expert totals and the time to first byte.
    sample = em.sample(PAGE)
    # A rate needs two reads; the dashboard adds it between reads, so the fixture states one (SPEC Part B.2).
    experts, ttft = sample['experts'], sample['ttft']
    key = next(iter(experts), None)
    if key:
        experts[key]['rates'] = {'routed': 200.0, 'hit': 168.0}
        experts[key]['rates_over'] = em.ENGINE_INTERVAL
        payload['experts']['totals'] = experts[key]
    payload['speed']['ttft'] = next(iter(ttft.values()), None)
    a.monitor_exporter(payload, {k: v for k, v in EXPORTER.items()}, None,
                       {'power': [136.2], 'temp': [55], 'load': [100]})
    return payload


if __name__ == '__main__':
    print(json.dumps(build(), indent=1, sort_keys=True))
