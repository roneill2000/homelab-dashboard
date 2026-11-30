// Services Ryan stops on purpose (spec 2 follow-up, 30 Nov 2026). Minecraft's Java server sits between sessions, so a
// closed port is normal: its tile must read "Stopped", must not appear in the Unreachable filter or its count, while
// a service that really is down keeps reading "Unreachable". Only the telemetry reading is mocked; nothing is POSTed.
import { chromium } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const root = base.replace(/\/$/, '');
const b = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: true });
let bad = 0;
const ok = (name, c) => { console.log(`${c ? 'PASS' : 'FAIL'} ${name}`); if (!c) bad++; };

const tel = await (await fetch(root + '/api/telemetry')).json();
if (!tel.updated_at) { console.log('FAIL live telemetry has no updated_at - the preview did not reach the dashboard'); await b.close(); process.exit(1); }
// minecraft down (its normal state today), kuma forced down as the control, router kept up as the baseline.
const svc = { ...(tel.services || {}), minecraft: false, kuma: false, router: true };

const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
const errors = []; p.on('pageerror', e => errors.push(e.message));
await p.route('**/api/telemetry*', req => req.fulfill({ status: 200, body: JSON.stringify({ ...tel, services: svc }), headers: { 'content-type': 'application/json' } }));
await p.goto(base + '#/services', { waitUntil: 'domcontentloaded' });
await p.waitForTimeout(3500);

const dot = id => p.locator(`.service-card[data-id="${id}"] .service-dot`).first();
const chipText = async id => ((await p.locator(`.service-card[data-id="${id}"] .service-state`).first().textContent().catch(() => '')) || '').trim();
for (const id of ['minecraft', 'kuma', 'router']) {
  if (await dot(id).count() !== 1) { console.log(`FAIL ${id}: no service tile found`); bad++; }
}
ok('minecraft: tile reads Stopped', await dot('minecraft').getAttribute('aria-label') === 'Stopped');
ok('minecraft: status chip reads Stopped', (await chipText('minecraft')).endsWith('Stopped'));
ok('minecraft: dot is neutral, not the offline style', !/offline/.test(await dot('minecraft').getAttribute('class') || ''));
ok('minecraft: still appears in All statuses with its name', await p.locator('.service-card[data-id="minecraft"] h3').textContent().then(t => (t || '').includes('Minecraft')));
ok('control: a service that is really down still reads Unreachable', await dot('kuma').getAttribute('aria-label') === 'Unreachable');
ok('control: an online service still reads Online', await dot('router').getAttribute('aria-label') === 'Online');

// The headline count of "monitored online" must not count a stopped-on-purpose service.
const knownLabels = await p.locator('.service-card .service-dot').evaluateAll(els => els.map(e => (e.getAttribute('aria-label') || '').trim()).filter(l => l === 'Online' || l === 'Unreachable' || l === 'Stale'));
const subtitle = await p.locator('.m3-page-header__subtitle').first().textContent().catch(() => '');
ok('headline count excludes the stopped service', (subtitle || '').includes(`of ${knownLabels.length} monitored online`));

// The Unreachable filter: it shows the down service and hides the stopped one.
const trigger = p.getByRole('combobox', { name: 'Service status filter' });
await trigger.click(); await p.waitForTimeout(300);
await p.getByRole('option', { name: 'Unreachable' }).click(); await p.waitForTimeout(600);
const shown = await p.locator('.service-card').evaluateAll(els => els.map(e => e.dataset.id));
ok('filter Unreachable: shows the down service and hides the stopped one', shown.includes('kuma') && !shown.includes('minecraft'));
await trigger.click(); await p.waitForTimeout(300);
await p.getByRole('option', { name: 'All statuses' }).click(); await p.waitForTimeout(600);
const shownAll = await p.locator('.service-card').evaluateAll(els => els.map(e => e.dataset.id));
ok('filter All statuses: the stopped service is still listed', shownAll.includes('minecraft'));

ok('no page errors', errors.length === 0);
await p.screenshot({ path: '.preview/service-state.png' });
if (bad) { console.log(`service-state-check: ${bad} failure(s)${errors.length ? ' | ' + errors.slice(0, 3).join(' | ') : ''}`); await b.close(); process.exit(1); }
console.log('PASS service-state: stopped-on-purpose tile reads Stopped, stays out of the Unreachable filter and count, a real down service still reads Unreachable');
await b.close();
