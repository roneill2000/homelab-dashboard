// Pure logic behind the Local AI idle poll interval.
import assert from 'node:assert/strict';
import { aiPollInterval, ACTIVE_MS, IDLE_MS } from '../src/ai-poll.mjs';
assert.equal(aiPollInterval({ generating: false, queueHolder: false, forced: false }), IDLE_MS, 'idle must poll every 6 s');
assert.equal(aiPollInterval({ generating: true }), ACTIVE_MS, 'generating must poll every 2 s');
assert.equal(aiPollInterval({ queueHolder: true }), ACTIVE_MS, 'a queue holder must poll every 2 s');
assert.equal(aiPollInterval({ forced: true }), ACTIVE_MS, 'a user action must poll every 2 s');
assert.equal(aiPollInterval(), IDLE_MS, 'no flags means idle');
assert.ok(IDLE_MS > ACTIVE_MS, 'idle interval must be longer than the active one');
console.log('PASS ai-poll-check: idle 6 s, active 2 s, forced 2 s');
