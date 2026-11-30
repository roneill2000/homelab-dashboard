// Flash Smart on Local AI (spec docs/SPEC-flash-smart-dashboard-20261130.md, part C).
// Flash Smart is Basalt's second server (:8090) and the collector reports it as its own source `flash`, so the page
// needs its own row. This mocks /api/storage in four states - loaded, unloaded, source not fresh, source missing -
// and checks the row, the de-duplication against llama-server, the awake copy, the Engine monitor's context reading
// and the request-history week card. Nothing here sends a request to a model or an action.
import { chromium } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const root = base.replace(/\/$/, '');
const FLASH = 'qwen3.8-flash-smart-basalt';
const b = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: true });
let bad = 0;
const ok = (name, c) => { console.log(`${c ? 'PASS' : 'FAIL'} ${name}`); if (!c) bad++; };
const nowS = () => Date.now() / 1000;

const live = await (await fetch(root + '/api/storage')).json();
// One source block, the shape the collector's `flash` source (= basalt(8090)) sends.
const flashState = (over = {}) => ({ online: true, last_attempt_at: nowS(), last_success_at: nowS(),
  model: FLASH, loaded: true, context_tokens: 131072, images: false, ...over });
const stale = s => ({ ...s, online: false, last_attempt_at: nowS() - 600, last_success_at: nowS() - 600 });
// build(flash|null, {desktop, pc, history}) -> a whole storage payload; flash===null drops the `flash` key.
function build(flash, { desktop, pc, history } = {}) {
  const j = structuredClone(live), ai = j.ai || {};
  delete ai.flash;
  for (const k of ['desktop', 'kv', 'ink', 'webui']) if (ai[k]) ai[k] = stale(ai[k]);
  if (desktop) ai.desktop = desktop;
  if (pc !== undefined) ai.pc = pc;
  if (flash !== null) ai.flash = flashState(flash || {});
  j.ai = ai;
  if (history) j.ai_history = history;
  return j;
}

