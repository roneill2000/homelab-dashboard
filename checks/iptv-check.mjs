import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const URL = process.env.DASHBOARD_URL || 'http://127.0.0.1:8788';
const SHOTS = process.env.IPTV_SHOTS_DIR || '';
if (SHOTS) fs.mkdirSync(SHOTS, {recursive: true});

const NOW_ISO = new Date(Date.now() - 2 * 3600 * 1000).toISOString();
const OLD_ISO = new Date(Date.now() - 48 * 3600 * 1000).toISOString();

const STATES = {
  recording: {
    ok: true,
    loading: false,
    observed_at: Math.floor(Date.now() / 1000),
    recorder: {
      online: true,
      version: '1.3.0',
      recording_now: [
        {id: 12, title: 'ABC World News Tonight', channel_id: 'ABCWPVI.us', start: '2026-12-24T23:30:00Z', end: '2026-12-25T00:00:00Z', status: 'finishing'},
      ],
      upcoming: [
        {id: 21, title: 'Evening Magazine', channel_id: 'NBC.us', start: '2026-12-25T01:00:00Z', end: '2026-12-25T01:30:00Z', status: 'scheduled', repeat_id: 1},
        {id: 22, title: 'Late Highlights', channel_id: 'ESPN.us', start: '2026-12-25T04:00:00Z', end: '2026-12-25T05:00:00Z', status: 'scheduled', repeat_id: 0},
      ],
      recent: [
        {id: 4, title: 'Morning Briefing', channel_id: 'ABCWPVI.us', start: '2026-12-24T11:00:00Z', end: '2026-12-24T12:00:00Z', status: 'done'},
      ],
      failed: [],
      connections_used: 1,
      max_connections: 2,
      disk_free_bytes: 3126391504896,
      disk_min_free_bytes: 214748364800,
      low_disk: false,
      repeat_count: 1,
      scheduled_count: 2,
    },
  },
  idle: {
    ok: true,
    loading: false,
    observed_at: Math.floor(Date.now() / 1000),
    recorder: {
      online: true,
      version: '1.3.0',
      recording_now: [],
      upcoming: [
        {id: 21, title: 'Evening Magazine', channel_id: 'NBC.us', start: '2026-12-25T01:00:00Z', end: '2026-12-25T01:30:00Z', status: 'scheduled', repeat_id: 0},
      ],
      recent: [
        {id: 4, title: 'ABC World News Tonight', channel_id: 'ABCWPVI.us', start: '2026-12-24T06:21:32Z', end: '2026-12-24T06:36:00Z', status: 'done'},
      ],
      failed: [
        // Older than 24h: visible on Media card, hidden on Overview line.
        {id: 8, title: 'Old Failed Show', channel_id: 'OLD.us', start: OLD_ISO, end: OLD_ISO, status: 'failed'},
      ],
      connections_used: 0,
      max_connections: 2,
      disk_free_bytes: 3126391504896,
      disk_min_free_bytes: 214748364800,
      low_disk: false,
      repeat_count: 0,
      scheduled_count: 1,
    },
  },
  failed: {
    ok: true,
    loading: false,
    observed_at: Math.floor(Date.now() / 1000),
    recorder: {
      online: true,
      version: '1.3.0',
      recording_now: [],
      upcoming: [],
      recent: [
        {id: 4, title: 'Morning Briefing', channel_id: 'ABCWPVI.us', start: '2026-12-24T11:00:00Z', end: '2026-12-24T12:00:00Z', status: 'done'},
      ],
      failed: [
        {id: 9, title: 'Championship Game', channel_id: 'SPORT.us', start: NOW_ISO, end: NOW_ISO, status: 'interrupted'},
        {id: 8, title: 'Old Failed Show', channel_id: 'OLD.us', start: OLD_ISO, end: OLD_ISO, status: 'failed'},
      ],
      connections_used: 0,
      max_connections: 2,
      disk_free_bytes: 3126391504896,
      disk_min_free_bytes: 214748364800,
      low_disk: false,
      repeat_count: 0,
      scheduled_count: 0,
    },
  },
  offline: {
    ok: true,
    loading: false,
    observed_at: Math.floor(Date.now() / 1000),
    recorder: {
      online: false,
      version: null,
      recording_now: [],
      upcoming: [],
      recent: [],
      failed: [],
      connections_used: null,
      max_connections: null,
      disk_free_bytes: null,
      disk_min_free_bytes: null,
      low_disk: false,
      repeat_count: 0,
      scheduled_count: 0,
    },
  },
};

const browser = await chromium.launch({...(process.env.PW_NO_CHROME ? {} : {channel: 'chrome'}), headless: true});
const errors = [];

