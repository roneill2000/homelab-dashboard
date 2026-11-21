"""Reading an engine's own Prometheus metrics page (what llama.cpp's `--metrics` serves; llama.cpp's server README
calls it "GET /metrics: Prometheus compatible metrics exporter").

Two things the Engine monitor can show only from here, because an engine keeps them as counters rather than a JSON
block: the expert totals of a mixture-of-experts model (how many experts it has, how many fit where, how many were
routed, how fast), and the time to first byte (mean, median and p95) when the engine reports a histogram for it.
Both come from cumulative counters, so this module asks the engine for nothing but its metrics page, at most every
ENGINE_INTERVAL seconds, and never loads or wakes anything.

The text format is Prometheus's own (https://prometheus.io/docs/instrumenting/exposition_formats/): one sample per
line as `name{label="value",...} number`, a `# TYPE` line before each group, and a histogram as one line per bucket
with `le=` the bucket ceiling (the last bucket is `le="+Inf"` and holds the total). Bucket counts are cumulative, and
`name_sum` / `name_count` sit beside the buckets. llama.cpp namespaces its names with a colon
(`llamacpp:prompt_tokens_total`, `llamacpp:predicted_tokens_seconds`); a metric name is never guessed here, only
recognised by its ending, so a name the engine does not report simply produces no row.
"""
import re
import time
import urllib.parse
import urllib.request

# Basalt 0.5.0 serves no Prometheus page (no monitor port; checked 21 Nov 2026), so no engine is listed: reading
# a dead port cost the collector loop a 2 s timeout every ENGINE_INTERVAL. Add an engine here once it has one.
ENGINE_METRICS = {}   # engine id -> its metrics page
ENGINE_INTERVAL = 5.0        # seconds between reads of one engine's metrics page
ENGINE_MAX_ROWS = 5000       # a read stops here, so a large page cannot block the monitor loop
ENGINE_CACHE = {}            # engine id -> {'at': seconds, 'sample': dict|None, 'error': str|None}
ENGINE_CUM = {}              # engine id -> the counters of the previous read (the baseline for rates)

# What is skipped: per-process noise and llama.cpp's own internals the panel does not show. Everything else is kept,
# so a metric name this file has never seen is still parsed instead of silently dropped.
IGNORED = re.compile(r'^(?:python_|process_|http_|llamacpp:n_busy|llamacpp:n_decode|llamacpp:spec_decode)')
# An expert or MoE counter, in either spelling (`basalt:experts_vram`, `basalt_moe_routed_experts_total`). The panel
# shows a totals table only for a model that reports one; a dense model reports none.
EXPERT_SUFFIXES = (('experts_total', 'total'), ('expert_slots_total', 'capacity'), ('expert_slots_used', 'resident'),
                   ('experts_host', 'host'), ('experts_vram', 'vram'), ('experts_peer', 'peer'), ('experts_ssd', 'ssd'),
                   ('routed_experts_total', 'routed'), ('expert_cache_hits_total', 'hit'),
                   ('moe_routed_experts_total', 'routed'), ('moe_expert_cache_hits_total', 'hit'))
TIER_LABELS = (('vram', 'VRAM'), ('host', 'CPU'), ('peer', 'Peer'), ('ssd', 'SSD'))
TTFT_NAME = re.compile(r'ttft|first_byte', re.I)


def _labels(text):
    """`engine="local",model="M",role="primary"` -> {'engine': 'local', 'model': 'M', 'role': 'primary'}."""
    out = {}
    for part in (text or '').split(','):
        if '=' not in part:
            continue
        key, value = part.split('=', 1)
        out[key.strip()] = value.strip().strip('"')
    return out


def _line(raw):
    """One sample line -> (name, labels, value), or None for a comment, a blank line or unparsable text."""
    line = raw.strip()
    if not line or line.startswith('#'):
        return None
    match = re.match(r'^([A-Za-z_:][\w.:]*)(?:\{([^}]*)\})?\s+([0-9eE+\-.]+)(?:\s|$)', line)
    if not match:
        return None
    try:
        value = float(match.group(3))
    except ValueError:
        return None
    return (match.group(1), _labels(match.group(2)), value) if value == value else None


def row_key(labels):
    """One row per engine/model pair: a KV router reports the metrics of its draft model and of its final model on
    the same page, and their totals must never be added together."""
    return f'{labels.get("engine", "")}/{labels.get("model", "")}'


