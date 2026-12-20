"""GPU test-job lease rules (SPEC-gpu-jobs-20261219, Part 1)."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import gpu_broker as g


def reset_lease():
    for key, value in (('key', None), ('client', None), ('since', 0.0), ('last_req', 0.0),
                       ('release_at', float('inf')), ('state', None), ('entered', False),
                       ('engine', None), ('busy', 0), ('job', None)):
        g._lease[key] = value
    del g._queue[:]
    g._job_refusals.clear()
    g._job_prepare_workers.clear()


def handler(client='192.168.0.3'):
    h = g.Handler.__new__(g.Handler)
    h.client_address = (client, 12345)
    h.headers = {'X-Dashboard-Action': '1'}
    h._lease_counted = False

    def reply(payload, code=200):
        h.result = (code, payload)
        return h.result

    def fail(code, message, retry_after=None):
        h.result = (code, {'error': {'message': message}})
        return h.result

    h.reply_json = reply
    h.fail = fail
    return h


class OpenConnection:
    def gettimeout(self):
        return 1

    def settimeout(self, value):
        pass

    def recv(self, count):
        raise BlockingIOError


class JobLeaseTests(unittest.TestCase):
    def setUp(self):
        reset_lease()
        self.patches = [
            patch.object(g, 'QUEUE_ENABLED', True),
            patch.object(g, 'JOB_WAIT_S', 0),
            patch.object(g, 'JOB_POLL_S', 0.01),
            patch.object(g, 'QUEUE_KEEPALIVE_S', 0.01),
            patch.object(g, 'LEASE_IDLE_S', 1000),
            patch.object(g, 'FAIR_HOLD_S', 1000),
            patch.object(g, 'LEASE_MAX_S', 1000),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        self.addCleanup(reset_lease)

    def hold_job(self, job_id='j1', timeout_s=30, since=None, ready=True):
        now = time.time() if since is None else since
        g._lease.update(key='job:' + job_id, client='192.168.0.3', since=now, last_req=now,
                        release_at=float('inf'), state='job', entered=True, busy=0,
                        job={'id': job_id, 'session_key': 'session-a', 'since': now,
                             'timeout_s': timeout_s, 'ready': ready})
        return now

    def test_enqueue_behind_a_working_holder(self):
        now = time.time()
        g._lease.update(key='A', client='192.168.0.21', since=now, last_req=now,
                        release_at=float('inf'), state='working', entered=False, busy=1)
        h = handler()
        h.queue_job(json.dumps({'id': 'j1', 'session_key': 'session-a', 'timeout_s': 30}).encode())
        self.assertEqual(h.result[1]['state'], 'queued')
        self.assertEqual([q['key'] for q in g._queue], ['job:j1'])
        self.assertEqual(g._lease['key'], 'A')

    def test_grant_after_holder_done_prepares(self):
        now = time.time()
        g._lease.update(key='A', client='192.168.0.21', since=now, last_req=now,
                        release_at=0, state='done', entered=False, busy=0)
        h = handler()
        with patch.object(g, 'JOB_WAIT_S', 1), patch.object(g, 'unload_all', return_value=[]) as unload:
            h.queue_job(json.dumps({'id': 'j1', 'session_key': 'session-a', 'timeout_s': 30}).encode())
        self.assertEqual(h.result[1], {'state': 'granted', 'position': 0})
        unload.assert_called_once()
        self.assertEqual(g._lease['key'], 'job:j1')
        self.assertEqual(g._lease['job']['session_key'], 'session-a')
        self.assertTrue(g._lease['job']['ready'])

    def test_slow_prepare_poll_is_bounded_and_reuses_worker(self):
        self.hold_job(ready=False)
        started, finish, calls = threading.Event(), threading.Event(), []
        self.addCleanup(finish.set)

        def slow_unload(check=None):
            calls.append(1)
            started.set()
            finish.wait(5)
            return []

        body = json.dumps({'id': 'j1', 'session_key': 'session-a', 'timeout_s': 30}).encode()
        with patch.object(g, 'JOB_WAIT_S', 0.05), patch.object(g, 'unload_all', side_effect=slow_unload):
            first = handler()
            first.queue_job(body)
            self.assertEqual(first.result[1]['state'], 'queued')
            self.assertTrue(started.wait(1))
            self.assertIn('job:j1', g._job_prepare_workers)
            second = handler()
            second.queue_job(body)
            self.assertEqual(second.result[1]['state'], 'queued')
            self.assertEqual(calls, [1])
            finish.set()
            for _ in range(200):
                with g._lease_cv:
                    if g._lease.get('job') and g._lease['job'].get('ready') and 'job:j1' not in g._job_prepare_workers:
                        break
                time.sleep(0.01)
            self.assertTrue(g._lease['job']['ready'])
            with patch.object(g, 'JOB_WAIT_S', 1):
                third = handler()
                third.queue_job(body)
            self.assertEqual(third.result[1], {'state': 'granted', 'position': 0})
            self.assertEqual(calls, [1])

    def test_prepare_unloads_every_engine_and_marks_ready(self):
        self.hold_job(ready=False)
        with patch.object(g, 'unload_all', return_value=[]) as unload:
            result = g.prepare_job('job:j1')
        self.assertEqual(result, {'state': 'granted', 'position': 0})
        unload.assert_called_once()
        self.assertTrue(g._lease['job']['ready'])

    def test_prepare_starts_timeout_when_unload_finishes(self):
        old = self.hold_job(ready=False, since=time.time() - 100, timeout_s=10000)
        with patch.object(g, 'GRANTED_UNUSED_S', 1000), patch.object(g, 'unload_all', return_value=[]):
            result = g.prepare_job('job:j1')
        self.assertEqual(result['state'], 'granted')
        self.assertGreater(g._lease['job']['since'], old)
        self.assertEqual(g._lease['since'], g._lease['job']['since'])

    def test_pass_through_waits_then_gets_gpu_busy_503(self):
        now = self.hold_job(timeout_s=30)
        g._queue.append({'key': 'fb:pass', 'client': '192.168.0.16', 'first': now,
                         'pass_through': True, 'job_id': 'j1', 'pass_deadline': now + 0.05})
        h = handler('192.168.0.16')
        h.connection = OpenConnection()
        granted, waited = h.lease_wait('fb:pass', False, 'llama', pass_through=True)
        self.assertFalse(granted)
        self.assertGreaterEqual(waited, 0.04)
        self.assertIn('GPU busy: test job j1 running, ~', h._queue_error)
        self.assertEqual(g._queue, [])

    def test_job_backstop_ignores_normal_expiry_and_hands_over(self):
        now = self.hold_job(timeout_s=30, since=100)
        g._queue.append({'key': 'B', 'client': 'x', 'first': now})
        with patch.object(g, 'LEASE_MAX_S', 1), patch.object(g, 'LEASE_IDLE_S', 1), patch.object(g, 'FAIR_HOLD_S', 1):
            g.lease_update(100 + 30 + 299)
            self.assertEqual(g._lease['key'], 'job:j1')
            g.lease_update(100 + 30 + 300)
        self.assertEqual(g._lease['key'], 'B')
        self.assertIsNone(g._lease.get('job'))

    def test_job_release_hands_to_pass_through_first(self):
        self.hold_job()
        g.queue_add({'key': 'B', 'client': 'x', 'first': 1})
        g.queue_add({'key': 'fb:pass', 'client': '192.168.0.16', 'first': 2, 'pass_through': True})
        h = handler()
        h.queue_job_release(json.dumps({'id': 'j1'}).encode())
        self.assertTrue(h.result[1]['released'])
        self.assertEqual(h.result[1]['now_holder'], 'fb:pass')
        self.assertEqual([q['key'] for q in g._queue], ['B'])

    def test_release_removes_a_queued_job(self):
        now = time.time()
        g._lease.update(key='A', client='192.168.0.21', since=now, last_req=now,
                        release_at=float('inf'), state='working', entered=False, busy=1)
        g._queue.append({'key': 'job:j1', 'client': '192.168.0.3', 'first': now,
                         'job': {'id': 'j1', 'ready': False}})
        h = handler()
        h.queue_job_release(json.dumps({'id': 'j1'}).encode())
        self.assertTrue(h.result[1]['released'])
        self.assertTrue(h.result[1]['queued'])
        self.assertEqual(g._queue, [])
        self.assertEqual(g._lease['key'], 'A')
        self.assertEqual(g.job_refusal_for('job:j1'), 'job cancelled while queued')

    def test_pause_and_game_refuse_grant(self):
        for reason in ('Pause AI is on', 'A game is running'):
            with self.subTest(reason=reason):
                reset_lease()
                self.hold_job(ready=False)
                def fake_unload(check):
                    refusal = check()
                    if refusal:
                        raise g.JobRefused(refusal)
                with patch.object(g, 'job_refusal', return_value=reason), patch.object(g, 'unload_all', side_effect=fake_unload):
                    result = g.prepare_job('job:j1')
                self.assertEqual(result, {'state': 'refused', 'reason': reason})
                self.assertIsNone(g._lease['key'])

    def test_non_proxmox_cannot_enqueue(self):
        h = handler('192.168.0.21')
        h.queue_job(json.dumps({'id': 'j1', 'session_key': 'session-a'}).encode())
        self.assertEqual(h.result[0], 403)
        self.assertEqual(g._queue, [])

    # --- review fixes -------------------------------------------------------------------------------------

    def test_refused_job_is_dropped_never_requeued_and_others_get_the_lease(self):
        now = self.hold_job(ready=False)
        g._queue.append({'key': 'B', 'client': 'x', 'first': now})
        g._queue.append({'key': 'job:j1', 'client': '192.168.0.3', 'first': now, 'job': {'id': 'j1'}})  # duplicate waiter
        g._queue.append({'key': 'C', 'client': 'y', 'first': now})
        g.refuse_job_grant('job:j1', 'game')
        self.assertEqual(g._lease['key'], 'B')
        self.assertIsNone(g._lease['job'])
        self.assertEqual([q['key'] for q in g._queue], ['C'])
        self.assertEqual(g.job_refusal_for('job:j1'), 'game')

    def test_refusal_without_waiters_leaves_the_lease_free(self):
        self.hold_job(ready=False)
        g.refuse_job_grant('job:j1', 'paused')
        self.assertIsNone(g._lease['key'])
        self.assertEqual(g._queue, [])

    def test_prepare_refusal_with_another_waiter(self):
        now = self.hold_job(ready=False)
        g._queue.append({'key': 'B', 'client': 'x', 'first': now})
        with patch.object(g, 'job_refusal', return_value='A game is running'), \
                patch.object(g, 'drain', return_value=True), patch.object(g, '_switch') as switch:
            result = g.prepare_job('job:j1')
        self.assertEqual(result, {'state': 'refused', 'reason': 'A game is running'})
        switch.assert_not_called()
        self.assertEqual(g._lease['key'], 'B')
        self.assertNotIn('job:j1', [q['key'] for q in g._queue])
        # a later poll for the same job sees the same refusal and does not enqueue it again
        h = handler()
        h.queue_job(json.dumps({'id': 'j1', 'session_key': 'session-a', 'timeout_s': 30}).encode())
        self.assertEqual(h.result[1], {'state': 'refused', 'reason': 'A game is running'})
        self.assertNotIn('job:j1', [q['key'] for q in g._queue])
        self.assertEqual(g._lease['key'], 'B')

    def test_ensure_raises_job_active_under_the_switch_lock_and_never_loads(self):
        self.hold_job(job_id='j9', timeout_s=600)
        with patch.object(g, '_switch') as switch, patch.object(g, 'drain', return_value=True):
            with self.assertRaises(g.JobActive) as ctx:
                g.ensure('basalt', hold=True)
        switch.assert_not_called()
        self.assertEqual(ctx.exception.job_id, 'j9')
        self.assertIn('GPU busy: test job j9 running, ~', ctx.exception.message)
        self.assertEqual(g._inflight['basalt'], 0)

    def test_ensure_job_check_happens_after_taking_the_switch_lock(self):
        seen = []
        orig = g._raise_if_job_active

        def spy():
            seen.append(g._switch_lock.locked())
            return orig()
        with patch.object(g, '_raise_if_job_active', spy), patch.object(g, 'drain', return_value=True), \
                patch.object(g, '_switch', return_value=[]), patch.object(g.ai_monitor, 'gpu_switch'):
            self.assertIsNone(g.ensure('basalt'))
        self.assertEqual(seen, [True])

    def run_unload_all(self, check, drain_result=True, events=None):
        events = [] if events is None else events

        def record(name, value=None):
            def fn(*a, **k):
                events.append(name)
                return value
            return fn
        gs = patch.object(g.ai_monitor, 'gpu_switch')
        with patch.object(g, 'drain', side_effect=lambda *a, **k: (events.append('drain'), drain_result)[1]), \
                patch.object(g, '_switch', side_effect=lambda e, *a: (events.append('switch'), [])[1]) as switch, \
                patch.object(g, 'basalt_loaded', return_value=False), \
                patch.object(g, 'llama_busy', return_value=False), patch.object(g, 'kvllama_busy', return_value=False), gs:
            try:
                g.unload_all(check=check)
            finally:
                self.switch = switch
        return events

    def test_unload_all_orders_check_drain_check_unload(self):
        events = []
        def check():
            events.append('check')
            return None
        self.run_unload_all(check, events=events)
        self.assertEqual(events, ['check', 'drain', 'check', 'switch'])
        self.switch.assert_called_once_with(None)

    def test_unload_all_drains_every_engine(self):
        with patch.object(g, 'drain', return_value=True) as drain, patch.object(g, '_switch', return_value=[]), \
                patch.object(g, 'basalt_loaded', return_value=False), patch.object(g, 'llama_busy', return_value=False), \
                patch.object(g, 'kvllama_busy', return_value=False), patch.object(g.ai_monitor, 'gpu_switch'):
            g.unload_all(check=None)
        drain.assert_called_once_with(None)
        self.assertEqual(g.drain.__defaults__[0], g.DRAIN_TIMEOUT)
        # drain(None) waits for every engine: a streaming reply on any one blocks it
        g._inflight['llama'] = 1
        try:
            self.assertFalse(g.drain(None, timeout=0.05))
        finally:
            g._inflight['llama'] = 0

    def test_unload_all_does_not_unload_when_replies_never_drain(self):
        events = []
        with self.assertRaises(RuntimeError):
            self.run_unload_all(lambda: None, drain_result=False, events=events)
        self.assertEqual(events, ['drain'])

    def test_unload_all_rechecks_pause_after_the_drain(self):
        events, answers = [], iter([None, 'Local AI is paused'])
        def check():
            events.append('check')
            return next(answers)
        with self.assertRaises(g.JobRefused):
            self.run_unload_all(check, events=events)
        self.assertEqual(events, ['check', 'drain', 'check'])  # no 'switch'

    def test_prepare_is_single_flight_and_overlapping_poll_waits(self):
        self.hold_job(ready=False)
        started, finish, calls = threading.Event(), threading.Event(), []

        def slow_unload(check=None):
            calls.append(1)
            started.set()
            finish.wait(5)
            return []
        results = []
        with patch.object(g, 'unload_all', side_effect=slow_unload), patch.object(g, 'JOB_WAIT_S', 5):
            a = threading.Thread(target=lambda: results.append(g.prepare_job('job:j1')))
            a.start()
            self.assertTrue(started.wait(2))
            b = threading.Thread(target=lambda: results.append(g.prepare_job('job:j1')))
            b.start()
            time.sleep(0.15)
            self.assertEqual(len(calls), 1)
            self.assertEqual(results, [])  # B waits, it does not return or start its own unload
            finish.set()
            a.join(3)
            b.join(3)
        self.assertEqual(calls, [1])
        self.assertEqual(results, [{'state': 'granted', 'position': 0}] * 2)
        self.assertEqual(g._lease['key'], 'job:j1')
        self.assertFalse(g._lease['job']['preparing'])

    def test_overlapping_poll_sees_the_refusal_and_cannot_steal_the_lease(self):
        now = self.hold_job(ready=False)
        g._queue.append({'key': 'B', 'client': 'x', 'first': now})
        started, finish, results = threading.Event(), threading.Event(), []

        def refusing_unload(check=None):
            started.set()
            finish.wait(5)
            raise g.JobRefused('A game is running')
        with patch.object(g, 'unload_all', side_effect=refusing_unload) as unload, patch.object(g, 'JOB_WAIT_S', 5):
            a = threading.Thread(target=lambda: results.append(g.prepare_job('job:j1')))
            a.start()
            self.assertTrue(started.wait(2))
            b = threading.Thread(target=lambda: results.append(g.prepare_job('job:j1')))
            b.start()
            time.sleep(0.15)
            finish.set()
            a.join(3)
            b.join(3)
        unload.assert_called_once()
        self.assertEqual(results, [{'state': 'refused', 'reason': 'A game is running'}] * 2)
        self.assertEqual(g._lease['key'], 'B')
        self.assertEqual(g._queue, [])

    def test_old_prepare_cannot_complete_a_new_lease_with_the_same_id(self):
        self.hold_job(ready=False)
        g._lease['job']['prepare_token'] = 'old-token'
        started, finish, results = threading.Event(), threading.Event(), []

        def slow_unload(check=None):
            started.set()
            finish.wait(5)
            return []

        with patch.object(g, 'unload_all', side_effect=slow_unload):
            worker = threading.Thread(target=lambda: results.append(g.prepare_job('job:j1', token='old-token')))
            worker.start()
            self.assertTrue(started.wait(2))
            # A release and a new grant reuse the id but have a different preparation token.
            g._lease.update(key='job:j1', client='192.168.0.3', since=time.time(), last_req=time.time(),
                            release_at=float('inf'), state='job', entered=True, busy=0,
                            job={'id': 'j1', 'session_key': 'session-b', 'since': time.time(), 'timeout_s': 10000,
                                 'ready': False, 'preparing': True, 'prepare_token': 'new-token'})
            finish.set()
            worker.join(3)
        self.assertEqual(results, [{'state': 'refused', 'reason': 'the job lease was released or changed while its engines were unloading'}])
        self.assertEqual(g._lease['key'], 'job:j1')
        self.assertEqual(g._lease['job']['prepare_token'], 'new-token')
        self.assertFalse(g._lease['job']['ready'])

    def test_unclaimed_grant_expires_not_requeued(self):
        now = self.hold_job(ready=False, since=1000)
        g._queue.append({'key': 'B', 'client': 'x', 'first': now})
        with patch.object(g, 'GRANTED_UNUSED_S', 30):
            g.lease_update(1029)
            self.assertEqual(g._lease['key'], 'job:j1')
            g.lease_update(1030)
        self.assertEqual(g._lease['key'], 'B')
        self.assertNotIn('job:j1', [q['key'] for q in g._queue])
        self.assertIn('never claimed', g.job_refusal_for('job:j1', 1031))

    def test_preparing_grant_is_not_unclaimed_until_stale(self):
        self.hold_job(ready=False, since=1000, timeout_s=10000)
        g._lease['job'].update(preparing=True, preparing_at=1000)
        g._queue.append({'key': 'B', 'client': 'x', 'first': 1000})
        with patch.object(g, 'GRANTED_UNUSED_S', 30), patch.object(g, 'JOB_PREPARING_STALE_S', 500):
            g.lease_update(1400)
            self.assertEqual(g._lease['key'], 'job:j1')
            g.lease_update(1500)
        self.assertEqual(g._lease['key'], 'B')

    def test_ready_job_never_expires_as_unclaimed(self):
        self.hold_job(ready=True, since=1000, timeout_s=10000)
        g._queue.append({'key': 'B', 'client': 'x', 'first': 1000})
        g.lease_update(1000 + 29 + 1000)
        self.assertEqual(g._lease['key'], 'job:j1')

    def test_backstop_with_missing_job_metadata_does_not_crash(self):
        g._lease.update(key='job:ghost', client='192.168.0.3', since=100.0, last_req=100.0,
                        release_at=float('inf'), state='job', entered=True, busy=0, job=None)
        g._queue.append({'key': 'B', 'client': 'x', 'first': 100})
        with patch.object(g, 'log') as log:
            g.lease_update(100 + 1800 + 300)
        self.assertEqual(g._lease['key'], 'B')
        self.assertTrue(any('BACKSTOP' in str(c) for c in log.call_args_list))

    def test_pass_through_503_uses_the_live_job(self):
        now = self.hold_job(job_id='live', timeout_s=600)
        g._queue.append({'key': 'fb:pass', 'client': '192.168.0.16', 'first': now,
                         'pass_through': True, 'job_id': 'old-id', 'pass_deadline': now + 0.02})
        h = handler('192.168.0.16')
        h.connection = OpenConnection()
        granted, _ = h.lease_wait('fb:pass', False, 'llama', pass_through=True)
        self.assertFalse(granted)
        self.assertIn('test job live running, ~10 min left', h._queue_error)

    def test_job_status_hides_internal_flags(self):
        self.hold_job(ready=False)
        g._lease['job'].update(preparing=True, preparing_at=time.time())
        with patch.object(g.ai_monitor, 'pause_snapshot', return_value={'paused': False}):
            snap = g.lease_snapshot()
        self.assertEqual(set(snap['job']), {'id', 'session_key', 'since', 'timeout_s'})


if __name__ == '__main__':
    unittest.main()
