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
} finally { await browser.close(); }
console.log(JSON.stringify(errs, null, 2));
process.exit(errs.length ? 1 : 0);
