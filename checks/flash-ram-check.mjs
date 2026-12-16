// Flash RAM tier / PC free RAM (spec dashboard-flash-ram-tier, 16 Dec 2026).
// The collector caches the tier Flash sized at load time and the PC's free RAM, and puts both in /api/storage's
// `ai.ram`. This mocks that block in five states - a full tier, a low tier, Flash unloaded, the block missing, the
// Flash source stale - and checks the readout, the amber warning with its hint, and that nothing overflows on a
// phone. Nothing here sends a request to a model, an action or the gaming PC.
import { chromium } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const FLASH = 'qwen3.8-flash-smart-basalt';
const HINT = 'Loaded with low PC RAM — unload/reload after freeing RAM for full speed';
const b = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: true });
let bad = 0;
const ok = (name, c) => { console.log(`${c ? 'PASS' : 'FAIL'} ${name}`); if (!c) bad++; };
const nowS = () => Date.now() / 1000;

// One /api/storage payload of the shape the collector builds: Flash loaded unless `flash` says otherwise, and
// `ram` dropped entirely when it is null (an asleep PC, or a backend that has not run the probe yet).
function storage({ flash, ram } = {}) {
  const now = nowS();
  const src = o => ({ online: true, last_attempt_at: now, last_success_at: now, ...o });
  const ai = { manual_paused: false, game_paused: false,
    webui: src({ version: '0.13.3' }),
    desktop: src({ models: [{ id: 'qwen3.8-27b', state: 'unloaded', context_tokens: 262144 }] }),
    kv: src({ loaded: false, models: [] }), ink: src({ loaded: false, model: 'inkling-2-mini', context_tokens: 65536 }),
    qwen4: src({ loaded: false, model: 'qwen4-35b-a3b', context_tokens: 131072 }),
    flash: src({ loaded: true, model: FLASH, context_tokens: 131072, ...(flash || {}) }),
    pc: { online: true, via: 'flash', observed_at: now } };
  if (ram !== null) ai.ram = ram ?? { pc_ram_free_gib: 28.1, pc_ram_total_gib: 31.6, flash_ram_tier_gib: 14.3,
    flash_ram_low: false, observed_at: Math.floor(now), error: null };
  return { collected_at: now, window: 3600, sample_seconds: 10, bucket_seconds: 60, retention_hours: 24, source: 'mock',
    ai, network: { dns: { enabled: true, ads_percentage: 2.2, blocked_queries: 42, total_queries: 1900 } },
    gpu: null, pc_gpu: null, activity: { recovery: { ok: true, age_hours: 2 } }, energy: null, ai_history: [], disks: [] };
}

const p = await b.newPage({ viewport: { width: 390, height: 844 } });
const errors = []; p.on('pageerror', e => errors.push(e.message));
let fx = storage({});
await p.route('**/api/storage*', req => req.fulfill({ status: 200, body: JSON.stringify(fx), headers: { 'content-type': 'application/json' } }));
await p.route('**/api/telemetry*', req => req.fulfill({ status: 200, body: JSON.stringify(
  { collected_at: nowS(), updated_at: nowS(), online_count: 21, total_count: 21, devices_online: 15, errors_24h: 0,
    services: [{ name: 'Proxmox', online: true }], dns: { enabled: true, ads_percentage: 2.2, blocked_queries: 42, total_queries: 1900 } }),
  headers: { 'content-type': 'application/json' } }));
await p.route('**/api/fleet*', req => req.fulfill({ status: 200, body: JSON.stringify(
  { collected_at: nowS(), cloud_backup: { ok: true, last_ok_at: nowS() }, hosts: [] }), headers: { 'content-type': 'application/json' } }));
await p.route('**/api/action/**', r => r.request().method() === 'POST' ? r.abort() : r.continue());
// The AI page also polls the live feed, the GPU queue and the engine monitor. Mocked, so the check never depends on
// the live backend or the gaming PC.
await p.route('**/api/ai/live*', req => req.fulfill({ status: 200, body: JSON.stringify({ manual_paused: false, game_paused: false,
  gpu: { latest: null, history: [], error: null }, active_speed: null, is_active: false, is_recent: false, active_model: null, online: false }), headers: { 'content-type': 'application/json' } }));
await p.route('**/api/ai/queue*', req => req.fulfill({ status: 200, body: JSON.stringify({ enabled: true, holder: null, queue: [],
  manual_paused: false, manual_pause_since: null, game_paused: false }), headers: { 'content-type': 'application/json' } }));
await p.route('**/api/ai/monitor*', req => req.fulfill({ status: 200, body: JSON.stringify({ engine: null, state: 'offline', label: 'No engine loaded',
  gpu: {}, system: {}, experts: null, speed: null, context: null, totals: null, requests: [], slots: [], logs: [], updated: Math.floor(nowS()) }), headers: { 'content-type': 'application/json' } }));
