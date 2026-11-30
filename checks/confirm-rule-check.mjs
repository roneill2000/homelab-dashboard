// SPEC A (design review 2026-11-27) item 5: confirmation follows consequence.
// One tap + snackbar for non-destructive actions (Wake PC, Check for updates, Refresh telemetry);
// a confirm dialog for the disruptive one (Sleep Gaming PC).
// Fixtures: action POSTs are captured so nothing reaches the broker.
import { chromium } from '@playwright/test';
import { expect } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const b = await chromium.launch({ headless: true });
const now = Math.floor(Date.now() / 1000);
let bad = 0;
const ok = (c, m) => { console.log((c ? 'PASS' : 'FAIL') + ' ' + m); if (!c) bad++; };

async function makePage({ pcOnline }) {
  const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
  await p.route('**/api/action/**', r => r.request().method() === 'POST'
    ? r.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: true }) })
    : r.continue());
  await p.route('**/api/storage*', async r => {
    try {
      const res = await r.fetch(); const j = await res.json();
      const pc = { online: pcOnline, last_success_at: now };
      j.ai = { ...(j.ai || {}), pc, desktop: { online: pcOnline, last_success_at: now, error: null }, kv: { online: pcOnline, last_success_at: now, error: null }, ink: { online: pcOnline, last_success_at: now, error: null }, flash: { online: pcOnline, last_success_at: now, error: null } };
      return r.fulfill({ response: res, json: j });
    } catch { return r.continue(); }
  });
  await p.addInitScript(() => localStorage.setItem('homelab.theme.v3', JSON.stringify('dark')));
  await p.goto(base + '#/overview');
  await p.waitForTimeout(3500);
  return p;
}

async function closePalette(p) {
  if (await p.locator('.m3-search-view').count()) await p.keyboard.press('Escape').catch(() => {});
  await p.waitForTimeout(300);
}
async function openPalette(p) {
  await closePalette(p);
  await p.locator('[aria-label="Find a service"]').first().click();
  await expect(p.locator('.m3-search-view')).toBeVisible({ timeout: 8000 });
}
async function clickCmdAction(p, label) {
  const item = p.locator('.m3-search-view [role="option"]', { hasText: label }).first();
  await item.scrollIntoViewIfNeeded();
  await item.click();
}
function hasDialog(p) { return p.locator('.m3-dialog').count(); }
function snackVisible(p) { return p.locator('.m3-snackbar').count(); }

// 1) PC offline: Wake Gaming PC — one tap, no dialog, snackbar.
{
  const p = await makePage({ pcOnline: false });
  await openPalette(p);
  await clickCmdAction(p, /Wake Gaming PC/);
  await p.waitForTimeout(1500);
  ok(await hasDialog(p) === 0, '⌘K Wake Gaming PC (PC asleep) shows no confirm dialog');
  ok(await snackVisible(p) > 0, '⌘K Wake Gaming PC (PC asleep) shows a snackbar');
  await closePalette(p); await p.close();
}
// 2) PC online: Sleep Gaming PC — confirm dialog appears.
{
  const p = await makePage({ pcOnline: true });
  await openPalette(p);
  await clickCmdAction(p, /Sleep Gaming PC/);
  await expect(p.locator('.m3-dialog', { hasText: /Put the gaming PC to sleep\?/ })).toBeVisible({ timeout: 8000 });
  ok(true, '⌘K Sleep Gaming PC (PC awake) opens the confirm dialog');
  await p.keyboard.press('Escape'); await p.waitForTimeout(500); await p.close();
}
// 3) Either state: Check for updates — one tap, no dialog, snackbar.
{
  const p = await makePage({ pcOnline: true });
  await openPalette(p);
  await clickCmdAction(p, /Check for updates/);
  await p.waitForTimeout(1500);
  ok(await hasDialog(p) === 0, '⌘K Check for updates shows no confirm dialog');
  ok(await snackVisible(p) > 0, '⌘K Check for updates shows a snackbar');
  await closePalette(p); await p.close();
}
// 4) Either state: Refresh telemetry — one tap, no dialog, snackbar.
{
  const p = await makePage({ pcOnline: true });
  await openPalette(p);
  await clickCmdAction(p, /Refresh telemetry/);
  await p.waitForTimeout(1500);
  ok(await hasDialog(p) === 0, '⌘K Refresh telemetry shows no confirm dialog');
  ok(await snackVisible(p) > 0, '⌘K Refresh telemetry shows a snackbar');
  await closePalette(p); await p.close();
}

await b.close();
if (bad) { console.log(`confirm-rule-check: ${bad} failure(s)`); process.exit(1); }
console.log('PASS confirm-rule: one-tap actions snackbar, irreversible ones confirm');