def parse(text, cap=ENGINE_MAX_ROWS):
    """One metrics page as rows: {row_key: {'engine','model','role','counters','gauges','histograms'}}. A counter
    (a name ending in `_total`) is added up over its label variants, so one row per slot still reads as that model's
    total; a gauge keeps its last value; a histogram keeps its buckets sorted with the open one last, plus `_sum`
    and `_count`."""
    rows = {}
    for raw in text.splitlines()[:cap]:
        sample = _line(raw)
        if not sample:
            continue
        name, labels, value = sample
        if name.endswith('_created') or IGNORED.match(name):
            continue
        row = rows.setdefault(row_key(labels), {'engine': labels.get('engine'), 'model': labels.get('model'),
                                                'role': labels.get('role'), 'counters': {}, 'gauges': {},
                                                'histograms': {}})
        if labels.get('le') is not None:                        # a bucket; +Inf holds the total
            base = name[:-7] if name.endswith('_bucket') else name
            bucket = row['histograms'].setdefault(base, {'buckets': [], 'sum': None, 'count': None})
            try:
                ceiling = None if labels['le'] == '+Inf' else float(labels['le'])   # the ceiling is the label, not the count
            except ValueError:
                continue
            bucket['buckets'].append((ceiling, value))
        elif name.endswith(('_sum', '_count')):                 # a histogram summary sits beside its buckets
            suffix = '_sum' if name.endswith('_sum') else '_count'
            bucket = row['histograms'].setdefault(name[:-len(suffix)], {'buckets': [], 'sum': None, 'count': None})
            bucket['sum' if suffix == '_sum' else 'count'] = value
        elif name.endswith('_total'):
            row['counters'][name] = row['counters'].get(name, 0.0) + value
        elif labels.get('slot') is not None:
            # A gauge with a `slot` label is reported once per slot (llama.cpp does this, and so does an engine that
            # counts the experts sitting in each slot), so the slots are added up into the model's own figure.
            row['gauges'][name] = row['gauges'].get(name, 0.0) + value
        else:
            row['gauges'][name] = value
    for row in rows.values():
        for bucket in row['histograms'].values():
            bucket['buckets'].sort(key=lambda b: (b[0] is None, b[0]))
    return rows


def percentile(hist, q):
    """A quantile from a Prometheus histogram: a straight line inside the bucket that holds the rank, the rank being
    q x the total. The open-ended +Inf bucket has no upper bound, so its readings are reported at its lower edge."""
    if not hist or not hist[-1][1]:
        return None
    rank, prev_c, prev_le = hist[-1][1] * q, 0.0, 0.0
    for ceiling, cumulative in hist:
        if ceiling is None:
            return round(prev_le, 2)
        if cumulative >= rank:
            span = max(cumulative - prev_c, 1)
            return round(prev_le + (ceiling - prev_le) * (rank - prev_c) / span, 2)
        prev_c, prev_le = cumulative, ceiling
    return None


def experts(rows):
    """The expert totals of one model, as the engine counts them: how many experts it has, how many fit in VRAM, in
    RAM (a `..._host` counter), on the peer card or on SSD, how many it has routed since it started, and how many of
    those were already in VRAM. A name is recognised by its ending only, so a model that reports no expert counter -
    every dense model - gets no row and the panel shows no table."""
    out = {}
    for key, row in rows.items():
        # An engine reports the expert placements as gauges (how many sit where now) and the routing as counters
        # (how many it has routed since it started), so both are read.
        c = dict(row['gauges'], **row['counters'])
        names = {}
        for name in c:
            # The longest ending wins: `basalt_moe_routed_experts_total` also ends in `experts_total`, and counting it
            # as the model's expert total would be wrong.
            for suffix, field in sorted(EXPERT_SUFFIXES, key=lambda s: -len(s[0])):
                if name.endswith(suffix):
                    names.setdefault(field, name)
                    break
        if not names:
            continue
        tiers = {label: c[names[field]] for field, label in TIER_LABELS if field in names}
        total_experts = sum(tiers.values()) or next((c[names[f]] for f in ('total', 'capacity', 'resident') if f in names), 0.0)
        routed, hit = names.get('routed'), names.get('hit')
        out[key] = {'engine': row['engine'], 'model': row['model'], 'role': row.get('role'), 'names': names,
                    'counts': dict(tiers, experts=total_experts),
                    'fractions': {label: (value / total_experts if total_experts else 0.0) for label, value in tiers.items()},
                    'total': c.get(names['total']) if names.get('total') else None,
                    'capacity': c.get(names['capacity']) if names.get('capacity') else None,
                    'resident': c.get(names['resident']) if names.get('resident') else None,
                    'routed': c.get(routed) if routed else None,
                    'hit': c.get(hit) if hit else None,
                    'hit_rate': (c[hit] / c[routed] if (routed and hit and c.get(routed)) else None),
                    'rates': {}}
    return out