// A hash-only goto does not reload, so the new payload would never be read: reload, then wait for the first poll.
const setFx = async (next, hash = '#/ai') => {
  fx = next;
  await p.goto(base + hash, { waitUntil: 'domcontentloaded' });
  await p.reload({ waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(2500);
};
const panel = () => p.locator('.local-ai-section');
const panelText = async () => (await panel().textContent()) || '';
const pill = () => p.locator('.ai-ram');
// The unloaded Flash row sits inside a closed <details>, so open it first.
const openOthers = async () => {
  const d = p.getByText(/^Other models/).first();
  if (await d.count()) { await d.click().catch(() => {}); await p.waitForTimeout(400); }
};

// 1. Loaded with a full tier: the readout shows the tier, nothing is amber.
await setFx(storage({}));
ok('loaded tier 14.3: readout shown', (await panelText()).includes('RAM tier 14.3 GiB'));
ok('loaded tier 14.3: not amber', await p.locator('.ai-ram--low').count() === 0);
ok('loaded tier 14.3: no hint', !(await panelText()).includes(HINT));
ok('loaded tier 14.3: no free-RAM readout', !(await panelText()).includes('GiB free'));

// 2. Loaded with a low tier: amber badge plus the hint.
await setFx(storage({ ram: { pc_ram_free_gib: 4.2, pc_ram_total_gib: 31.6, flash_ram_tier_gib: 9.4,
  flash_ram_low: true, observed_at: Math.floor(nowS()), error: null } }));
const amber = p.locator('.ai-ram--low');
ok('low tier: amber badge', await amber.count() === 1);
ok('low tier: names the tier', (await amber.textContent() || '').includes('RAM tier 9.4 GiB'));
ok('low tier: hint shown', (await panelText()).includes(HINT));
const amberStyle = await p.evaluate(() => {
  const fill = s => { const el = document.querySelector(s); return el ? getComputedStyle(el).backgroundColor : null; };
  return { badge: fill('.ai-ram--low'), hint: fill('.ai-ram__hint') };
});
ok('low tier: badge and hint share the amber fill', !!amberStyle.badge && amberStyle.badge === amberStyle.hint);

// 3. Flash unloaded: the row says what the PC has free now instead.
await setFx(storage({ flash: { loaded: false }, ram: { pc_ram_free_gib: 28.1, pc_ram_total_gib: 31.6,
  flash_ram_tier_gib: null, flash_ram_low: false, observed_at: Math.floor(nowS()), error: null } }));
await openOthers();
ok('unloaded: free-RAM readout', (await panelText()).includes('PC 28.1 GiB free'));
ok('unloaded: no tier readout', !(await panelText()).includes('RAM tier'));
ok('unloaded: nothing amber', await p.locator('.ai-ram--low').count() === 0);

// 4. No ram block at all (asleep PC, or a backend without the probe): silent, no crash.
await setFx(storage({ ram: null }));
ok('no ram block: nothing shown', await pill().count() === 0);
ok('no ram block: card still renders', await p.locator('.ai-model.is-featured').count() >= 1);

// 5. Every reading null, or the Flash source itself stale: still nothing shown.
await setFx(storage({ ram: { pc_ram_free_gib: null, pc_ram_total_gib: null, flash_ram_tier_gib: null,
  flash_ram_low: false, observed_at: null, error: 'engine log unavailable' } }));
ok('all null: nothing shown', await pill().count() === 0);
await setFx(storage({ flash: { online: false, error: 'Source unavailable', last_attempt_at: nowS() - 600,
  last_success_at: nowS() - 600 } }));
ok('stale source: no tier readout from stale data', !(await panelText()).includes('RAM tier'));

// 6. Phone and desktop with the amber warning on screen: no sideways overflow.
for (const [w, h] of [[390, 844], [1440, 900]]) {
  await setFx(storage({ ram: { pc_ram_free_gib: 4.2, pc_ram_total_gib: 31.6, flash_ram_tier_gib: 9.4,
    flash_ram_low: true, observed_at: Math.floor(nowS()), error: null } }));
  await p.setViewportSize({ width: w, height: h });
  await p.waitForTimeout(1200);
  const wide = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  ok(`${w}px: no sideways overflow with the amber badge`, wide <= 0);
}

const real = errors.filter(e => !/Failed to fetch|favicon|net::ERR/.test(e));
ok('no page errors', real.length === 0);
if (real.length) console.log('  errors: ' + real.slice(0, 3).join(' | '));
await b.close();
if (bad) { console.log(`flash-ram-check: ${bad} failure(s)`); process.exit(1); }
console.log('PASS flash-ram: tier readout, amber low-RAM warning with hint, free-RAM readout, silent when unknown');
