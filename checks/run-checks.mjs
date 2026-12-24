// Runs every Playwright check against a local preview and prints one summary line per script.
// Usage: npm run check            the GATE scripts (must always pass); starts preview.py on 127.0.0.1:8799
//        npm run check:fast       core 8-script smoke/layout/a11y gate (~35 s)
//        npm run check:all        every script, including ones that fail on stale live data
//        node run-checks.mjs ui-smoke responsive-check   only these scripts
//        CHECK_JOBS=2 npm run check                      override parallel worker count (default min(3, cpus))
// Exit code 0 only when every script exited 0 with no FAIL line and no timeout.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, openSync, closeSync, readFileSync, readdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { availableParallelism } from 'node:os';

const URL = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const LOCK_FILE = '/tmp/homelab-dashboard-check.lock';
const STATUS_FILE = '/tmp/homelab-dashboard-check.json';
// Checks prefer Google Chrome; where it is not installed (e.g. the Proxmox host) they use Playwright's bundled
// Chromium instead (npx playwright install chromium-headless-shell).
const CHROME = ['/opt/google/chrome/chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  'C:/Program Files/Google/Chrome/Application/chrome.exe'].some(p => existsSync(p));
if (!CHROME) process.env.PW_NO_CHROME = '1';
const SKIP = new Set(['memos-check', 'nightly-live-check']);  // need live services, not the preview
// Passed on the unchanged dashboard on 26 Oct 2026. The others (ai, coverage, gpu, log, log-groups) already
// failed then because they expect old live data (service counts, Kasm, GPU state); they are not a gate.
const GATE = ['biometric-gate-check', 'accessibility-check', 'ai-controls-check', 'ask-history-check', 'activity-check', 'android-bridge-check', 'cache-forecast-check', 'content-check', 'fonts-check', 'menu-check', 'nightly-check', 'nightly-fine-check', 'redteam-ui-check',
  'overlay-check', 'qwen-check', 'request-rate-check', 'gpu-hardware-check', 'engine-monitor-check', 'icons-check', 'nav-bounce-check', 'featured-contrast-check', 'timeline-cls-check', 'services-pin-focus-check', 'service-state-check', 'focus-drops-check', 'colour-dialog-check', 'ai-asleep-check', 'vram-hint-check', 'panel-failure-check', 'stale-metric-check', 'responsive-check', 'ui-audit-check', 'ui-smoke', 'updates-check', 'updates-error-check', 'ai-poll-check', 'idle-poll-check', 'quick-actions-check', 'confirm-rule-check', 'moment-surfaces-check',
  'flash-smart-check', 'flash-ram-check', 'fleet-cpu-check', 'staged-deploy-check', 'restore-drill-check', 'iptv-check'];
const FAST = ['ui-smoke', 'accessibility-check', 'responsive-check', 'ui-audit-check', 'content-check', 'service-state-check', 'menu-check'];
// Longest scripts first so parallel workers don't sit idle waiting on a single slow tail script.
const SLOW_FIRST = ['request-rate-check', 'overlay-check', 'ai-controls-check', 'ask-history-check', 'redteam-ui-check', 'gpu-hardware-check', 'flash-smart-check', 'flash-ram-check', 'panel-failure-check', 'featured-contrast-check', 'qwen-check'];
const args = process.argv.slice(2), all = args.includes('--all'), fast = args.includes('--fast');
const wanted = args.filter(a => a !== '--all' && a !== '--fast');
if (!all && !wanted.length) wanted.push(...(fast ? FAST : GATE));
const rank = n => { const i = SLOW_FIRST.indexOf(n); return i === -1 ? SLOW_FIRST.length : i; };
const scripts = readdirSync('checks').filter(f => /^(ui-smoke|.*-check)\.mjs$/.test(f)).map(f => f.slice(0, -4))
  .filter(n => !SKIP.has(n) && (!wanted.length || wanted.includes(n)))
  .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
const defaultJobs = Math.max(1, Math.min(3, availableParallelism ? availableParallelism() : 3));
const JOBS = Math.max(1, Math.min(scripts.length || 1, Number(process.env.CHECK_JOBS) || defaultJobs));

const run = (cmd, args, ms) => new Promise(resolve => {
  const p = spawn(cmd, args, { env: { ...process.env, DASHBOARD_URL: URL } });
  let out = ''; p.stdout.on('data', d => out += d); p.stderr.on('data', d => out += d);
  const t = setTimeout(() => { p.kill('SIGKILL'); out += '\nTIMEOUT'; }, ms);
  p.on('close', code => { clearTimeout(t); resolve({ code, out }); });
});

const pidAlive = pid => { try { process.kill(pid, 0); return true; } catch { return false; } };
let hasLock = false;
const releaseLock = () => {
  if (!hasLock) return;
  hasLock = false;
  try { unlinkSync(LOCK_FILE); } catch {}
  try { unlinkSync(STATUS_FILE); } catch {}
};
const writeStatus = (st) => {
  try { writeFileSync(STATUS_FILE, JSON.stringify({ pid: process.pid, ...st }) + '\n'); } catch {}
};

// Prevent two sessions from running Playwright/preview.py concurrently on the same host (thrashing CPU & port 8799).
for (let attempt = 0; attempt < 2; attempt++) {
  try {
    const fd = openSync(LOCK_FILE, 'wx');
    writeFileSync(fd, String(process.pid) + '\n');
    closeSync(fd);
    hasLock = true;
    break;
  } catch (e) {
    if (e.code !== 'EEXIST') throw e;
    const holder = Number((existsSync(LOCK_FILE) ? readFileSync(LOCK_FILE, 'utf8') : '').trim());
    if (holder && holder !== process.pid && pidAlive(holder)) {
      let detail = `pid ${holder}`;
      try {
        const st = JSON.parse(readFileSync(STATUS_FILE, 'utf8'));
        const elapsed = Math.max(0, Math.round((Date.now() - (st.started_at || Date.now())) / 1000));
        if (st.current) detail += `, [${st.index}/${st.total}] ${st.current}, elapsed ${elapsed}s`;
      } catch {}
      console.log(`BUSY another check run is active (${detail}) — wait for it to finish`);
      process.exit(1);
    }
    try { unlinkSync(LOCK_FILE); } catch {}
  }
}

let preview = null;
const cleanup = (sig) => { if (preview) preview.kill(); releaseLock(); if (sig) process.exit(130); };
process.on('exit', () => cleanup());
process.on('SIGINT', () => cleanup('SIGINT'));
process.on('SIGTERM', () => cleanup('SIGTERM'));

const startedAt = Date.now();
const total = scripts.length;
const padN = String(total).length;
const fmtIdx = i => `[${String(i).padStart(padN, '0')}/${total}]`;
writeStatus({ started_at: startedAt, index: 0, total, current: 'build', ok: 0, bad: 0, jobs: JOBS });
console.log(`START dashboard checks (${total} script${total === 1 ? '' : 's'}, ${JOBS} parallel worker${JOBS === 1 ? '' : 's'}, pid ${process.pid})`);

// The committed index.html must be exactly what build.mjs produces from the committed sources: a bundle built from
// uncommitted or machine-specific files once deployed colour tokens the source could not reproduce (27 Oct 2026).
{
  const { execFileSync } = await import('node:child_process');
  const before = execFileSync('git', ['hash-object', 'index.html']).toString().trim();
  execFileSync('node', ['build.mjs'], { stdio: 'ignore' });
  const after = execFileSync('git', ['hash-object', 'index.html']).toString().trim();
  if (before !== after) { console.log('BAD  index.html was not built from these sources; it has now been rebuilt. Review and commit it, then rerun.'); process.exit(1); }
  console.log('OK   build                  index.html matches a fresh build');
}

if (!process.env.DASHBOARD_URL) {
  // Refuse to run if something already serves the preview port: the checks would test that server's build, not this one.
  let busy = false; try { await fetch(URL); busy = true; } catch {}
  if (busy) { console.log(`BAD  ${URL} is already in use (another preview.py?). Stop it first: pkill -f "scripts/preview.py"`); process.exit(1); }
  preview = spawn('python3', ['scripts/preview.py'], { stdio: 'ignore' });
  for (let i = 0; i < 60; i++) {
    try { if ((await fetch(URL)).ok) break; } catch {}
    await new Promise(r => setTimeout(r, 1000));
  }
}
const fmtEta = s => s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
const fmtBar = (done, tot, w = 16) => {
  const n = tot ? Math.round((done / tot) * w) : 0;
  return `[${'#'.repeat(n)}${'.'.repeat(Math.max(0, w - n))}]`;
};
mkdirSync('.preview', { recursive: true });
let bad = 0, passedScripts = 0, doneCount = 0, nextIdx = 0;
const log = new Array(scripts.length);
const running = new Set();

const worker = async () => {
  while (true) {
    const idx = nextIdx++;
    if (idx >= scripts.length) return;
    const name = scripts[idx];
    const t0 = Date.now();
    running.add(name);
    writeStatus({ started_at: startedAt, index: doneCount, total, pct: Math.round((doneCount / total) * 100), current: [...running].join(', '), ok: passedScripts, bad, jobs: JOBS });
    // Some checks read live telemetry through the preview and can flake (e.g. identical chart samples).
    // A failed script is retried once; only a script that fails twice in a row counts as BAD.
    let { code, out } = await run('node', [`checks/${name}.mjs`], 300000);
    let retried = false;
    const failed = () => code !== 0 || /^FAIL/m.test(out) || out.includes('TIMEOUT');
    if (failed()) { retried = true; ({ code, out } = await run('node', [`checks/${name}.mjs`], 300000)); }
    const pass = (out.match(/^PASS/gm) || []).length, fail = (out.match(/^FAIL.*$/gm) || []);
    const ok = !failed();
    running.delete(name);
    doneCount++;
    if (ok) passedScripts++; else bad++;
    const dur = Math.round((Date.now() - t0) / 1000);
    const elapsedS = (Date.now() - startedAt) / 1000;
    const pct = Math.round((doneCount / total) * 100);
    const etaS = doneCount < total ? Math.round((elapsedS / doneCount) * (total - doneCount)) : 0;
    const tag = fmtIdx(doneCount);
    writeStatus({ started_at: startedAt, index: doneCount, total, pct, eta_s: etaS, current: [...running].join(', ') || 'finishing', ok: passedScripts, bad, jobs: JOBS });
    console.log(`${ok ? 'OK  ' : 'BAD '} ${fmtBar(doneCount, total)} ${tag} ${String(pct).padStart(3)}%${etaS > 0 ? ` · ~${fmtEta(etaS)} left` : ''} · ${name} (${dur}s, pass=${pass}${fail.length ? ` fail=${fail.length}` : ''}${retried ? (ok ? ', retried' : ', failed twice') : ''})`);
    for (const f of fail) console.log('       ' + f.slice(0, 300));
    if (!ok && !fail.length) console.log('       ' + out.trim().split('\n').slice(-3).join(' | ').slice(0, 300));
    log[idx] = `### ${name}\n${out}`;
  }
};

await Promise.all(Array.from({ length: JOBS }, () => worker()));
writeFileSync('.preview/check-output.txt', log.filter(Boolean).join('\n\n'));
if (preview) preview.kill();
releaseLock();
const totalS = Math.round((Date.now() - startedAt) / 1000);
console.log(bad ? `\n${bad} script(s) not OK (${fmtEta(totalS)}). Full output: .preview/check-output.txt` : `\nALL CHECKS OK (${total} scripts, ${fmtEta(totalS)}, ${JOBS} workers)`);
process.exit(bad ? 1 : 0);
