// Audit2 B10 (item 10): a panel whose poll fails says so. /api/ai/monitor, /api/ai/live, /api/ai/queue,
// /api/downloads and /api/debrid are forced to 500; each area must show a short note instead of going blank
// silently, and none of the notes may appear when the endpoints work.
import { chromium } from 'playwright';
const BASE = (process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/').replace(/\/$/, '');
const errs = [];
const browser = await chromium.launch();

const MOCK = (paths) => {
  const of = window.fetch;
  window.fetch = async (u, o) => {
    const path = String(new URL(u, location.href).pathname);
    if (paths.includes(path)) {
      await new Promise(r => setTimeout(r, 60));
      return new Response('{"detail":"boom"}', { status: 500, headers: { 'content-type': 'application/json' } });
    }
    return of(u, o);
  };
};
const AI_PATHS = ['/api/ai/monitor', '/api/ai/live', '/api/ai/queue'];
const DL_PATHS = ['/api/downloads', '/api/debrid'];
// Inner text of a section, or null when the section is gone (a blank panel is the bug being checked for).
const text = async (page, sel) => {
  const found = await page.locator(sel).first().waitFor({ state: 'attached', timeout: 15000 }).then(() => true).catch(() => false);
  return found ? await page.locator(sel).first().innerText() : null;
};

try {
  const page = await browser.newPage();
  page.on('pageerror', e => errs.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text()); });
  await page.addInitScript(MOCK, AI_PATHS);
  await page.goto(BASE + '/#/ai/monitor', { waitUntil: 'networkidle' });   // the Engine monitor is its own tab (design review 27 Nov)
  await page.waitForTimeout(6000);

  // The Engine monitor panel must still be there, and say why it has no numbers.
  const mon = await text(page, '.emon');
  if (mon === null) errs.push('Engine monitor panel disappeared when /api/ai/monitor failed (silent blank)');
  else if (!/engine monitor probe could not be reached/i.test(mon)) errs.push('monitor panel missing its error state: ' + JSON.stringify(mon.slice(0, 120)));
  if (!/Engine monitor/.test(mon)) errs.push('monitor panel lost its heading');

  await page.goto(BASE + '/#/ai', { waitUntil: 'networkidle' });   // Chat & Ask carries the queue and live failure notes
  await page.waitForTimeout(4000);
  const body = await page.locator('body').innerText();
  if (!/GPU session queue: the probe could not be reached/i.test(body)) errs.push('queue failure note missing');
  if (!/Live readings \(tokens\/s\) are unavailable/i.test(body)) errs.push('live failure note missing');

  // Downloads: both sources failing -> one small source note (fresh page: a hash-only goto is unreliable)
  const dl = await browser.newPage();
  dl.on('pageerror', e => errs.push('pageerror(dl): ' + e.message));
  await dl.addInitScript(MOCK, DL_PATHS);
  await dl.goto(BASE + '/#/media', { waitUntil: 'networkidle' });
  await dl.waitForTimeout(4000);
  const dlt = await text(dl, '.downloads-section');
  if (dlt === null) errs.push('downloads section disappeared when both polls failed');
  else if (!/Both download sources are unreachable/i.test(dlt)) errs.push('downloads both-fail note missing: ' + JSON.stringify(dlt.slice(0, 140)));

  // Sanity: with working endpoints none of these notes appear, and the monitor shows readings.
  const clean = await browser.newPage();
  clean.on('pageerror', e => errs.push('pageerror(clean): ' + e.message));
  await clean.goto(BASE + '/#/ai/monitor', { waitUntil: 'networkidle' });
  await clean.waitForSelector('.emon', { timeout: 15000 });
  await clean.waitForTimeout(3000);
  const cbody = await clean.locator('body').innerText();
  if (/probe could not be reached|are unavailable/i.test(cbody)) errs.push('failure notes shown with working endpoints');
  const cdl = await browser.newPage();
  await cdl.goto(BASE + '/#/media', { waitUntil: 'networkidle' });
  await cdl.waitForTimeout(3000);
  if (/Both download sources are unreachable/i.test(await cdl.locator('.downloads-section').innerText())) errs.push('downloads note shown with working endpoints');

  // B3 (1): No double-period 'lasts..' in cold monitor error.
  if (/lasts\.\./.test(mon || '')) errs.push('double period in monitor error: lasts..');

  // B3 (2): Post-warm /api/ai/monitor 500 must surface an error note on .emon instead of silently freezing emonCache.data.
  const warm = await browser.newPage();
  warm.on('pageerror', e => errs.push('pageerror(warm): ' + e.message));
  await warm.addInitScript(() => {
    window.__monFails = false;
    const of = window.fetch;
    window.fetch = async (u, o) => {
      const path = String(new URL(u, location.href).pathname);
      if (path === '/api/ai/monitor') {
        if (window.__monFails) return new Response('{"detail":"boom"}', { status: 500, headers: { 'content-type': 'application/json' } });
        return new Response(JSON.stringify({ model: 'qwen', host: 'desktop', state: 'idle', speed: { tok_s: 42 }, gpu: { vram_used_mib: 1000, vram_total_mib: 16000 } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return of(u, o);
    };
  });
  await warm.goto(BASE + '/#/ai/monitor', { waitUntil: 'networkidle' });
  await warm.waitForSelector('.emon .emon-grid', { timeout: 15000 });
  await warm.evaluate(() => { window.__monFails = true; });
  await warm.waitForTimeout(7000);
  const wmon = await text(warm, '.emon');
  if (!/Monitor poll failed|probe could not be reached/i.test(wmon || '')) errs.push('post-warm /api/ai/monitor 500 masked silently by emonCache');

  // B3 (3): /api/ai/live 500 when llama-server (:8080) is online must still show the live readings warning.
  const liveOn = await browser.newPage();
  liveOn.on('pageerror', e => errs.push('pageerror(liveOn): ' + e.message));
  await liveOn.addInitScript(() => {
    const of = window.fetch;
    window.fetch = async (u, o) => {
      const path = String(new URL(u, location.href).pathname);
      if (path === '/api/ai/live') return new Response('{"detail":"boom"}', { status: 500, headers: { 'content-type': 'application/json' } });
      if (path === '/api/storage') {
        const r = await of(u, o); const j = await r.json(); const now = Date.now() / 1000;
        j.ai = { ...(j.ai || {}), pc: { online: true, via: 'mock', observed_at: now }, desktop: { online: true, last_success_at: now, models: [{ id: 'gemma-4-26b', state: 'loaded', context_tokens: 131072 }] } };
        return new Response(JSON.stringify(j), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return of(u, o);
    };
  });
  await liveOn.goto(BASE + '/#/ai', { waitUntil: 'networkidle' });
  await liveOn.waitForTimeout(3000);
  const lbody = await liveOn.locator('.ai-task--chat').innerText();
  if (!/Live readings \(tokens\/s\) are unavailable/i.test(lbody)) errs.push('live 500 warning hidden when desktop (:8080) is online');
} finally { await browser.close(); }
console.log(JSON.stringify(errs, null, 2));
process.exit(errs.length ? 1 : 0);
