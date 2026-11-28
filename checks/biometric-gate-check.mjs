// Biometric action gate (SPEC v1.11 item B): when window.AndroidBridge?.requestAuth exists, disruptive
// confirmations ask natively first; cancelled means nothing is POSTed and a short snackbar shows.
// Browsers without the bridge behave exactly as before. Pause AI is the test action (dialog + POST).
import { chromium } from '@playwright/test';
import { expect } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const b = await chromium.launch({ headless: true });
let bad = 0;
const ok = (c, m) => { console.log((c ? 'PASS' : 'FAIL') + ' ' + m); if (!c) bad++; };

async function makePage({ bridge, authResult }) {
  const p = await b.newPage({ viewport: { width: 412, height: 915 }, isMobile: true, hasTouch: true });
  const posts = [];
  await p.route('**/api/action/**', r => r.request().method() === 'POST' ? r.abort() : r.continue());
  await p.route('**/api/action/ai-pause', r => { posts.push(r.request().postData()); return r.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: true }) }); });
  await p.route('**/api/ai/queue', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ enabled: true, holder: null, queue: [], count: 0, manual_paused: false, manual_pause_since: null, game_paused: false, note: '' }) }));
  await p.route('**/api/storage*', async r => { try { const res = await r.fetch(); const j = await res.json(); j.ai = { ...(j.ai || {}), pc: { ...(j.ai?.pc || {}), online: true } }; return r.fulfill({ response: res, json: j }); } catch { return r.continue(); } });
  if (bridge) {
    await p.addInitScript(({ result }) => {
      window.AndroidBridge = { requestAuth: (id, title, subtitle, maxAgeSec) => setTimeout(() => window.__homelabAuthResult(id, result), 80) };
    }, { result: authResult });
  }
  await p.addInitScript(() => localStorage.setItem('homelab.theme.v3', JSON.stringify('dark')));
  await p.goto(base + '#/overview');
  await p.waitForTimeout(3500);
  return { p, posts };
}

async function clickPauseAndConfirm({ p }) {
  const actions = p.locator('.ov-actions').first();
  const pauseBtn = actions.locator('.m3-btn', { hasText: /Pause AI|Resume AI/ }).first();
  await expect(pauseBtn).toBeEnabled({ timeout: 8000 });
  await pauseBtn.click();
  const dlg = p.getByRole('dialog', { name: /Unload models & pause AI|Resume Local AI/ });
  await expect(dlg).toBeVisible({ timeout: 5000 });
  const confirmBtn = dlg.locator('.m3-btn', { hasText: /Pause AI|Resume AI/ }).last();
  await confirmBtn.click();
  await p.waitForTimeout(1500);
}

// 1) No bridge: unchanged — the confirm dialog still POSTs {"paused":true}.
{
  const { p, posts } = await makePage({ bridge: false });
  await clickPauseAndConfirm({ p });
  ok(posts.some(d => d === '{"paused":true}'), 'no bridge: confirm still POSTs {"paused":true} (unchanged)');
  await p.close();
}
// 2) Bridge says cancelled: nothing is POSTed and a short snackbar shows.
{
  const { p, posts } = await makePage({ bridge: true, authResult: { ok: false, reason: 'cancelled' } });
  await clickPauseAndConfirm({ p });
  ok(!posts.some(d => d.includes('paused')), 'bridge cancelled: no POST is sent');
  const snack = await p.locator('.m3-snackbar').allInnerTexts();
  ok(snack.some(t => /Biometric check cancelled/.test(t)), `bridge cancelled: snackbar shows (${snack[0] || 'none'})`);
  await p.close();
}
// 3) Bridge says ok: the POST still happens (the native gate passed).
{
  const { p, posts } = await makePage({ bridge: true, authResult: { ok: true, reason: 'biometric' } });
  await clickPauseAndConfirm({ p });
  ok(posts.some(d => d === '{"paused":true}'), 'bridge ok: confirm POSTs {"paused":true}');
  await p.close();
}

await b.close();
if (bad) { console.log(`biometric-gate-check: ${bad} failure(s)`); process.exit(1); }
console.log('PASS biometric-gate: no bridge unchanged, cancelled blocks the POST with a snackbar, ok sends the POST');
