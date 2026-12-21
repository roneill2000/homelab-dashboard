# route() on the unified port: which engine a request's `model` names.
# Exact Basalt model ids win, then the flash-next name pattern (all to basalt),
# everything else falls through to llama-server's router.
import unittest
from unittest.mock import patch

import gpu_broker


# The health replies here are fakes: no connection check, and Flash (:8090, retired 19 Dec 2026) still parses.
_offline = [patch.object(gpu_broker.ai_monitor, 'RETIRED_PORTS', frozenset()), patch.object(gpu_broker.ai_monitor, 'reach', lambda port: None)]


def setUpModule():
    for p in _offline:
        p.start()


def tearDownModule():
    for p in _offline:
        p.stop()


class RouteTests(unittest.TestCase):
    # names injected straight into route(): deterministic, no HTTP.

    def test_basalt_model_id_matches_exactly(self):
        engine = gpu_broker.route('Qwen3-32B-Q4_KV', names={'basalt': 'qwen3-32b-q4_kv', 'inkbasalt': ''})
        self.assertEqual(engine, 'basalt')

    def test_basalt_names_match_exactly_even_when_both_servers_report_the_same_name(self):
        # basalt is checked first in the exact-match loop (gpu_broker.py line 99).
        names = {'basalt': 'shared-id', 'inkbasalt': 'shared-id'}
        self.assertEqual(gpu_broker.route('shared-id', names=names), 'basalt')

    def test_flash_next_general_name_to_basalt(self):
        # No Basalt server reports its name (both unloaded), name pattern decides.
        engine = gpu_broker.route('Flash-Next 8B', names={'basalt': '', 'inkbasalt': ''})
        self.assertEqual(engine, 'basalt')

    def test_flash_next_coder_name_to_basalt(self):
        engine = gpu_broker.route('flash-next-coder-14b', names={'basalt': '', 'inkbasalt': ''})
        self.assertEqual(engine, 'basalt')

    def test_unknown_name_falls_through_to_llama(self):
        engine = gpu_broker.route('gpt-4o-mini', names={'basalt': 'qwen3-32b-q4_kv', 'inkbasalt': ''})
        self.assertEqual(engine, 'llama')

    def test_llama_model_with_a_coder_suffix_is_not_hijacked_to_basalt(self):
        # The keyword branch is gated on flash-next, never on a bare 'coder' in the name
        # (gpu_broker.py line 105), so a llama-server model ending in '-coder' still routes to llama.
        engine = gpu_broker.route('gemma-4-26b-a4b-coder', names={'basalt': '', 'inkbasalt': ''})
        self.assertEqual(engine, 'llama')

    def test_blank_model_name_falls_through_to_llama(self):
        self.assertEqual(gpu_broker.route(None, names={'basalt': '', 'inkbasalt': ''}), 'llama')

    def test_retired_inkling_falls_through_to_llama(self):
        names = {'basalt': '', 'q4basalt': '', 'nemobasalt': '', 'glimmerexl3': ''}
        self.assertEqual(gpu_broker.route('inkling-2-mini', names=names), 'llama')
        self.assertEqual(gpu_broker.route('gemma-4-26b-a4b', names=names), 'llama')

    def test_retired_qwen_27b_family_routes_to_llama(self):
        # The KV-streaming router (:8092) is retired (20 Dec 2026): every 27B name falls through to llama-server.
        names = {'basalt': 'qwen3.8-flash-basalt', 'inkbasalt': 'inkling-2-mini'}
        for model in ('qwen3.8-27b', 'qwen3.8-27b-long', '  Qwen3.8-27B-Long \n', 'QWEN3.8-27B',
                      'qwen3.8-27b-heretic'):
            self.assertEqual(gpu_broker.route(model, names=names), 'llama', model)

    def test_qwen4_uncensored_routes_to_q4basalt(self):
        names = {'basalt': '', 'q4basalt': '', 'nemobasalt': '', 'glimmerexl3': ''}
        self.assertEqual(gpu_broker.route('qwen4-35b-a3b-uncensored', names=names), 'q4basalt')

    def test_other_27b_variants_still_route_to_llama(self):
        names = {'basalt': '', 'inkbasalt': ''}
        for model in ('qwen3.8-27b-uncensored', 'qwen3.8-27b-uncensored-fast', 'gemma-4-26b-a4b'):
            self.assertEqual(gpu_broker.route(model, names=names), 'llama', model)

    # Case-insensitivity (route() folds at line 99: m = model.strip().lower(); names lower in the match loop):
    def test_flash_next_coder_name_in_any_case_routes_to_basalt(self):
        engine = gpu_broker.route('FLASH-NEXT-CODER-14B', names={'basalt': '', 'inkbasalt': ''})
        self.assertEqual(engine, 'basalt')

    def test_exact_basalt_id_matches_in_any_case(self):
        # 'Zephyr-7B' matches no name pattern; only the exact match finds it, despite the query's case.
        self.assertEqual(gpu_broker.route('zEpHyR-7b', names={'basalt': 'Zephyr-7B', 'inkbasalt': ''}), 'basalt')
        # a mixed-case server id matched by a lowercase query (pattern would say 'basalt' here, so also check
        # a name that only matches exactly):
        self.assertEqual(gpu_broker.route('FLASH-NEXT 8B Q4', names={'basalt': 'Flash-Next 8B Q4', 'inkbasalt': ''}), 'basalt')

    def test_surrounding_whitespace_and_case_are_both_folded(self):
        self.assertEqual(gpu_broker.route('  Qwen3.8-Flash-Basalt \n', names={'basalt': '', 'inkbasalt': ''}), 'basalt')

    # names=None: route() asks each Basalt server through ai_monitor.basalt; stub it.
    def test_names_resolved_live_from_the_basalt_servers(self):
        reporting = {
            8090: {'service': 'basalt', 'loaded': True, 'model': 'Flash-Next 8B Q4'},
            8095: {'service': 'basalt', 'loaded': False, 'model': ''},
            8096: {'service': 'basalt', 'loaded': False, 'model': ''},
        }
        with patch.object(gpu_broker.ai_monitor, 'basalt', side_effect=lambda port: reporting[port]):
            gpu_broker._names['at'] = 0.0  # force the refresh path in basalt_names()
            gpu_broker._names['basalt'] = gpu_broker._names['q4basalt'] = gpu_broker._names['nemobasalt'] = gpu_broker._names['glimmerexl3'] = ''
            # basalt server reports its id; pattern and exact match agree:
            self.assertEqual(gpu_broker.route('Flash-Next 8B Q4'), 'basalt')
            # a known-pattern name routes by pattern, not by whatever the servers report:
            gpu_broker._names['at'] = 0.0
            reporting[8090]['model'] = 'Flash-Next 8B Q4'
            self.assertEqual(gpu_broker.route('flash-next-coder-14b'), 'basalt')
            # q4basalt reports its id: the exact-name match finds it:
            gpu_broker._names['at'] = 0.0
            reporting[8095]['model'] = 'qwen4-35b-a3b'
            self.assertEqual(gpu_broker.route('qwen4-35b-a3b'), 'q4basalt')
            # the id also routes by its QWEN4_MODELS set when the server reports no name:
            gpu_broker._names['at'] = 0.0
            reporting[8095]['model'] = ''
            self.assertEqual(gpu_broker.route('qwen4-35b-a3b'), 'q4basalt')
            # nemobasalt routes by NEMO_MODELS and exact name:
            gpu_broker._names['at'] = 0.0
            reporting[8096]['model'] = 'nemochonk-nano-95b'
            self.assertEqual(gpu_broker.route('nemochonk-nano-95b'), 'nemobasalt')
            gpu_broker._names['at'] = 0.0
            reporting[8096]['model'] = ''
            self.assertEqual(gpu_broker.route('nemochonk-nano-95b'), 'nemobasalt')
            self.assertEqual(gpu_broker.route('nemochonk-nano-95b-uncensored'), 'nemobasalt')
            # glimmerexl3 routes by GLIMMER_MODELS:
            self.assertEqual(gpu_broker.route('muse-glimmer-1.5-30b'), 'glimmerexl3')
        # Leave the cached-names global as the module initializes it: no leak into other tests.
        gpu_broker._names.update({'at': 0.0, 'basalt': '', 'q4basalt': '', 'nemobasalt': '', 'glimmerexl3': ''})


class BasaltHealthTests(unittest.TestCase):
    """ai_monitor.basalt() reads the /health of the three Basalt servers."""

    def test_basalts_real_health_reply_is_accepted(self):
        # Captured from Basalt 0.5.0 on the PC, 20 Nov 2026.
        basalt = {"status": "ok", "max_context": 131072, "model": "qwen3.8-flash-basalt", "images": False,
                  "api_key": False, "loaded": False, "loading": False, "service": "basalt", "percent": None, "swap": None}
        with patch.object(gpu_broker.ai_monitor, 'fetch', return_value=basalt):
            self.assertEqual(gpu_broker.ai_monitor.basalt(8090),
                             dict(model='qwen3.8-flash-basalt', loaded=False, context_tokens=131072, images=False))

    def test_other_services_are_still_refused(self):
        with patch.object(gpu_broker.ai_monitor, 'fetch', return_value={"service": "llama", "model": "x"}):
            with self.assertRaises(ValueError):
                gpu_broker.ai_monitor.basalt(8090)

if __name__ == '__main__':
    unittest.main(verbosity=2)
