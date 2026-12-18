import http.client
import http.server
import json
import threading
import time
import unittest
from unittest.mock import patch

import gpu_broker as g


class FakePC(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    seen = []
    release = threading.Event()

    def log_message(self, *args):
        pass

    def do_GET(self):
        FakePC.seen.append(('GET', self.path, self.headers.get('Authorization'), None))
        raw = b'{"data":[]}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        FakePC.seen.append(('POST', self.path, self.headers.get('Authorization'), body))
        # A chunked SSE stream whose second event waits until the test has read the first one.
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        for event, wait in ((b'data: one\n\n', False), (b'data: two\n\n', True)):
            if wait:
                FakePC.release.wait(5)
            self.wfile.write(b'%x\r\n%s\r\n' % (len(event), event))
            self.wfile.flush()
        self.wfile.write(b'0\r\n\r\n')


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class BrokerTests(unittest.TestCase):
    def setUp(self):
        FakePC.seen = []
        FakePC.release = threading.Event()
        g._awake['at'] = 0.0  # unserved: the awake stamp is process state and would hide probes from later tests
        self.pc = serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakePC))
        self.broker = serve(g.Server(('127.0.0.1', 0), 'llama', ('127.0.0.1', self.pc.server_address[1])))
        self.port = self.broker.server_address[1]
        self._llama_ids = patch.object(g, 'llama_ids', return_value=[])
        self._llama_ids.start()
        self.addCleanup(self._llama_ids.stop)
        # The wake fast path (broker wake-on-request): pretend the PC is up unless a test says otherwise, so
        # these tests never send real magic packets or probe 192.168.0.12.
        self.awake = patch.object(g.pc_net, 'pc_awake', return_value=True)
        self.awake.start()
        self.addCleanup(self.awake.stop)

    def tearDown(self):
        FakePC.release.set()
        for s in (self.broker, self.pc):
            s.shutdown()
            s.server_close()

    def conn(self):
        return http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)

    def test_status_reads_pass_through_without_switching(self):
        with patch.object(g, 'ensure') as ensure:
            c = self.conn()
            c.request('GET', '/v1/models', headers={'Authorization': 'Bearer t'})
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, b'{"data":[]}'))
        ensure.assert_not_called()
        self.assertEqual(FakePC.seen, [('GET', '/v1/models', 'Bearer t', None)])

    def test_generation_switches_first_and_streams(self):
        with patch.object(g, 'ensure') as ensure:
            c = self.conn()
            body = json.dumps({'model': 'm', 'stream': True}).encode()
            c.request('POST', '/v1/chat/completions', body=body, headers={'Content-Type': 'application/json'})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.read1(64), b'data: one\n\n')  # arrives before the upstream finishes
            FakePC.release.set()
            self.assertEqual(r.read(), b'data: two\n\n')
        ensure.assert_called_once_with('llama', hold=True, model='m')
        self.assertEqual(FakePC.seen[0][3], body)

    def test_failed_switch_is_503_and_never_reaches_the_pc(self):
        with patch.object(g, 'ensure', side_effect=RuntimeError('no')):
            c = self.conn()
            c.request('POST', '/v1/chat/completions', body=b'{}', headers={'Content-Type': 'application/json'})
            r = c.getresponse()
            self.assertEqual(r.status, 503)
            self.assertIn('could not switch', json.loads(r.read())['error']['message'])
        self.assertEqual(FakePC.seen, [])

    def test_unreachable_pc_is_502(self):
        dead = serve(g.Server(('127.0.0.1', 0), 'llama', ('127.0.0.1', 1)))
        try:
            c = http.client.HTTPConnection('127.0.0.1', dead.server_address[1], timeout=10)
            c.request('GET', '/health')
            self.assertEqual(c.getresponse().status, 502)
        finally:
            dead.shutdown()
            dead.server_close()

    def test_an_upstream_reply_stamps_awake_a_dead_upstream_clears_it(self):
        c = self.conn()
        c.request('GET', '/v1/models', headers={'Authorization': 'Bearer t'})  # any upstream answer proves the PC is up
        self.assertEqual(c.getresponse().status, 200)
        self.assertGreater(g._awake['at'], time.time() - 5)
        with patch.object(g.pc_net, 'pc_awake', side_effect=AssertionError('a stamped request probed port 22')) as awake:
            self.assertIsNone(g.ensure_awake('llama'))
        awake.assert_not_called()
        g._awake['at'] = time.time()  # a fresh stamp, then the PC turns out to be unreachable
        dead = serve(g.Server(('127.0.0.1', 0), 'llama', ('127.0.0.1', 1)))
        try:
            c = http.client.HTTPConnection('127.0.0.1', dead.server_address[1], timeout=10)
            c.request('GET', '/health')
            self.assertEqual(c.getresponse().status, 502)
        finally:
            dead.shutdown()
            dead.server_close()
        self.assertEqual(g._awake['at'], 0.0)  # distrust the stamp: the next generation request probes and can wake

    def test_only_generation_posts_need_the_gpu(self):
        self.assertTrue(g.needs_gpu('POST', '/v1/chat/completions'))
        self.assertTrue(g.needs_gpu('POST', '/v1/messages?beta=true'))
        for method, path in (('GET', '/v1/chat/completions'), ('POST', '/models/unload'), ('POST', '/load'),
                             ('GET', '/health'), ('GET', '/slots')):
            self.assertFalse(g.needs_gpu(method, path), (method, path))


    def test_cross_site_and_malformed_requests_never_reach_the_pc(self):
        body = b'{"model": "m"}'
        cases = [({'Content-Type': 'application/json', 'Origin': 'http://evil.example'}, 403),
                 ({'Content-Type': 'text/plain'}, 415),  # a "simple" cross-site form/fetch POST
                 ({'Content-Type': 'application/json', 'Host': 'evil.example:8080'}, 421)]  # DNS rebinding
        with patch.object(g, 'ensure') as ensure:
            for headers, code in cases:
                c = self.conn()
                c.request('POST', '/v1/chat/completions', body=body, headers=headers)
                self.assertEqual(c.getresponse().status, code, headers)
            c = self.conn()
            c.putrequest('POST', '/v1/chat/completions')
            c.putheader('Content-Type', 'application/json'); c.putheader('Content-Length', '-1'); c.endheaders()
            self.assertEqual(c.getresponse().status, 400)
        ensure.assert_not_called()
        self.assertEqual(FakePC.seen, [])

    def test_server_clients_pass_the_guard(self):
        h = {'Host': '192.168.0.2:8090', 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': '2'}
        self.assertIsNone(g.refuse('POST', '/v1/chat/completions', h))
        self.assertIsNone(g.refuse('GET', '/health', {'Host': 'localhost:8080'}))  # status reads need no JSON
        self.assertEqual(g.refuse('POST', '/v1/chat/completions', {'Host': 'strata.lan', 'Origin': 'https://strata.lan', 'Content-Type': 'application/json'})[0], 421)


    def test_basalt_pages_load_button_frees_the_gpu_first(self):
        basalt = serve(g.Server(('127.0.0.1', 0), 'basalt', ('127.0.0.1', self.pc.server_address[1])))
        try:
            with patch.object(g, 'ensure') as ensure, patch.object(g, 'remember') as remember:
                c = http.client.HTTPConnection('127.0.0.1', basalt.server_address[1], timeout=10)
                c.request('POST', '/load', body=b'{}', headers={'Content-Type': 'application/json'})
                r = c.getresponse(); FakePC.release.set(); r.read()
            ensure.assert_called_once_with('basalt', hold=False, model=None)  # a page Load holds no stream
            remember.assert_not_called()  # a load is not a request in the history
        finally:
            basalt.shutdown(); basalt.server_close()

    def test_kvllama_listener_has_parity_with_llama_listener(self):
        kv = serve(g.Server(('127.0.0.1', 0), 'kvllama', ('127.0.0.1', self.pc.server_address[1])))
        try:
            c = http.client.HTTPConnection('127.0.0.1', kv.server_address[1], timeout=10)
            with patch.object(g, 'ensure') as ensure:
                c.request('GET', '/v1/models', headers={'Authorization': 'Bearer client-key'})
                r = c.getresponse()
                self.assertEqual((r.status, r.read()), (200, b'{"data":[]}'))
                ensure.assert_not_called()
            self.assertEqual(FakePC.seen[0], ('GET', '/v1/models', 'Bearer client-key', None))
            FakePC.seen = []
            c = http.client.HTTPConnection('127.0.0.1', kv.server_address[1], timeout=10)
            c.request('POST', '/v1/chat/completions',
                      body=b'{"model":"qwen3.8-27b-long"}',
                      headers={'Content-Type': 'application/json', 'Origin': 'http://evil.example'})
            self.assertEqual(c.getresponse().status, 403)
            self.assertEqual(FakePC.seen, [])
            with patch.object(g, 'ensure') as ensure:
                c = http.client.HTTPConnection('127.0.0.1', kv.server_address[1], timeout=10)
                c.request('POST', '/v1/chat/completions',
                          body=json.dumps({'model': 'qwen3.8-27b-long', 'reasoning_effort': 'off', 'stream': True}).encode(),
                          headers={'Content-Type': 'application/json', 'Authorization': 'Bearer client-key'})
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                FakePC.release.set()
                self.assertEqual(r.read(), b'data: one\n\ndata: two\n\n')
            ensure.assert_called_once_with('kvllama', hold=True, model='qwen3.8-27b')
            self.assertEqual(FakePC.seen[0][2], 'Bearer client-key')
            sent = json.loads(FakePC.seen[0][3])
            self.assertEqual(sent['model'], 'qwen3.8-27b')
            self.assertEqual(sent['reasoning_effort'], 'medium')
            self.assertEqual(sent['chat_template_kwargs'], {'reasoning_effort': 'medium'})
        finally:
            kv.shutdown(); kv.server_close()


class EnsureTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        p = patch.object(g.ai_monitor, 'GPU_LOCK', __import__('pathlib').Path(d.name) / 'gpu.lock'); p.start(); self.addCleanup(p.stop)

    def run_ensure(self, engine, loaded, llama_busy, wait=True, game=False, kvllama_busy=False, model=None):
        """loaded: which Basalt engines are loaded, e.g. {'basalt': True}; returns the calls made, in order."""
        calls = []
        state = {'basalt': False, 'inkbasalt': False, 'q4basalt': False, 'nemobasalt': False, **loaded}
        with patch.object(g, 'basalt_loaded', side_effect=lambda e='basalt': state[e]), \
             patch.object(g, 'llama_busy', return_value=llama_busy), \
             patch.object(g, 'kvllama_busy', return_value=kvllama_busy), \
             patch.object(g, 'game_running', return_value=game), \
             patch.object(g.ai_monitor, 'basalt_post', side_effect=lambda p, port=8090, body=None: calls.append(f'{p}:{port}' + (f' {body["model"]}' if body else ''))), \
             patch.object(g.ai_monitor, 'unload_llama', side_effect=lambda: calls.append('unload-llama')), \
             patch.object(g.ai_monitor, 'unload_kvllama', side_effect=lambda: calls.append('unload-kvllama')), \
             patch.object(g.ai_monitor, 'basalt', return_value={'loaded': False}), \
             patch.object(g.ai_monitor, 'wait_basalt', return_value=wait), \
             patch.object(g.time, 'sleep', lambda *_: None):
            g.ensure(engine, model=model)
        return calls

    def test_cold_flash_start_names_the_requested_model(self):
        smart = 'qwen3.8-flash-smart-basalt'
        self.assertEqual(g.route(smart, {}), 'basalt')
        self.assertEqual(self.run_ensure('basalt', {'inkbasalt': True}, False, model=smart),
                         ['/unload:8093', '/v1/load:8090 ' + smart])
        self.assertEqual(self.run_ensure('basalt', {'basalt': True}, False, model=smart), [])  # Basalt swaps it itself
        self.assertEqual(self.run_ensure('basalt', {}, False, model='flash-next-x'), ['/load:8090'])
        self.assertEqual(self.run_ensure('inkbasalt', {}, False, model=smart), ['/load:8093'])

    def test_cold_q4basalt_start_names_the_requested_model_on_8095(self):
        q4 = 'qwen4-35b-a3b'
        self.assertEqual(g.route(q4, {}), 'q4basalt')
        self.assertEqual(self.run_ensure('q4basalt', {'inkbasalt': True}, False, model=q4),
                         ['/unload:8093', '/v1/load:8095 ' + q4])
        # a loaded engine unloads the other Basalt servers and the llama routers first:
        self.assertEqual(self.run_ensure('q4basalt', {'basalt': True, 'inkbasalt': True}, True, model=q4),
                         ['/unload:8090', '/unload:8093', 'unload-llama', '/v1/load:8095 ' + q4])
        self.assertEqual(self.run_ensure('q4basalt', {'q4basalt': True}, False, model=q4), [])  # already loaded

    def test_llama_request_unloads_basalt_only_when_loaded(self):
        self.assertEqual(self.run_ensure('llama', {'basalt': True}, False), ['/unload:8090'])
        self.assertEqual(self.run_ensure('llama', {'inkbasalt': True}, False), ['/unload:8093'])
        self.assertEqual(self.run_ensure('llama', {}, True), [])

    def test_basalt_swaps_with_llama_and_kvllama(self):
        # Basalt loaded -> a llama request unloads it (:8090); the reverse unloads llama/kvllama.
        self.assertEqual(self.run_ensure('basalt', {}, False), ['/load:8090'])
        self.assertEqual(self.run_ensure('basalt', {}, True), ['unload-llama', '/load:8090'])
        self.assertEqual(self.run_ensure('llama', {'basalt': True}, False), ['/unload:8090'])
        self.assertEqual(self.run_ensure('basalt', {'basalt': True}, False), [])
        with self.assertRaises(g.GamePaused):
            self.run_ensure('basalt', {}, False, game=True)

    def test_kvllama_swaps_with_llama_and_basalt_servers(self):
        self.assertEqual(self.run_ensure('kvllama', {}, True), ['unload-llama'])
        self.assertEqual(self.run_ensure('kvllama', {'basalt': True}, True), ['/unload:8090', 'unload-llama'])
        self.assertEqual(self.run_ensure('kvllama', {'inkbasalt': True}, False), ['/unload:8093'])
        self.assertEqual(self.run_ensure('kvllama', {}, False, kvllama_busy=True), [])
        self.assertEqual(self.run_ensure('llama', {}, False, kvllama_busy=True), ['unload-kvllama'])
        self.assertEqual(self.run_ensure('basalt', {}, False, kvllama_busy=True), ['unload-kvllama', '/load:8090'])
        self.assertEqual(self.run_ensure('inkbasalt', {}, False, kvllama_busy=True), ['unload-kvllama', '/load:8093'])

    def test_basalt_inkling_swaps_with_every_other_engine(self):
        # 25 Nov 2026: Inkling on Basalt (:8093) is a Basalt-style server: loaded with /load, freed with /unload.
        self.assertEqual(self.run_ensure('inkbasalt', {}, True, kvllama_busy=True), ['unload-llama', 'unload-kvllama', '/load:8093'])
        self.assertEqual(self.run_ensure('inkbasalt', {'basalt': True}, False), ['/unload:8090', '/load:8093'])
        self.assertEqual(self.run_ensure('inkbasalt', {'inkbasalt': True}, False), [])
        self.assertEqual(self.run_ensure('kvllama', {'inkbasalt': True}, False), ['/unload:8093'])
        self.assertEqual(self.run_ensure('basalt', {'inkbasalt': True}, False), ['/unload:8093', '/load:8090'])
        with self.assertRaises(g.GamePaused):
            self.run_ensure('inkbasalt', {}, False, game=True)

    def test_basalt_request_frees_llama_then_loads_basalt(self):
        self.assertEqual(self.run_ensure('basalt', {}, True), ['unload-llama', '/load:8090'])
        self.assertEqual(self.run_ensure('basalt', {'basalt': True}, False), [])

    def test_basalt_and_inkbasalt_swap_each_other_out(self):
        self.assertEqual(self.run_ensure('basalt', {'inkbasalt': True}, False), ['/unload:8093', '/load:8090'])
        self.assertEqual(self.run_ensure('inkbasalt', {'basalt': True}, False), ['/unload:8090', '/load:8093'])
        self.assertEqual(self.run_ensure('inkbasalt', {'inkbasalt': True}, True), ['unload-llama'])

    def test_basalt_is_not_loaded_while_a_game_runs(self):
        with self.assertRaises(g.GamePaused):
            self.run_ensure('basalt', {}, False, game=True)
        # Already loaded: nothing to load, so no refusal.
        self.assertEqual(self.run_ensure('basalt', {'basalt': True}, False, game=True), [])

    def test_only_known_clients_may_use_the_broker(self):
        for ip in ('127.0.0.1', '192.168.0.16', '192.168.0.21', '192.168.0.20', '192.168.0.29', '192.168.0.4', '::ffff:192.168.0.3'):
            self.assertTrue(g.client_allowed(ip), ip)
        for ip in ('192.168.0.55', '192.168.0.12', '10.0.0.5', '', None):
            self.assertFalse(g.client_allowed(ip), ip)

    def test_game_detection_is_a_refused_llama_port(self):
        with patch.object(g.ai_monitor.socket, 'create_connection', side_effect=ConnectionRefusedError):
            self.assertTrue(g.game_running())
        with patch.object(g.ai_monitor.socket, 'create_connection', side_effect=TimeoutError):
            self.assertFalse(g.game_running())  # PC asleep or unreachable is not a game

    def test_switch_that_never_finishes_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_ensure('basalt', {}, False, wait=False)


if __name__ == '__main__':
    unittest.main()


NAMES = {'basalt': 'qwen3.8-flash-basalt', 'inkbasalt': 'inkling-2-mini'}


class UnifiedPortTests(unittest.TestCase):
    """:8000, one URL for every model (2 Nov 2026): the request's model picks the engine."""

    def setUp(self):
        FakePC.seen = []
        FakePC.release = threading.Event()
        FakePC.release.set()
        self._ram = g.pc_ram_free_mib
        g.pc_ram_free_mib = lambda: None  # never read the real PC exporter from tests (RAM settle fails open)
        self.addCleanup(setattr, g, 'pc_ram_free_mib', self._ram)
        self._llama_ids = patch.object(g, 'llama_ids', return_value=[])
        self._llama_ids.start()
        self.addCleanup(self._llama_ids.stop)
        self.pc = serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakePC))
        self.broker = serve(g.Server(('127.0.0.1', 0), 'auto', ('127.0.0.1', 0)))
        self.broker.ports = {e: self.pc.server_address[1] for e in ('llama', 'kvllama', 'basalt', 'inkbasalt')}
        self.port = self.broker.server_address[1]
        self.patches = [patch.object(g, 'basalt_names', return_value=NAMES),
                        patch.object(g, 'llama_token', return_value='secret'),
                        patch.object(g.pc_net, 'pc_awake', return_value=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        for s in (self.broker, self.pc):
            s.shutdown()
            s.server_close()

    def post(self, model, auth=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        headers = {'Content-Type': 'application/json', **({'Authorization': auth} if auth else {})}
        c.request('POST', '/v1/chat/completions', body=json.dumps({'model': model}).encode(), headers=headers)
        r = c.getresponse()
        return r.status, r.read()

    def test_route_by_model_name(self):
        self.assertEqual(g.route('flash-next-coder-14b', NAMES), 'basalt')
        self.assertEqual(g.route('flash-next-8b', NAMES), 'basalt')
        self.assertEqual(g.route('FLASH-NEXT-8B', NAMES), 'basalt')
        self.assertEqual(g.route('flash-next-coder-q2', {}), 'basalt')   # a name the servers no longer report
        self.assertEqual(g.route('qwen3.8-27b', NAMES), 'kvllama')
        self.assertEqual(g.route('qwen3.8-27b-long', NAMES), 'kvllama')
        self.assertEqual(g.route('qwen3.8-27b-uncensored', NAMES), 'llama')  # retired: not on :8092
        self.assertEqual(g.route('qwen3.8-27b-heretic', NAMES), 'kvllama')
        self.assertEqual(g.route('gemma-4-26b-a4b', NAMES), 'llama')
        self.assertEqual(g.route(None, NAMES), 'llama')

    def test_flash_next_names_route_to_basalt(self):
        # 27 Nov 2026: the Basalt servers serve flash-next names; every flash-next name routes to Basalt.
        self.assertEqual(g.route('qwen3.8-flash-basalt', NAMES), 'basalt')
        self.assertEqual(g.route('QWEN3.8-FLASH-BASALT', NAMES), 'basalt')
        self.assertEqual(g.route('qwen3.8-flash-basalt', {}), 'basalt')   # Basalt not running: still its own engine
        self.assertEqual(g.route('flash-next-8b', NAMES), 'basalt')
        self.assertEqual(g.route('flash-next-coder-14b', NAMES), 'basalt')

    def test_basalt_request_switches_to_basalt(self):
        # NAMES['basalt'] is the retired IQ3 name; the switch is asked for the Flash id Basalt actually serves.
        with patch.object(g, 'ensure') as ensure:
            self.assertEqual(self.post(NAMES['basalt'])[0], 200)
        ensure.assert_called_once_with('basalt', hold=True, model=g.FLASH_MODEL)

    def test_basalt_request_switches_to_basalt_without_the_llama_token(self):
        with patch.object(g, 'ensure') as ensure:
            self.assertEqual(self.post(NAMES['basalt'])[0], 200)
        ensure.assert_called_once_with('basalt', hold=True, model=g.FLASH_MODEL)
        self.assertIsNone(FakePC.seen[0][2])

    def test_llama_request_gets_the_brokers_token_not_the_clients(self):
        with patch.object(g, 'ensure') as ensure, patch.object(g, 'llama_ids', return_value=['gemma-4-26b-a4b']):
            self.assertEqual(self.post('gemma-4-26b-a4b', auth='Bearer whatever')[0], 200)
        ensure.assert_called_once_with('llama', hold=True, model='gemma-4-26b-a4b')
        self.assertEqual(FakePC.seen[0][2], 'Bearer secret')
        FakePC.seen = []
        with patch.object(g, 'ensure') as ensure:
            self.assertEqual(self.post('qwen3.8-27b', auth='Bearer whatever')[0], 200)
        ensure.assert_called_once_with('kvllama', hold=True, model='qwen3.8-27b')
        self.assertEqual(FakePC.seen[0][2], 'Bearer secret')

    def test_kvllama_long_rewrites_model_and_applies_never_off_thinking(self):
        with patch.object(g, 'ensure') as ensure:
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('POST', '/v1/chat/completions',
                      body=json.dumps({'model': 'qwen3.8-27b-long', 'reasoning_effort': 'off'}).encode(),
                      headers={'Content-Type': 'application/json'})
            self.assertEqual(c.getresponse().status, 200)
            ensure.assert_called_once_with('kvllama', hold=True, model='qwen3.8-27b')
            sent = json.loads(FakePC.seen[-1][3])
            self.assertEqual(sent['model'], 'qwen3.8-27b')
            self.assertEqual(sent['reasoning_effort'], 'medium')
            self.assertEqual(sent['chat_template_kwargs'], {'reasoning_effort': 'medium'})
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('POST', '/v1/chat/completions',
                      body=json.dumps({'model': 'qwen3.8-27b-long', 'messages': []}).encode(),
                      headers={'Content-Type': 'application/json'})
            self.assertEqual(c.getresponse().status, 200)
            self.assertEqual(json.loads(FakePC.seen[-1][3]), {'model': 'qwen3.8-27b', 'messages': []})
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('POST', '/v1/chat/completions',
                      body=json.dumps({'model': 'qwen3.8-27b', 'chat_template_kwargs': {'enable_thinking': False}}).encode(),
                      headers={'Content-Type': 'application/json'})
            self.assertEqual(c.getresponse().status, 200)
            sent = json.loads(FakePC.seen[-1][3])
            self.assertEqual(sent['reasoning_effort'], 'medium')
            self.assertNotIn('enable_thinking', sent['chat_template_kwargs'])

    def test_llama_reasoning_effort_is_normalized_and_copied_to_template_kwargs(self):
        with patch.object(g, 'ensure'):
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('POST', '/v1/chat/completions',
                      body=json.dumps({'model': 'qwen3.8-27b-uncensored', 'reasoning_effort': 'high'}).encode(),
                      headers={'Content-Type': 'application/json'})
            self.assertEqual(c.getresponse().status, 200)
            sent = json.loads(FakePC.seen[-1][3])
            self.assertEqual(sent['reasoning_effort'], 'xhigh')
            self.assertEqual(sent['chat_template_kwargs'], {'reasoning_effort': 'xhigh'})
        self.assertEqual(json.loads(g.llama_body(b'{"reasoning_effort":"minimal"}')),
                         {'reasoning_effort': 'low', 'chat_template_kwargs': {'reasoning_effort': 'low'}})
        self.assertEqual(json.loads(g.llama_body(b'{"reasoning_effort":"off"}')),
                         {'reasoning_effort': 'none', 'chat_template_kwargs': {'enable_thinking': False}})

    def test_qwen_27b_family_never_runs_without_thinking(self):
        for model in ('qwen3.8-27b', 'qwen3.8-27b-long', 'qwen3.8-27b-uncensored', 'qwen3.8-27b-heretic'):
            for ask in ({'reasoning_effort': 'off'}, {'reasoning_effort': 'none'},
                        {'chat_template_kwargs': {'enable_thinking': False}},
                        {'reasoning_effort': 'none', 'chat_template_kwargs': {'enable_thinking': False, 'x': 1}}):
                sent = json.loads(g.llama_body(json.dumps({'model': model, **ask}).encode()))
                self.assertEqual(sent['reasoning_effort'], 'medium', (model, ask))
                self.assertNotIn('enable_thinking', sent['chat_template_kwargs'], (model, ask))
                self.assertEqual(sent['chat_template_kwargs']['reasoning_effort'], 'medium')
        # levels other than off are kept; a plain request is passed through unchanged
        self.assertEqual(json.loads(g.llama_body(b'{"model":"qwen3.8-27b","reasoning_effort":"low"}'))['reasoning_effort'], 'low')
        self.assertEqual(g.llama_body(b'{"model":"qwen3.8-27b","messages":[]}'), b'{"model":"qwen3.8-27b","messages":[]}')

    def test_basalt_never_runs_without_thinking(self):
        for ask, gone in (({'reasoning_effort': 'none'}, 'reasoning_effort'), ({'reasoning_effort': 'OFF'}, 'reasoning_effort'),
                          ({'enable_thinking': False}, 'enable_thinking'), ({'thinking': False}, 'thinking'),
                          ({'reasoning': {'effort': 'none'}}, 'reasoning')):
            sent = json.loads(g.basalt_body(json.dumps({'model': 'qwen3.8-flash-basalt', **ask}).encode()))
            self.assertNotIn(gone, sent, ask)
        sent = json.loads(g.basalt_body(b'{"model":"m","chat_template_kwargs":{"enable_thinking":false,"reasoning_effort":"none","x":1}}'))
        self.assertEqual(sent['chat_template_kwargs'], {'x': 1})
        keep = b'{"model":"qwen3.8-flash-basalt","reasoning_effort":"medium","messages":[]}'
        self.assertIs(g.basalt_body(keep), keep)                   # untouched bytes when nothing asks for no thinking
        self.assertEqual(g.basalt_body(b'not json'), b'not json')
        self.assertEqual(g.ALWAYS_THINK_ENGINES, ('basalt',))      # the Basalt servers are not changed

    def test_gemma_may_still_turn_thinking_off(self):
        sent = json.loads(g.llama_body(b'{"model":"gemma-4-26b-a4b","reasoning_effort":"off"}'))
        self.assertEqual(sent['reasoning_effort'], 'none')
        self.assertEqual(sent['chat_template_kwargs'], {'enable_thinking': False})

    def test_basalt_inkling_keeps_reasoning_effort_unchanged(self):
        with patch.object(g, 'ensure'):
            for effort in ('high', 'minimal', 'medium', 'none'):
                c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
                payload = json.dumps({'model': 'inkling-2-mini', 'messages': [], 'reasoning_effort': effort}).encode()
                c.request('POST', '/v1/chat/completions', body=payload,
                          headers={'Content-Type': 'application/json'})
                self.assertEqual(c.getresponse().status, 200)
                sent = json.loads(FakePC.seen[-1][3])
                self.assertEqual(sent['reasoning_effort'], effort)
                self.assertNotIn('chat_template_kwargs', sent)

    def test_models_lists_every_engine(self):
        with patch.object(g.ai_monitor, 'fetch', return_value={'data': [{'id': 'qwen3.8-27b'}, {'id': 'gemma-4-26b-a4b'}]}):
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('GET', '/v1/models')
            ids = [m['id'] for m in json.loads(c.getresponse().read())['data']]
        self.assertEqual(ids, ['qwen3.8-27b', 'gemma-4-26b-a4b', g.FLASH_MODEL, NAMES['inkbasalt']])

    def test_models_merges_kvllama_dedupes_drops_long_and_survives_8092_down(self):
        def fake_fetch(url, token=None):
            if ':8092/' in url:
                return {'data': [{'id': 'qwen3.8-27b', 'status': {'value': 'loaded'}}, {'id': 'qwen3.8-27b-long'}]}
            return {'data': [{'id': 'qwen3.8-27b', 'status': {'value': 'unloaded'}},
                             {'id': 'qwen3.8-27b-long'},
                             {'id': 'gemma-4-26b-a4b', 'status': {'value': 'unloaded'}}]}
        with patch.object(g.ai_monitor, 'fetch', side_effect=fake_fetch):
            data = g.all_models()['data']
        self.assertEqual([m['id'] for m in data], ['qwen3.8-27b', 'gemma-4-26b-a4b', g.FLASH_MODEL, NAMES['inkbasalt']])
        self.assertEqual(data[0]['status'], {'value': 'loaded'})  # kvllama wins on duplicate id

        def fake_fetch_kv_down(url, token=None):
            if ':8092/' in url:
                raise TimeoutError('down')
            return {'data': [{'id': 'gemma-4-26b-a4b'}, {'id': 'qwen3.8-27b-long'}]}
        with patch.object(g.ai_monitor, 'fetch', side_effect=fake_fetch_kv_down):
            ids = [m['id'] for m in g.all_models()['data']]
        self.assertEqual(ids, ['gemma-4-26b-a4b', g.FLASH_MODEL, NAMES['inkbasalt']])

    # ---- Part A (SPEC-flash-smart-dashboard-20261130): Flash Smart is the only Flash model on :8090 ----

    def post_raw(self, payload):
        """POST bytes as they are, so a byte-for-byte test sees the broker's own output."""
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('POST', '/v1/chat/completions', body=payload, headers={'Content-Type': 'application/json'})
        r = c.getresponse()
        return r.status, r.read()

    def test_a1_models_lists_flash_smart_and_never_the_retired_iq3_id(self):
        # NAMES['basalt'] is what :8090 /health reports: the retired IQ3 name, which stays in the Basalt config until
        # Claude removes it. The list must name Flash Smart, once, and never that name.
        with patch.object(g.ai_monitor, 'fetch', return_value={'data': []}):
            models = g.all_models()['data']
        ids = [m['id'] for m in models]
        self.assertIn(g.FLASH_MODEL, ids)
        self.assertNotIn(g.FLASH_MODEL_RETIRED, ids)
        self.assertEqual(ids.count(g.FLASH_MODEL), 1)
        self.assertEqual([m['owned_by'] for m in models if m['id'] == g.FLASH_MODEL], ['basalt'])

    def test_a1_models_lists_one_flash_smart_row_when_health_already_reports_it(self):
        names = {'basalt': g.FLASH_MODEL, 'inkbasalt': NAMES['inkbasalt']}
        with patch.object(g, 'basalt_names', return_value=names), \
             patch.object(g.ai_monitor, 'fetch', return_value={'data': []}):
            ids = [m['id'] for m in g.all_models()['data']]
        self.assertEqual(ids.count(g.FLASH_MODEL), 1)
        self.assertNotIn(g.FLASH_MODEL_RETIRED, ids)

    def test_a2_every_basalt_name_is_rewritten_to_flash_smart(self):
        # The retired id, any flash-next name, any other basalt name: Basalt answers 404 to a name it does not serve.
        for model in ('qwen3.8-flash-basalt', 'flash-next-8b', 'flash-next-coder-14b', 'some-basalt-build',
                      g.FLASH_MODEL):
            with patch.object(g, 'ensure'):
                status, _ = self.post_raw(json.dumps({'model': model, 'messages': []}).encode())
            self.assertEqual(status, 200, model)
            self.assertEqual(json.loads(FakePC.seen[-1][3])['model'], g.FLASH_MODEL, model)

    def test_a2_flash_smart_body_passes_byte_for_byte(self):
        raw = b'{"messages":[],"model":"qwen3.8-flash-smart-basalt","temperature":0.7}'
        self.assertIs(g.rewrite_flash_model(raw), raw)      # same bytes, not a re-dump
        with patch.object(g, 'ensure'):
            self.assertEqual(self.post_raw(raw)[0], 200)
        self.assertEqual(FakePC.seen[-1][3], raw)           # ...and unchanged on the wire to the PC

    def test_a2_rewrite_changes_only_the_model_name(self):
        sent = json.loads(g.rewrite_flash_model(b'{"model":"qwen3.8-flash-basalt","messages":[{"role":"user",'
                                                b'"content":"hi"}],"reasoning_effort":"medium","stream":true,'
                                                b'"max_tokens":64}'))
        self.assertEqual(sent, {'model': g.FLASH_MODEL, 'messages': [{'role': 'user', 'content': 'hi'}],
                                'reasoning_effort': 'medium', 'stream': True, 'max_tokens': 64})
        self.assertEqual(g.rewrite_flash_model(b'not json'), b'not json')      # a body that is not JSON goes as it came
        self.assertEqual(g.rewrite_flash_model(b''), b'')
        self.assertEqual(g.rewrite_flash_model(b'{"messages":[]}'), b'{"messages":[]}')  # no model: nothing to name

    def test_a2_rewrite_lands_before_the_history_row_and_the_switch(self):
        rows = []
        with patch.object(g, 'ensure', side_effect=RuntimeError('no swap')), \
             patch.object(g, 'remember', side_effect=lambda r: rows.append(r)):
            status, _ = self.post_raw(json.dumps({'model': 'qwen3.8-flash-basalt', 'messages': []}).encode())
        self.assertEqual(status, 503)
        self.assertEqual([(r['model'], r['engine']) for r in rows], [(g.FLASH_MODEL, 'basalt')])
        self.assertEqual(FakePC.seen, [])   # the swap failed, so the PC saw nothing: the row alone proves the new name

    def test_a3_names_routed_to_other_engines_keep_their_model(self):
        for model in ('qwen3.8-27b', 'qwen3.8-27b-heretic', 'gemma-4-26b-a4b', 'inkling-2-mini'):
            with patch.object(g, 'ensure'):
                self.assertEqual(self.post_raw(json.dumps({'model': model}).encode())[0], 200, model)
            self.assertEqual(json.loads(FakePC.seen[-1][3])['model'], model, model)

    def test_a3_a_cold_basalt_start_loads_flash_smart_by_name(self):
        # ensure() hands row['model'] to _switch(), which names it on /v1/load, so the rewritten name is what a cold
        # start loads (run_ensure in EnsureTests checks the /v1/load call itself).
        with patch.object(g, 'ensure', return_value=None) as ensure:
            self.assertEqual(self.post('qwen3.8-flash-basalt')[0], 200)
        self.assertEqual(ensure.call_args.kwargs['model'], g.FLASH_MODEL)

    def test_llama_model_status_passes_through_for_the_approver(self):
        listed = {'data': [{'id': 'qwen3.8-27b', 'status': {'value': 'loaded'}}]}
        with patch.object(g.ai_monitor, 'fetch', return_value=listed):
            data = g.all_models()['data']
        self.assertEqual(data[0]['status'], {'value': 'loaded'})
        self.assertNotIn('status', data[1])  # Basalt entries carry none, so a judge never picks a Basalt server
        self.assertEqual(FakePC.seen, [])

    def test_unknown_or_missing_model_is_refused_before_any_swap(self):
        with patch.object(g, 'llama_ids', return_value=['qwen3.8-27b']), patch.object(g, 'ensure') as ensure:
            self.assertEqual(self.post('gpt-4o-mini')[0], 404)
            self.assertEqual(self.post('')[0], 400)
        ensure.assert_not_called()
        self.assertEqual(FakePC.seen, [])

    def test_other_paths_and_bad_bodies_never_reach_the_pc(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('POST', '/models/unload', body=b'{}', headers={'Content-Type': 'application/json'})
        self.assertEqual(c.getresponse().status, 404)
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('POST', '/v1/chat/completions', body=b'[1]', headers={'Content-Type': 'application/json'})
        self.assertEqual(c.getresponse().status, 400)
        self.assertEqual(FakePC.seen, [])



class DrainTests(unittest.TestCase):
    """A swap waits for the other engine's streaming replies (Sonnet audit, 2 Nov 2026)."""

    def setUp(self):
        self.p = [patch.object(g, '_switch', return_value=[]), patch.object(g.ai_monitor, 'gpu_switch')]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        for e in g._inflight:
            g._inflight[e] = 0

    def test_swap_waits_until_the_other_engines_stream_ends(self):
        g.ensure('basalt', hold=True)
        self.assertEqual(g._inflight['basalt'], 1)
        done = threading.Event()
        t = threading.Thread(target=lambda: (g.ensure('llama', hold=True), done.set()))
        t.start()
        self.assertFalse(done.wait(1.5))   # still waiting: the basalt reply is streaming
        g.release('basalt')
        self.assertTrue(done.wait(5))
        self.assertEqual(g._inflight, {'llama': 1, 'kvllama': 0, 'q4basalt': 0, 'basalt': 0, 'inkbasalt': 0, 'nemobasalt': 0})
        g.release('llama')
        g.ensure('kvllama', hold=True)
        done2 = threading.Event()
        t2 = threading.Thread(target=lambda: (g.ensure('inkbasalt', hold=True), done2.set()))
        t2.start()
        self.assertFalse(done2.wait(0.3))
        g.release('kvllama')
        self.assertTrue(done2.wait(5))
        self.assertEqual(g._inflight, {'llama': 0, 'kvllama': 0, 'q4basalt': 0, 'basalt': 0, 'inkbasalt': 1, 'nemobasalt': 0})

    def test_same_engine_requests_do_not_wait(self):
        g.ensure('basalt', hold=True)
        t0 = time.time()
        g.ensure('basalt', hold=True)
        self.assertLess(time.time() - t0, 0.5)
        self.assertEqual(g._inflight['basalt'], 2)

    def test_drain_gives_up_after_its_timeout(self):
        g._inflight['basalt'] = 1
        self.assertFalse(g.drain('llama', timeout=0.2))


def _convo(steps, result='same answer', args='{"command": "grep -n foo x"}', tail=()):
    """A user message, then `steps` identical tool steps (assistant tool call + its result)."""
    msgs = [{'role': 'system', 'content': 'rules'}, {'role': 'user', 'content': 'fix it'}]
    for n in range(steps):
        msgs.append({'role': 'assistant', 'content': None, 'reasoning_content': f'try {n}',
                     'tool_calls': [{'id': f'c{n}', 'type': 'function', 'function': {'name': 'bash', 'arguments': args}}]})
        msgs.append({'role': 'tool', 'tool_call_id': f'c{n}', 'content': result(n) if callable(result) else result})
    return msgs + list(tail)


class LoopGuardTests(unittest.TestCase):
    """11 Nov 2026: one tool call repeated with the same result 55-80 times. Normal sessions never repeat a step
    more than twice, so the 3rd identical step gets a note and the 6th is refused before any GPU swap."""

    def test_the_run_counts_identical_steps_at_the_end_only(self):
        self.assertEqual(g.loop_run(_convo(1)), 1)
        self.assertEqual(g.loop_run(_convo(5)), 5)
        self.assertEqual(g.loop_run(_convo(5, result=lambda n: f'line {n}')), 1)        # results change: polling
        self.assertEqual(g.loop_run(_convo(5, tail=[{'role': 'user', 'content': 'go on'}])), 0)  # Ryan spoke
        self.assertEqual(g.loop_run(_convo(0)), 0)
        self.assertEqual(g.loop_run(None), 0)
        # arguments compare as JSON, so key order and spacing do not hide a repeat
        msgs = _convo(2) + _convo(1, args='{ "command":"grep -n foo x" }')[2:]
        for i, m in enumerate(msgs[2:]):
            if m['role'] == 'assistant':
                m['tool_calls'][0]['id'] = m['tool_calls'][0]['id'] + str(i)
        self.assertEqual(g.loop_run(msgs), 3)

    def test_a_different_step_in_between_ends_the_run(self):
        msgs = _convo(3)
        msgs[4]['tool_calls'][0]['function']['arguments'] = '{"command": "ls"}'   # the 2nd step differs
        self.assertEqual(g.loop_run(msgs), 1)

    def test_parallel_calls_count_as_one_step(self):
        msgs = [{'role': 'user', 'content': 'x'}]
        for n in range(3):
            msgs.append({'role': 'assistant', 'tool_calls': [
                {'id': f'a{n}', 'function': {'name': 'read', 'arguments': '{"path": "a"}'}},
                {'id': f'b{n}', 'function': {'name': 'read', 'arguments': '{"path": "b"}'}}]})
            msgs += [{'role': 'tool', 'tool_call_id': f'a{n}', 'content': 'A'},
                     {'role': 'tool', 'tool_call_id': f'b{n}', 'content': [{'type': 'text', 'text': 'B'}]}]
        self.assertEqual(g.loop_run(msgs), 3)

    def test_the_note_goes_on_the_last_result_from_the_third_step(self):
        for steps in (1, 2):
            body = json.dumps({'model': 'm', 'messages': _convo(steps)}).encode()
            self.assertEqual(g.loop_guard(body), (body, steps))   # untouched
        sent, run = g.loop_guard(json.dumps({'model': 'm', 'messages': _convo(3)}).encode())
        msgs = json.loads(sent)['messages']
        self.assertEqual(run, 3)
        self.assertEqual(msgs[:-1], _convo(3)[:-1])               # the cached prefix is unchanged
        self.assertTrue(msgs[-1]['content'].startswith('same answer\n\n[Homelab broker: you have now made'))
        self.assertIn('3 times in a row', msgs[-1]['content'])
        listed = _convo(4, result=[{'type': 'text', 'text': 'same'}])
        msgs = json.loads(g.loop_guard(json.dumps({'messages': listed}).encode())[0])['messages']
        self.assertEqual(msgs[-1]['content'][0], {'type': 'text', 'text': 'same'})
        self.assertIn('Do not call it again', msgs[-1]['content'][-1]['text'])
        self.assertEqual(g.loop_guard(b'not json'), (b'not json', 0))

    def test_the_sixth_identical_step_is_refused_before_any_swap(self):
        FakePC.seen = []
        pc = serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakePC))
        broker = serve(g.Server(('127.0.0.1', 0), 'auto', ('127.0.0.1', 0)))
        broker.ports = {e: pc.server_address[1] for e in ('llama', 'kvllama', 'basalt', 'inkbasalt')}
        FakePC.release.set()
        try:
            with patch.object(g, 'basalt_names', return_value=NAMES), patch.object(g, 'llama_token', return_value='t'), \
                 patch.object(g, 'llama_ids', return_value=['gemma-4-26b-a4b']), \
                 patch.object(g.pc_net, 'pc_awake', return_value=True), \
                 patch.object(g, 'ensure') as ensure, patch.object(g, 'remember') as remember:
                def post(steps, model='qwen3.8-27b'):
                    c = http.client.HTTPConnection('127.0.0.1', broker.server_address[1], timeout=10)
                    c.request('POST', '/v1/chat/completions', headers={'Content-Type': 'application/json'},
                              body=json.dumps({'model': model, 'messages': _convo(steps)}).encode())
                    r = c.getresponse()
                    return r.status, r.read()
                self.assertEqual(post(5)[0], 200)
                self.assertIn('5 times in a row', json.loads(FakePC.seen[-1][3])['messages'][-1]['content'])
                ensure.reset_mock(); FakePC.seen = []
                for model in ('qwen3.8-27b', 'gemma-4-26b-a4b', NAMES['basalt']):    # kvllama, llama, Basalt
                    status, raw = post(6, model)
                    self.assertEqual(status, 409)
                    message = json.loads(raw)['error']['message']
                    self.assertIn('Loop guard', message)
                ensure.assert_not_called()
                self.assertEqual(FakePC.seen, [])
                self.assertEqual(remember.call_args[0][0]['swap'], 'loop')
        finally:
            for s in (broker, pc):
                s.shutdown(); s.server_close()
        # pi retries an error whose text matches its retry list; this one must not, or the loop just goes on
        for word in ('429', '500', '502', '503', 'rate limit', 'overloaded', 'timeout', 'timed out', 'terminated',
                     'server error', 'internal error', 'try your request again', 'unavailable', 'connection'):
            self.assertNotIn(word, message.lower())


_VOCAB = ('container image digest registry version tag pull rollback compose volume network bridge port mapping '
          'healthcheck backup snapshot restic retention schedule cron timer journal unit service socket kernel module '
          'firmware partition sector offset checksum boot loader device tree overlay driver memory cache queue lease '
          'session broker engine prompt token window draft expert layer context budget sampler penalty template').split()


def _reasoning(n=58):   # varied like real thinking; ends on a normal line (a short line right before filler is cut too)
    import random
    rnd = random.Random(n)
    lines = []
    for i in range(n):   # real reasoning repeats a few short lines too ('Good.', 'Let me check.'): never a cut point
        words = rnd.sample(_VOCAB, 9)
        lines.append(f'Step {i}: the {words[0]} and {words[1]} look fine, but the {words[2]} {words[3]} needs a check '
                     f'against the {words[4]} {words[5]} before the {words[6]}, {words[7]} or {words[8]} change.')
        if i % 6 == 5:
            lines.append(('Good.', 'Let me check.')[i % 2])
    return '\n\n'.join(lines)


def _opening(n=58):
    """What a filler-looped block keeps: its reasoning up to the first short line that repeats (8 Dec: cutab.py)."""
    text = _reasoning(n)
    return text[:min(i for i in (text.find('\n\nGood.'), text.find('\n\nLet me check.')) if i >= 0)]


FILLER = ['OK.', 'Here.', 'Let me write it.', 'Making the call.', "I'll make the tool call."]


def _looped(n=58, reps=240):
    tail = [FILLER[i % len(FILLER)] for i in range(reps)]
    tail.insert(100, 'I need to break this loop. Let me just write the tool call now, with the exact command.')
    return _reasoning(n) + '\n\n' + '\n\n'.join(tail)


def _chat(thinking, field='reasoning_content'):
    return [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'summary'},
            {'role': 'assistant', 'content': None, field: thinking,
             'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'bash', 'arguments': '{"command": "ls"}'}}]},
            {'role': 'tool', 'tool_call_id': 'c1', 'content': 'ok'}]


class ThinkingTrimTest(unittest.TestCase):
    def test_detector(self):
        self.assertTrue(g.thinking_looped(_looped()))
        self.assertFalse(g.thinking_looped(_reasoning()))
        self.assertFalse(g.thinking_looped(None))
        self.assertFalse(g.thinking_looped(('\n'.join(['...', '}', 'return x'] * 200))[:2900]))   # short code: never

    def test_a_looped_earlier_turn_is_cut_back_to_its_reasoning(self):
        for field in ('reasoning_content', 'reasoning'):
            sent, n = g.trim_looped_thinking(json.dumps({'model': 'm', 'messages': _chat(_looped(), field)}).encode())
            msgs = json.loads(sent)['messages']
            self.assertEqual(n, 1)
            self.assertEqual(msgs[2][field], _opening())                 # the opening kept, the loop gone
            self.assertEqual(msgs[2]['tool_calls'], _chat('')[2]['tool_calls'])
            self.assertEqual([m for i, m in enumerate(msgs) if i != 2], [m for i, m in enumerate(_chat('')) if i != 2])

    def test_an_inline_tic_is_cut_back_too(self):
        tic = ' '.join(('hmm, hmm, hmm: hmm \u2713',) * 400)            # chat 89848, 8 Dec: no short lines at all
        self.assertTrue(g.thinking_looped(_reasoning() + '\n\n' + tic))
        sent, n = g.trim_looped_thinking(json.dumps({'messages': _chat(_reasoning() + '\n\n' + tic)}).encode())
        kept = json.loads(sent)['messages'][2]['reasoning_content']
        self.assertEqual(n, 1)
        self.assertTrue(_reasoning().startswith(kept))                 # unaltered reasoning, none of the tic
        self.assertGreater(len(kept), len(_reasoning()) - g.INLINE_WIN - g.INLINE_STEP)   # loses at most a window
        self.assertEqual(_reasoning()[len(kept):len(kept) + 2], '\n\n')   # cut at a line start, never mid-line
        sent, n = g.trim_looped_thinking(json.dumps({'messages': _chat(tic)}).encode())   # all tic: thinking dropped
        self.assertEqual(n, 1)
        self.assertNotIn('reasoning_content', json.loads(sent)['messages'][2])

    def test_flagged_without_a_bad_region_is_left_alone(self):
        # half the tail is repeated filler, but never 9 of 12 lines in a row (one Inkling block, 1 Dec): nothing to cut
        mixed = _reasoning() + '\n\n' + '\n\n'.join(f'{FILLER[i % 5]}\n\n{line}' for i, line in
                                                    enumerate(_reasoning(40).split('\n\n')))
        self.assertTrue(g.thinking_looped(mixed))
        self.assertEqual(g.trim_thinking(mixed), mixed)
        body = json.dumps({'messages': _chat(mixed)}).encode()
        self.assertEqual(g.trim_looped_thinking(body), (body, 0))

    def test_reasoning_sent_as_parts(self):
        parts = [{'type': 'text', 'text': _reasoning()}, {'type': 'text', 'text': '\n\n' + '\n\n'.join(FILLER * 48)}]
        sent, n = g.trim_looped_thinking(json.dumps({'messages': _chat(parts)}).encode())
        self.assertEqual((n, json.loads(sent)['messages'][2]['reasoning_content']), (1, _opening()))

    def test_trimming_is_stable_so_the_prompt_cache_survives(self):
        once = g.trim_looped_thinking(json.dumps({'messages': _chat(_looped())}).encode())[0]
        self.assertEqual(g.trim_looped_thinking(once), (once, 0))
        self.assertEqual(g.trim_looped_thinking(json.dumps({'messages': _chat(_looped())}).encode())[0], once)

    def test_normal_bodies_pass_byte_for_byte(self):
        recovered = _reasoning(20) + '\n\n' + '\n\n'.join(FILLER * 6) + '\n\n' + _reasoning()   # a stall it got out of
        self.assertFalse(g.thinking_looped(recovered))
        for body in (json.dumps({'messages': _chat(_reasoning())}).encode(), b'not json', b'', None,
                     json.dumps({'messages': _chat(recovered)}).encode(),
                     json.dumps({'prompt': 'x'}).encode(), json.dumps([1, 2]).encode()):
            self.assertEqual(g.trim_looped_thinking(body), (body, 0))

    def test_the_last_message_is_never_touched(self):
        msgs = _chat(_looped())[:3]                     # a prefill the client continues
        body = json.dumps({'messages': msgs}).encode()
        self.assertEqual(g.trim_looped_thinking(body), (body, 0))

    def test_off_switch(self):
        body = json.dumps({'messages': _chat(_looped())}).encode()
        with patch.object(g, 'THINK_TRIM', False):
            self.assertEqual(g.trim_looped_thinking(body), (body, 0))

    def test_the_engine_gets_the_trimmed_history(self):
        FakePC.seen = []
        pc = serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakePC))
        broker = serve(g.Server(('127.0.0.1', 0), 'auto', ('127.0.0.1', 0)))
        broker.ports = {e: pc.server_address[1] for e in ('llama', 'kvllama', 'basalt', 'inkbasalt', 'q4basalt')}
        FakePC.release.set()
        try:
            with patch.object(g, 'basalt_names', return_value=NAMES), patch.object(g, 'llama_token', return_value='t'), \
                 patch.object(g, 'llama_ids', return_value=['gemma-4-26b-a4b']), \
                 patch.object(g.pc_net, 'pc_awake', return_value=True), \
                 patch.object(g, 'ensure'), patch.object(g, 'remember'), patch.object(g, 'log') as log, \
                 patch.object(g, 'maybe_cancel_sleep'):
                c = http.client.HTTPConnection('127.0.0.1', broker.server_address[1], timeout=10)
                c.request('POST', '/v1/chat/completions', headers={'Content-Type': 'application/json'},
                          body=json.dumps({'model': 'qwen3.8-27b', 'messages': _chat(_looped())}).encode())
                self.assertEqual(c.getresponse().status, 200)
                self.assertEqual(json.loads(FakePC.seen[-1][3])['messages'][2]['reasoning_content'], _opening())
                self.assertTrue(any('thinking trim' in str(a) for a in log.call_args_list))
        finally:
            for s in (broker, pc):
                s.shutdown(); s.server_close()
