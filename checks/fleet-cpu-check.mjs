// Fleet host cards show the CPU culprit (SPEC-cpu-hog-alerts-20261209 follow-up): an active CPU hog from
// homelab-alerts' state and the top CPU processes from the fleet probe's cpu section, on the Proxmox, Unraid
// and Orange Pi cards, and only while the probe answer is fresh. The whole /api/fleet answer is mocked here;
// nothing is POSTed and no live host is touched.
import { chromium } from '@playwright/test';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const root = base.replace(/\/$/, '');
const b = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: true });
let bad = 0;
const ok = (name, c) => { console.log(`${c ? 'PASS' : 'FAIL'} ${name}`); if (!c) bad++; };

const live = await (await fetch(root + '/api/fleet')).json().catch(() => ({}));
if (!live.observed_at) { console.log('FAIL live /api/fleet has no observed_at - the preview did not reach the dashboard'); await b.close(); process.exit(1); }
const now = Math.floor(Date.now() / 1000);
const cpu = {
  proxmox: {
    hogs: [{ pid: 1234, scope: 'LXC 116', pct: 93, hours: 2.4, cmd: 'python3 ./miner --api-key REDACTED run.py' }],
    top: [{ pid: 1234, pct: 93.2, scope: 'LXC 116', cmd: 'python3 ./miner --api-key REDACTED run.py' },
          { pid: 7, pct: 1.2, scope: 'host', cmd: 'sshd: root@pts/0' }],
  },
  unraid: { hogs: [], top: [{ pid: 42, pct: 88.0, scope: 'host', cmd: './strata-coder' }] },
  orangepi: { hogs: [], top: [{ pid: 3, pct: 9.0, scope: 'host', cmd: 'dnsmasq' }] },
};
const fixture = { ...live, observed_at: now, cpu };
const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
const errors = []; p.on('pageerror', e => errors.push(e.message));
await p.route('**/api/fleet*', req => req.fulfill({ status: 200, body: JSON.stringify(fixture), headers: { 'content-type': 'application/json' } }));
await p.goto(base + '#/fleet', { waitUntil: 'domcontentloaded' });
await p.waitForTimeout(3500);

const card = name => p.locator(`.host-grid > .host-card:has(h3:text-is("${name}"))`).first();
const proxmox = await card('Proxmox');
ok('Proxmox card found', await proxmox.count() === 1);
const hog = proxmox.locator('.host-cpu__hogs').first();
ok('active hog banner shows on Proxmox', await hog.count() === 1);
const hogText = ((await hog.textContent().catch(() => '')) || '');
ok('hog names scope, pid, pct and duration', ['LXC 116', 'pid 1234', '93%', '2.4 h'].every(x => hogText.includes(x)));
ok('hog cmdline is the redacted one, not a raw secret', hogText.includes('--api-key REDACTED') && !hogText.includes('hunter2'));
const topRows = proxmox.locator('.host-cpu__top li');
ok('top CPU list has both processes', await topRows.count() === 2);
ok('top row shows pct and cmdline', ((await topRows.first().textContent().catch(() => '')) || '').includes('93.2%'));
ok('unraid card shows its top process', ((await card('Unraid').locator('.host-cpu__top').first().textContent().catch(() => '')) || '').includes('./strata-coder'));
ok('Orange Pi card shows its top process', ((await card('Orange Pi Zero 2W').locator('.host-cpu__top').first().textContent().catch(() => '')) || '').includes('dnsmasq'));
ok('no hog banner on a quiet host', await card('Unraid').locator('.host-cpu__hogs').count() === 0);
ok('no page errors', errors.length === 0);

// Stale probe answer: nothing CPU-related may render (a hog from an hour ago is not a culprit today).
await p.route('**/api/fleet*', req => req.fulfill({ status: 200, body: JSON.stringify({ ...fixture, observed_at: now - 600 }), headers: { 'content-type': 'application/json' } }));
await p.reload({ waitUntil: 'domcontentloaded' });
await p.waitForTimeout(3000);
ok('stale fleet answer hides the CPU section', await p.locator('.host-grid .host-cpu').count() === 0);

// No cpu section at all (probe older than this change): the cards render as before, no empty shells.
// The live probe answer now carries cpu (deployed 9 Dec), so it must be dropped from the fixture, not just spread.
const { cpu: _dropped, ...noCpuLive } = live;
await p.route('**/api/fleet*', req => req.fulfill({ status: 200, body: JSON.stringify({ ...noCpuLive, observed_at: now }), headers: { 'content-type': 'application/json' } }));
await p.reload({ waitUntil: 'domcontentloaded' });
await p.waitForTimeout(3000);
ok('missing cpu section renders no CPU section', await p.locator('.host-grid .host-cpu').count() === 0);

await b.close();
if (bad) { console.log(`${bad} FAILURES`); process.exit(1); }
console.log('PASS fleet-cpu-check');
