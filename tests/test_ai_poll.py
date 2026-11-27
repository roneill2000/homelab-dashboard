"""Idle polling on Local AI (27 Nov audit, O3): the poll interval is a pure function, so test it directly."""
import subprocess
import unittest


def poll(kwargs):
    script = "import {aiPollInterval} from './src/ai-poll.mjs';console.log(aiPollInterval(" + kwargs + "));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return int(out.stdout.strip())


class TestAiPoll(unittest.TestCase):
    def test_idle_is_six_seconds(self):
        self.assertEqual(poll("{}"), 6000)
        self.assertEqual(poll("{generating:false,queueHolder:false,forced:false}"), 6000)

    def test_generating_is_two_seconds(self):
        self.assertEqual(poll("{generating:true}"), 2000)

    def test_queue_holder_is_two_seconds(self):
        self.assertEqual(poll("{queueHolder:true}"), 2000)

    def test_forced_is_two_seconds(self):
        self.assertEqual(poll("{forced:true}"), 2000)

    def test_any_activity_is_two_seconds(self):
        self.assertEqual(poll("{generating:true,queueHolder:false}"), 2000)
        self.assertEqual(poll("{generating:false,queueHolder:true}"), 2000)
        self.assertEqual(poll("{generating:false,queueHolder:false,forced:true}"), 2000)


if __name__ == "__main__":
    unittest.main()