def ttft(rows):
    """Time to first byte per model, from a histogram whose name mentions it (`..._ttft_seconds`, `..._first_byte_*`):
    the requests it covers, the mean (`_sum` / `_count`), the median and the p95 from the buckets. An engine that
    reports no such histogram gets nothing, and the panel shows the per-request first-byte times instead."""
    out = {}
    for key, row in rows.items():
        for name, bucket in row['histograms'].items():
            if not TTFT_NAME.search(name) or not bucket['buckets']:
                continue
            count = bucket['count'] if bucket['count'] is not None else bucket['buckets'][-1][1]
            out[key] = {'metric': name, 'requests': int(count),
                        'mean': (round(bucket['sum'] / count, 4) if (bucket['sum'] is not None and count) else None),
                        'median': percentile(bucket['buckets'], 0.5), 'p95': percentile(bucket['buckets'], 0.95)}
    return out


def counters(rows):
    """Every counter on the page, keyed by metric name plus model: the baseline for a rate."""
    return {f'{name}|{key}': value for key, row in rows.items() for name, value in row['counters'].items()}


def sample(text, previous=None, seconds=None):
    """One read of a metrics page: {'counters','experts','ttft'}, plus the rate of each expert counter between this
    read and `previous` (the counters of the last read) over `seconds`. A counter that went down - an engine that
    restarted - gives no rate rather than a false one."""
    rows = parse(text)
    now, gap = counters(rows), seconds if (seconds and seconds > 0) else ENGINE_INTERVAL
    result = {'counters': now, 'experts': experts(rows), 'ttft': ttft(rows)}
    for key, row in result['experts'].items():
        for field in ('total', 'capacity', 'resident', 'routed', 'hit'):
            name = row['names'].get(field)
            # Only a counter grows, so only a counter has a rate: a gauge (how many experts sit in VRAM now) has none.
            if not name or f'{name}|{key}' not in now:
                continue
            last = (previous or {}).get(f'{name}|{key}')
            if last is not None and now[f'{name}|{key}'] >= last:
                row['rates'][field] = round((now[f'{name}|{key}'] - last) / gap, 1)
    return result


def fetch_text(url, timeout=2.0, limit=262144):
    """A metrics page as text: plain text, not JSON, and capped like every other read of the gaming PC."""
    request = urllib.request.Request(url, headers={'accept': 'text/plain'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('metrics page exceeds limit')
    return raw.decode('utf-8', 'replace')


def read(engine, model=None, now=None, opener=None):
    """What the panel needs from an engine's metrics page, at most every ENGINE_INTERVAL seconds: {'at','sample',
    'error'}. The last read is the baseline for the rates, so a rate is the work done between two reads. llama.cpp in
    router mode answers 400 unless `model` is given, so the model the panel describes is sent as a query parameter;
    a plain server ignores it. `opener` is the page reader - a test passes its own, so no test touches the network."""
    now = now or time.time()
    cached = ENGINE_CACHE.setdefault(engine, {'at': 0.0, 'sample': None, 'error': None})
    if now - cached['at'] >= ENGINE_INTERVAL:
        previous, elapsed = ENGINE_CUM.get(engine), (now - cached['at']) if cached['at'] else None
        cached['at'] = now
        url = ENGINE_METRICS.get(engine)
        if url and model:
            url = f'{url}?model={urllib.parse.quote(str(model))}'
        try:
            text = (opener or fetch_text)(url) if url else None
            cached['sample'] = sample(text, previous, elapsed) if isinstance(text, str) else None
            cached['error'] = None if isinstance(text, str) else 'no metrics page'
            if cached['sample']:
                ENGINE_CUM[engine] = cached['sample']['counters']
        except Exception as exc:
            cached['error'] = str(exc)[:120]
    return cached