try {
  for (const [name, payload] of Object.entries(STATES)) {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, colorScheme: 'light'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(`${name}: ${e.message}`));
    await page.route('**/api/iptv', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(payload)}));
    await page.goto(URL + '/#/overview', {waitUntil: 'domcontentloaded'});
    await page.waitForTimeout(700);

    const homeRow = page.locator('.ov-rows').getByText('IPTV recorder', {exact: true});
    if (name === 'recording') {
      await expect(homeRow).toBeVisible();
      await expect(page.locator('.ov-rows')).toContainText('Finishing ABC World News Tonight');
    } else if (name === 'failed') {
      await expect(homeRow).toBeVisible();
      await expect(page.locator('.ov-rows')).toContainText('1 failed');
    } else {
      await expect(homeRow).toHaveCount(0);
    }

    await page.evaluate(() => { location.hash = '#/media'; });
    await page.waitForTimeout(700);

    const recCard = page.getByTestId('iptv-recorder-card');
    await expect(recCard).toBeVisible();
    await expect(page.getByTestId('iptv-app-card')).toHaveCount(0);
    // View only: zero buttons inside the card.
    await expect(recCard.locator('button')).toHaveCount(0);

    if (name === 'recording') {
      await expect(recCard).toContainText('Recording now');
      await expect(recCard).toContainText('ABC World News Tonight');
      await expect(recCard).toContainText('Finishing');
      await expect(recCard).toContainText('1 / 2');
    } else if (name === 'idle') {
      await expect(recCard).toContainText('Online');
      await expect(recCard).toContainText('0 / 2');
      await expect(recCard).toContainText('Old Failed Show');
      await expect(recCard).not.toContainText('Recording now');
    } else if (name === 'failed') {
      await expect(recCard).toContainText('Interrupted');
      await expect(recCard).toContainText('Championship Game');
      await expect(recCard).toContainText('Old Failed Show');
    } else if (name === 'offline') {
      await expect(recCard).toContainText('Offline');
      await expect(recCard).toContainText('Recorder is offline or unreachable.');
    }

    if (SHOTS && name === 'recording') {
      await recCard.scrollIntoViewIfNeeded();
      await page.waitForTimeout(200);
      await page.screenshot({path: path.join(SHOTS, 'iptv-desktop-light.png'), fullPage: false});
      await page.evaluate(() => { location.hash = '#/overview'; });
      await page.waitForTimeout(400);
      await page.locator('.ov-rows').getByText('IPTV recorder', {exact: true}).scrollIntoViewIfNeeded();
      await page.waitForTimeout(200);
      await page.screenshot({path: path.join(SHOTS, 'iptv-home-desktop-light.png'), fullPage: false});
      await page.evaluate(() => { location.hash = '#/media'; });
      await page.waitForTimeout(400);
      await recCard.scrollIntoViewIfNeeded();
    }
    await ctx.close();
  }

  // Dark desktop + light/dark phone screenshots (using recording + failed combo for richest view).
  const rich = structuredClone(STATES.recording);
  rich.recorder.failed = STATES.failed.recorder.failed;

  for (const [label, vp, scheme, mobile] of [
    ['desktop-dark', {width: 1280, height: 900}, 'dark', false],
    ['phone-light', {width: 390, height: 844}, 'light', true],
    ['phone-dark', {width: 390, height: 844}, 'dark', true],
  ]) {
    if (!SHOTS) continue;
    const ctx = await browser.newContext({viewport: vp, colorScheme: scheme, isMobile: mobile, hasTouch: mobile});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(`${label}: ${e.message}`));
    await page.addInitScript((theme) => {
      try { localStorage.setItem('homelab-theme', theme); } catch {}
    }, scheme);
    await page.route('**/api/iptv', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(rich)}));
    await page.goto(URL + '/#/media', {waitUntil: 'domcontentloaded'});
    await page.waitForTimeout(800);
    // Toggle theme button if app ignores localStorage key name.
    const isDark = await page.evaluate(() => document.documentElement.classList.contains('dark') || document.documentElement.dataset.theme === 'dark' || getComputedStyle(document.body).backgroundColor.startsWith('rgb(1') || getComputedStyle(document.body).backgroundColor.startsWith('rgb(2'));
    if ((scheme === 'dark') !== isDark) {
      const btn = page.getByRole('button', {name: /theme|dark|light/i}).first();
      if (await btn.count()) { await btn.click(); await page.waitForTimeout(300); }
    }
    const panel = page.locator('.iptv-panel');
    await panel.scrollIntoViewIfNeeded();
    await page.waitForTimeout(250);
    await page.screenshot({path: path.join(SHOTS, `iptv-${label}.png`), fullPage: false});
    await ctx.close();
  }

  if (errors.length) {
    throw new Error('Page errors:\n' + errors.join('\n'));
  }
  console.log('PASS: IPTV recorder card verified across recording, idle, failed, and offline states.');
} finally {
  await browser.close();
}
