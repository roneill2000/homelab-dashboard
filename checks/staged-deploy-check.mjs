// Staged / not deployed notice on the Updates page (fleet.staged from the Proxmox probe): it appears
// when repo commits or live-file drift exist, counts both together, and hides cleanly when everything
// matches or when no deployed SHA was ever recorded. /api/fleet and /api/updates are mocked here;
// nothing is POSTed and no live host is touched.
import { chromium } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const root = base.replace(/\/$/, '');
const b = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: true });
let bad = 0;
const ok = (name, c) => { console.log(`${c ? 'PASS' : 'FAIL'} ${name}`); if (!c) bad++; };
const now = Math.floor(Date.now() / 1000);
const live = await (await fetch(root + '/api/fleet')).json().catch(() => ({}));
if (!live.observed_at) { console.log('FAIL live /api/fleet has no observed_at - the preview did not reach the dashboard'); await b.close(); process.exit(1); }
const updates = { job: { kind: 'check', status: 'complete', started_at: now - 60, finished_at: now - 30 }, checked_at: now - 30, items: [] };
const stagedOn = { available: true, deployed_sha: '165d7a012345', head: 'abc1234def56', count: 4,
  commits: [{ sha: 'abc1234', subject: 'alerts: watch C200 temps' }, { sha: 'def5678', subject: 'backend: faster storage probe' },
            { sha: '9988776', subject: 'fleet: nicer host cards' }, { sha: '1122334', subject: 'docs: hidden subject' }],
  drift: ['homelab-update'] };
let fleetBody = { ...live, observed_at: now, staged: stagedOn };

const page = async width => {
  const p = await b.newPage({ viewport: { width, height: 900 } });
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  await p.route('**/api/fleet*', r => r.fulfill({ status: 200, body: JSON.stringify(fleetBody), headers: { 'content-type': 'application/json' } }));
  await p.route('**/api/updates', r => r.request().method() === 'POST' ? r.abort() : r.fulfill({ json: updates }));
  await p.route('**/api/action/**', r => r.abort());
  await p.goto(base + '#/fleet/updates', { waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(3000);
  return { p, errors };
};

// Staged: commits + drift render as one compact line.
const { p, errors } = await page(1280);
const pill = p.locator('.staged-deploy');
ok('notice shows when commits are staged', await pill.count() === 1);
const txt = ((await pill.textContent().catch(() => '')) || '');
ok('counts commits and drifted files together (4+1=5)', txt.includes('5 staged · not deployed'));
ok('shows the first three subjects with an ellipsis', txt.includes('alerts: watch C200 temps') && txt.includes('fleet: nicer host cards') && txt.includes('…') && !txt.includes('docs: hidden subject'));
ok('names the drifted live file, singular', txt.includes('live homelab-update differs from repo'));
ok('phone width: no horizontal overflow', await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
await p.close();

// Everything matches: the notice must be gone, not a "0 staged" pill.
fleetBody = { ...live, observed_at: now, staged: { available: true, deployed_sha: 'abc1234def56', head: 'abc1234def56', count: 0, commits: [], drift: [] } };
{ const { p, errors } = await page(390);
  ok('hidden when everything is deployed', await p.locator('.staged-deploy').count() === 0);
  ok('hidden at 390 px too and no page errors', errors.length === 0);
  await p.close(); }

// Drift only (repo at the deployed SHA but live files tampered with): notice returns, drift-only wording.
fleetBody = { ...live, observed_at: now, staged: { available: true, deployed_sha: 'abc1234def56', head: 'abc1234def56', count: 0, commits: [], drift: ['homelab-update', 'homelab-alerts'] } };
{ const { p } = await page(1280);
  const t2 = ((await p.locator('.staged-deploy').textContent().catch(() => '')) || '');
  ok('drift alone shows the notice', t2.includes('2 staged · not deployed') && t2.includes('live homelab-update / homelab-alerts differ from repo'));
  await p.close(); }

// No record yet (available false): hidden rather than guessed.
fleetBody = { ...live, observed_at: now, staged: { available: false, reason: 'no-record' } };
{ const { p, errors } = await page(1280);
  ok('hidden while no deployed SHA is recorded', await p.locator('.staged-deploy').count() === 0);
  ok('no staged section at all is also hidden', (delete fleetBody.staged, true));
  await p.reload({ waitUntil: 'domcontentloaded' }); await p.waitForTimeout(2500);
  ok('no notice without a staged section', await p.locator('.staged-deploy').count() === 0);
  ok('no page errors across all fixtures', errors.length === 0);
  await p.close(); }

console.log(bad ? `FAIL ${bad} staged-deploy check(s)` : 'PASS staged-deploy: notice counts commits+drift, hides when clean/unknown, drift-only wording, 390 px safe.');
await b.close();
process.exit(bad ? 1 : 0);
