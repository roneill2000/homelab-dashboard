// Request flood guard (the 20 Nov 2026 incident, fixed in commit 7ac0304).
// On 20 Nov a collapsed Ask AI on Overview fetched /api/qwen about 108 times a second: the re-arm line was
// setTimeout(check, busyNow()?3000:(collapsedRef.current?Infinity:15000)), and WebIDL turns Infinity into 0,
// so the timer fired at once. Every other check passed that day, so the storm reached the live dashboard.
// This check opens each page in a fresh tab, lets it settle 3 s, then counts every /api/ GET per path
// (query string ignored) for 20 s. The fastest normal poll in the app is 2 s (/api/ai/live on Local AI),
// which is 10 requests in a 20 s window, so a path above 12 in the window is a flood.
// GET only: every non-GET request is aborted, so no control action can reach the lab (as in the other checks).
// Flood safety: once GUARD requests to one path have been seen in total, later requests to that path are
// answered 503 by this script instead of being proxied to the live dashboard (192.168.0.2). The counts are
// taken in the route handler, so the flood is still counted and still fails.
import { chromium } from '@playwright/test';

const base = process.env.DASHBOARD_URL || 'http://192.168.0.2';
const SETTLE_MS = 3000, WINDOW_MS = 20000, LIMIT = 12, GUARD = 60;
const CASES = [
  { label: 'Overview 1440x900', hash: '#/overview', viewport: { width: 1440, height: 900 }, ready: '.ov-hero' },
  { label: 'Overview 412x915', hash: '#/overview', viewport: { width: 412, height: 915 }, ready: '.ov-hero' },
  { label: 'Local AI', hash: '#/ai', viewport: { width: 1440, height: 900 }, ready: '.qwen-section' },
  { label: 'Operations > Logs', hash: '#/ops/logs', viewport: { width: 1440, height: 900 }, ready: '.nightly-panel' },
  // Collapsed Ask AI plus a hidden tab: one mount fetch at most, then quiet (Spec C, Part D).
  { label: 'Overview, Ask AI collapsed + tab hidden', hash: '#/overview', viewport: { width: 1440, height: 900 }, ready: '.qwen-collapsed', hidden: true, qwenCap: 2 },
];

const browser = await chromium.launch({ ...(process.env.PW_NO_CHROME ? {} : { channel: 'chrome' }), headless: true });
const fails = [];

async function measure(c) {
  const context = await browser.newContext({ viewport: c.viewport, reducedMotion: 'reduce' });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const total = new Map(), win = new Map();
  let counting = false;
  const bump = (m, p) => m.set(p, (m.get(p) || 0) + 1);
  await page.route(url => new URL(url).pathname.startsWith('/api/'), async r => {
    const path = new URL(r.request().url()).pathname;
    if (r.request().method() !== 'GET') return r.abort();
    bump(total, path);
    if (counting) bump(win, path);
    if (total.get(path) > GUARD) return r.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"request-rate-check flood guard"}' });
    return r.fallback();
  });
  // Force the hidden state before any page script runs, so every document.hidden poll guard sees it.
  if (c.hidden) await page.addInitScript(() => {
    Object.defineProperty(document, 'visibilityState', { get: () => 'hidden', configurable: true });
    Object.defineProperty(document, 'hidden', { get: () => true, configurable: true });
  });
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto(new URL(c.hash, base.endsWith('/') ? base : base + '/').href, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(SETTLE_MS);
  // A flood can keep the main thread busy, so a missing panel is reported as a warning, never as the FAIL line.
  let settled = true;
  try { await page.locator(c.ready).first().waitFor({ state: 'attached', timeout: 8000 }); } catch { settled = false; }
  const hash = new URL(page.url()).hash;   // read from the browser session: no round trip into a busy main thread
  counting = true;
  await page.waitForTimeout(WINDOW_MS);
  counting = false;
  const counts = [...win.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  await context.close();
  return { settled, hash, counts, errors, qwenTotal: total.get('/api/qwen') || 0 };
}

for (const c of CASES) {
  const { settled, hash, counts, errors, qwenTotal } = await measure(c);
  const over = counts.filter(([, n]) => n > LIMIT);
  const qwen = counts.find(([p]) => p === '/api/qwen')?.[1] ?? 0;
  const shown = counts.some(([p]) => p === '/api/qwen') ? counts : [...counts, ['/api/qwen', 0]];
  console.log(`INFO ${c.label}: ${hash || '(no hash)'} settled=${settled} ${shown.map(([p, n]) => `${p}=${n}`).join(' ')} /api/qwen total since load=${qwenTotal}`);
  if (!settled) console.log(`WARN ${c.label}: the page did not show ${c.ready} within 8 s (a flooded main thread does this)`);
  if (errors.length) console.log(`WARN ${c.label}: page errors ${errors.slice(0, 3).join(' | ')}`);
  for (const [p, n] of over) fails.push(`${c.label}: ${p} requested ${n} times in ${WINDOW_MS / 1000} s (limit ${LIMIT}, the fastest normal poll gives 10)`);
  if (c.qwenCap !== undefined && qwen > c.qwenCap) fails.push(`${c.label}: /api/qwen requested ${qwen} times, limit ${c.qwenCap} while collapsed and hidden`);
}

if (fails.length) { for (const f of fails) console.log('FAIL ' + f); console.log(`${fails.length} request-rate problem(s).`); process.exitCode = 1; }
else console.log(`PASS: ${CASES.length} pages counted over ${WINDOW_MS / 1000} s after a ${SETTLE_MS / 1000} s settle, no /api/ path above ${LIMIT} requests, collapsed Ask AI plus a hidden tab stayed within ${CASES[4].qwenCap} /api/qwen requests, no control action left the preview.`);
await browser.close();