const p = await b.newPage({ viewport: { width: 390, height: 844 } });
const errors = []; p.on('pageerror', e => errors.push(e.message));
let fx = build({});
await p.route('**/api/storage*', req => req.fulfill({ status: 200, body: JSON.stringify(fx), headers: { 'content-type': 'application/json' } }));
// A hash-only goto does not reload, so the new payload would never be read: reload, then wait for the first poll.
const setFx = async (next, hash) => {
  fx = next;
  await p.goto(base + hash, { waitUntil: 'domcontentloaded' });
  await p.reload({ waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(3000);
};
// Rows inside a closed <details> are not in the accessibility tree, so count with CSS, not getByRole.
const row = () => p.locator('h3', { hasText: /^Flash Smart$/ });
const dump = async tag => console.log(`  [${tag}] rows=${await row().count()} cards=${await p.locator('.ai-model').count()} ` +
  `heads=${JSON.stringify((await p.locator('.ai-model h3').allTextContents()).slice(0, 8))}`);
const openOthers = async () => {
  for (const name of [/^Other models/, /^Recorded benchmarks/]) {
    const d = p.getByText(name).first();
    if (await d.count()) { await d.click().catch(() => {}); await p.waitForTimeout(400); return; }
  }
};

await setFx(fx, '#/ai');
const panel = p.locator('.local-ai-section');
const panelText = async () => (await panel.textContent()) || '';
ok('loaded: one Flash Smart row', await row().count() === 1);
ok('loaded: featured as Loaded now', await panel.getByText('Loaded now', { exact: true }).first().isVisible());
ok('loaded: context shown', (await panelText()).includes('131,072 tokens context'));
await p.getByText('Connection details').click(); await p.waitForTimeout(400);
ok('loaded: connection details list :8090', (await panelText()).includes('192.168.0.12:8090 · Basalt (Flash Smart) · Online'));

// PC offline / cold start: llama-server builds rows from modelProfiles. Flash Smart must appear once, not twice.
await setFx(build({}, { desktop: { online: false, error: 'Source unavailable', last_attempt_at: nowS() } }), '#/ai');
await dump('cold start');
ok('cold start: still exactly one Flash Smart row', await row().count() === 1);

// Awake copy: only the Flash source answers. llama-server is down, so the panel must not claim the PC is offline.
await setFx(build({}, { pc: { online: false } }), '#/ai');
ok('awake from Flash alone: no offline note', await p.locator('.ai-offline').count() === 0);
ok('awake from Flash alone: row kept', await row().count() === 1);

// Unloaded (engine up, another model loaded): the row stays and says it loads on demand.
await setFx(build({ loaded: false }), '#/ai');
await openOthers(); await dump('unloaded');
ok('unloaded: row kept', await row().count() === 1);
ok('unloaded: says Loads on demand', (await panelText()).includes('Loads on demand'));

// Source not fresh: the row stays and shows Unavailable + last seen.
await setFx(build({ last_success_at: nowS() - 600 }), '#/ai');
await openOthers(); await dump('stale');
const st = await panelText();
ok('stale: row kept', await row().count() === 1);
ok('stale: Unavailable + last seen', st.includes('Unavailable') && st.includes('last seen'));

// Source missing: no row and no crash.
await setFx(build(null), '#/ai');
ok('missing source: no row', await row().count() === 0);
ok('missing source: page still renders', await panel.isVisible());

// Week card + session names for the engine that served both Flash models.
const hist = { engines: { basalt: { requests: 42, failed: 2, models: ['qwen3.8-flash-basalt', FLASH], gen_tps: 36.4, prompt_tps: 371.2, ttfb_s: 1.2, swaps: 0, swap_s: null, draft_pct: 78.2 } },
  sessions: [{ start: nowS() - 900, end: nowS() - 800, model: 'qwen3.8-flash-basalt', engine: 'basalt', requests: 3, failed: 0, gen_n: 900 }], min_prompt: 500 };
await setFx(build({}, { history: hist }), '#/ai/history');
const hp = p.locator('.ai-history'), hpText = async () => (await hp.textContent()) || '';
ok('week card: titled Flash Smart', await hp.getByText('Flash Smart', { exact: true }).first().isVisible());
ok('week card: says it includes IQ3', (await hpText()).includes('includes Flash IQ3 before 30 Nov'));
await p.locator('.ai-sess summary').first().click().catch(() => {}); await p.waitForTimeout(400);
ok('history: old id reads Flash IQ3 (retired)', (await hpText()).includes('Flash IQ3 (retired)'));

// Engine monitor: the loaded Flash Smart's context reading, used against the window.
await p.route('**/api/ai/monitor', req => req.fulfill({ status: 200, body: JSON.stringify({
  engine: 'basalt', host: '192.168.0.12:8090', model: FLASH, version: '0.5.7', state: 'generating', queued: 0,
  gpu: {}, system: null, experts: null, speed: null, totals: null, requests: [], slots: [],
  context: { used: 40960, max: 131072, pct: 31 }, queue: { count: 0, rows: [], note: null, holder: null },
  logs: [], logs_reset: null, updated: Math.floor(nowS()) }), headers: { 'content-type': 'application/json' } }));
await p.goto(base + '#/ai/monitor', { waitUntil: 'domcontentloaded' });
await p.reload({ waitUntil: 'domcontentloaded' }); await p.waitForTimeout(4000);
const emonText = ((await p.locator('.emon').first().textContent().catch(() => '')) || '');
console.log(`  [monitor] ctx=${JSON.stringify((await p.locator('.emon-ctx-head').allTextContents()))} head=${emonText.slice(0, 90)}`);
ok('monitor: names the loaded Flash model', emonText.includes(FLASH));
ok('monitor: context percentage shown', emonText.includes('31%'));
await p.unroute('**/api/ai/monitor');

// Phone and desktop, no sideways overflow anywhere on the AI views.
for (const [w, h] of [[390, 844], [1440, 900]]) {
  await setFx(build({}), '#/ai');
  await p.setViewportSize({ width: w, height: h }); await p.waitForTimeout(1200);
  const wide = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  // The Flash row and every box around it must fit; other panels may scroll their own tables on purpose.
  const over = await p.evaluate(() => {
    const h = [...document.querySelectorAll('.ai-model h3')].find(e => /^Flash Smart$/.test(e.textContent));
    if (!h) return 'no row';
    let n = h.closest('.ai-model') || h; const out = [];
    while (n && !n.classList.contains('local-ai-section')) {
      if (n.scrollWidth - n.clientWidth > 0) out.push(`${n.className || n.tagName} +${n.scrollWidth - n.clientWidth}`);
      n = n.parentElement;
    }
    return out.join(', ') || 'none';
  });
  ok(`${w}px: no sideways overflow (page ${wide}, row chain: ${over})`, wide <= 0 && over === 'none');
  await p.screenshot({ path: `.preview/flash-smart-${w}.png`, fullPage: true });
}
ok('no page errors', errors.length === 0);
if (bad) { console.log(`flash-smart-check: ${bad} failure(s)${errors.length ? ' | ' + errors.slice(0, 3).join(' | ') : ''}`); await b.close(); process.exit(1); }
console.log('PASS flash-smart: Flash Smart row loaded/unloaded/stale/missing, once only, awake copy, Engine monitor context, IQ3 history labels, 390/1440px, no overflow');
await b.close();
