"""A Basalt load cut off by a server restart is asked again (7 Dec 2026: the PC's resume task restarted Qwen4 9 s
into the broker's load after a wake; the request failed with 'switch failed: connection reset')."""
import unittest
from unittest.mock import patch

import gpu_broker as g


class LoadRetry(unittest.TestCase):
    def test_reset_mid_load_waits_for_the_new_server_and_loads_again(self):
        posts, probes = [], []

        def post(path, port=8090, body=None):
            posts.append(path)
            if len(posts) == 1:
                raise ConnectionResetError(104, 'Connection reset by peer')
            return 200

        def health(port=8090):
            probes.append(port)
            if len(probes) < 3:
                raise ConnectionRefusedError('server restarting')
            return {'loaded': False}

        with patch.object(g.ai_monitor, 'basalt_post', post), patch.object(g.ai_monitor, 'basalt', health), \
                patch.object(g.ai_monitor, 'wait_basalt', lambda *a, **k: True):
            g.load_basalt('q4basalt', None, sleep=lambda s: None)
        self.assertEqual(posts, ['/load', '/load'])  # asked again once the new server answered
        self.assertEqual(len(probes), 3)

    def test_gives_up_after_the_last_attempt(self):
        def post(path, port=8090, body=None):
            raise ConnectionResetError(104, 'Connection reset by peer')

        with patch.object(g.ai_monitor, 'basalt_post', post), patch.object(g.ai_monitor, 'basalt', lambda port=8090: {}), \
                patch.object(g.ai_monitor, 'wait_basalt', lambda *a, **k: True):
            with self.assertRaises(ConnectionResetError):
                g.load_basalt('q4basalt', None, sleep=lambda s: None)

    def test_named_cold_start_is_kept_on_the_retry(self):
        posts = []

        def post(path, port=8090, body=None):
            posts.append((path, body))
            if len(posts) == 1:
                raise ConnectionResetError(104, 'reset')
            return 200

        model = next(iter(g.QWEN4_MODELS))
        with patch.object(g.ai_monitor, 'basalt_post', post), patch.object(g.ai_monitor, 'basalt', lambda port=8090: {}), \
                patch.object(g.ai_monitor, 'wait_basalt', lambda *a, **k: True):
            g.load_basalt('q4basalt', model, sleep=lambda s: None)
        self.assertEqual(posts, [('/v1/load', {'model': model})] * 2)


    def test_nemo_cold_start_names_the_model(self):
        posts = []

        def post(path, port=8090, body=None):
            posts.append((path, port, body))
            return 200

        with patch.object(g.ai_monitor, 'basalt_post', post), patch.object(g.ai_monitor, 'basalt', lambda port=8090: {}), \
                patch.object(g.ai_monitor, 'wait_basalt', lambda *a, **k: True):
            g.load_basalt('nemobasalt', 'nemochonk-nano-95b-uncensored', sleep=lambda s: None)
        self.assertEqual(posts, [('/v1/load', 8096, {'model': 'nemochonk-nano-95b-uncensored'})])


if __name__ == '__main__':
    unittest.main()
