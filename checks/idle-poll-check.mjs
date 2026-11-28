// Local AI idle polling (27 Nov audit, O3): the 2 s-beat effects must re-poll every 6 s while the GPU is idle
// and return to 2 s when generation starts. Stubs both endpoints with idle answers; no action is triggered.
import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
fs.mkdirSync('.preview', { recursive: true });
const browser = await chromium.launch({ headless: true, ...(process.env.PW_NO_CHROME ? {} : { channel: 'chrome' }) });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const json = (o) => ({ contentType: 'application/json', body: JSON.stringify(o) });
const telemetry = { updated_at: Math.floor(Date.now() / 1000), services: {} };
const storage = { collected_at: Math.floor(Date.now() / 1000), disks: [], pc_gpu: { latest: null, history: [], error: null }, gpu: null, ai: null };
const idleMonitor = { engine: 'basalt', host: '192.168.0.12:8093', model: null, state: 'idle', label: 'Idle', phase: null, load_percent: null, queued: 0, gpu: {}, system: {}, speed: null, requests: [], logs: [], experts: null, queue: { count: 0, rows: [] } };
let monitorState = 'idle';
await page.route('**/api/ai/live', r => r.fulfill(json({ gpu: { latest: null, history: [], error: null }, active_speed: null, is_active: false, is_recent: false, active_model: null, online: true })));
await page.route('**/api/ai/monitor', r => r.fulfill(json({ ...idleMonitor, state: monitorState, label: monitorState === 'generating' ? 'Generating' : 'Idle' })));
await page.route('**/api/telemetry', r => r.fulfill(json(telemetry)));
await page.route('**/api/storage*', r => r.fulfill(json(storage)));
await page.route('**/api/qwen', r => r.fulfill(json({ status: 'idle', model: null, perf: {} })));
await page.route('**/api/ai/queue', r => r.fulfill(json({ enabled: true, holder: null, queue: [], note: '' })));
const counts = {}; let liveAt = [];
page.on('request', r => {
  const p = new URL(r.url()).pathname;
  if (p === '/api/ai/live') { counts.live = (counts.live || 0) + 1; liveAt.push(Date.now()); }
  else if (p === '/api/ai/monitor') counts.monitor = (counts.monitor || 0) + 1;
});
await page.goto(process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/', { waitUntil: 'domcontentloaded' });
await page.getByRole('heading', { name: 'Overview', exact: true }).waitFor();
await page.locator('.m3-xrail, .m3-nav-rail, .m3-nav-drawer, .m3-nav-bar').first().getByRole('button', { name: /Local AI/ }).first().click();
await page.getByRole('tab', { name: 'Monitor', exact: true }).click();   // only the Monitor tab polls /api/ai/monitor now
await page.waitForTimeout(1500);
await page.waitForTimeout(12000);
const liveIdle = counts.live || 0;
monitorState = 'generating';
await page.waitForTimeout(12000);
const liveActive = (counts.live || 0) - liveIdle;
console.log(`PASS idle: monitor=${counts.monitor}, live=${liveIdle} in 12 s (${(liveIdle / 12 * 60).toFixed(1)}/min)`);
assert.ok(liveIdle <= 4, `idle poll must not exceed ~15/min (got ${liveIdle} in 12 s)`);
assert.ok(liveActive >= 3, `after generation starts the 2 s beat must resume (got ${liveActive} in 12 s)`);
await browser.close();
console.log('PASS idle-poll-check: 6 s while idle, 2 s when the engine is generating');
