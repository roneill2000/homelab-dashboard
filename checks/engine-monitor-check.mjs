// Local AI > Engine monitor: the whole panel against the backend's own payload (the captured Basalt 0.5.0 samples
// run through backend/ai_monitor.py by checks/fixtures/engine-monitor-fixture.py). Checks the card layout, the two
// hero rates with their 60 s traces, the Context/Requests/Queue tabs, the log window, and what a phone gets.
// Basalt's monitor page (MIT, Jesus Gulfo) is the reference for what each card shows.
import {chromium,expect} from '@playwright/test';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
const base = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const browser = await chromium.launch({...(process.env.PW_NO_CHROME ? {} : {channel: 'chrome'}), headless: true});
const problems = [], errors = [];
try {
  const page = await browser.newPage(); page.on('pageerror', e => errors.push(e.message));
  await page.setViewportSize({width: 1280, height: 900});
  const now = () => Math.floor(Date.now() / 1000);
  const F = JSON.parse(execFileSync('python3', ['checks/fixtures/engine-monitor-fixture.py'], {encoding: 'utf8'}));
  // The log window the dashboard serves is the engine's own lines; three of them here so the count is visible.
  const LOGS3 = [...F.logs, {lvl: 'info', msg: 'request r_0049 started (openai)', src: 'gpu', t: now()}];
  // The captured engine ran one slot; the other two are clones of that slot in other states, so the Slots tab
  // (which Basalt shows only when the engine runs more than one) can be checked.
  const SLOTS1 = JSON.parse(readFileSync('/mnt/share/homelab/design/basalt-monitor-20261120/slots-sample.json', 'utf8'));
  const SLOTS3 = [SLOTS1[0], {...SLOTS1[0], id: 1, state: 'prefill', tok_s: 0, generated: 0, ctx_used: 12000, prompt_tokens: 12000, prefill_done: 6000},
    {...SLOTS1[0], id: 2, state: 'idle', tok_s: 0, generated: 0, ctx_used: 0, prompt_tokens: 0, is_processing: false}];
  const states = {
    basalt: F,
    'multi-slot': {...F, slots: SLOTS3, logs: LOGS3},
    // A dense model: the backend reports where its weights sit (bytes per tier, plus its own warning sentence).
    weights: {...F, logs: LOGS3, logs_reset: now() - 600, experts: {kind: 'weights', unit: 'bytes', note: 'SSD in use', spill: null,
      tiers: [['VRAM', 16106127360], ['RAM', 4294967296], ['SSD', 10737418240]], warn: '10.0 GiB of weights on SSD', totals: null}},
    // llama-server mode: that engine publishes no log window, so the Log card must say so instead of looking broken.
    nolog: {...F, engine: 'llama', logs: [], logs_reset: null},
    // An engine whose exporter has collected no history yet: the cards keep their readings, the spark lines do not.
    nohist: {...F, gpu: {...F.gpu, hist: {}}, experts: {...F.experts, totals: null}, speed: {...F.speed, decode_hist: [], prefill_hist: []}},
    asleep: {...F, engine: null, state: 'offline', label: 'Asleep', model: null, phase: null, queued: 0, speed: null, context: null,
      totals: null, requests: [], queue: {count: 0, holder: null, note: null, rows: []}, slots: [], experts: null,
      logs: [], gpu: {error: 'The gaming PC is asleep.'}, system: {cpu_pct: 3.1, ram_used_mib: 5120, ram_total_mib: 32361, disk_read_mb: 0.4}},
  };
  const storage = await (await page.request.get(base + '/api/storage?window=3600&sections=ai,gpu,pc_gpu,recovery,ai_history')).json();
  storage.collected_at = now();
  const live = {gpu: null, is_active: true, is_recent: true, active_speed: 85.4, active_model: F.model, online: true};
  let mon = F;
  await page.route('**/api/action/**', r => r.abort());
  await page.route('**/api/storage*', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(storage)}));
  await page.route('**/api/ai/live*', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(live)}));
  await page.route('**/api/ai/queue*', r => r.fulfill({contentType: 'application/json', body: JSON.stringify({queue: [], holder: null, count: 0})}));
  await page.route('**/api/ai/monitor*', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(mon)}));

  const open = async (name) => {
    mon = states[name];
    await page.goto(base);
    await page.getByRole('button', {name: 'Local AI', exact: true}).click();
    await page.locator('.page-tabs[aria-label="Local AI sections"]').getByRole('tab', {name: 'Monitor', exact: true}).click();
    await page.waitForSelector('.emon-grid', {timeout: 20000});
    const cards = page.locator('.emon-card');
    const problems = [];
    const must = (cond, msg) => { if (!cond) problems.push(msg); };
    return {problems, cards, must, main: page.locator('.emon-card--main'), gpu: page.locator('.emon-card--gpu'),
      head: () => page.locator('.emon .section-heading').innerText(),
      txt: async (sel) => (await page.locator(sel).first().innerText()).replace(/\n+/g, ' | '),
      tab: async (label) => { await page.locator('.emon-tabs').getByRole('button', {name: label, exact: true}).click(); await page.waitForTimeout(300); }};
  };
  for (const name of Object.keys(states)) {
    const s = await open(name);
    const cards = s.cards; const must = s.must;
    try {
    const n = await cards.count();
    const want = name === 'asleep' ? 4 : 6;
    must(n === want, `${name}: ${n} cards, expected ${want}`);
    const cols = (await page.locator('.emon-grid').evaluate(el => getComputedStyle(el).gridTemplateColumns)).split(' ').length;
    must(cols === 3, `${name}: monitor grid is ${cols} columns at 1280 px, expected 3`);
    const side = (await page.locator('.emon-side .emon-hd>b').allInnerTexts()).join(' ');
    // The side column is GPUs, then the PC, then the model's memory: an MoE model's expert split, or a dense
    // model's weights. An asleep PC reports no model, so that card is absent.
    must(name === 'asleep' ? !/Experts|Weights/.test(side) : side.includes('System') && /Experts|Weights/.test(side), `${name}: side column reads "${side}"`);
    must(await page.locator('.emon .section-heading h2').innerText() === 'Engine monitor', `${name}: panel heading wrong`);
    const headTxt = await s.head();
    if (name === 'asleep') must(headTxt.includes('Asleep'), `${name}: badge is not Asleep: ${headTxt.replace(/\n/g, ' | ')}`);
    else must(headTxt.includes(F.model) && headTxt.includes(F.host) && headTxt.includes('engine 0.5.0'), `${name}: heading is missing model, host or version: ${headTxt.replace(/\n/g, ' | ')}`);

    const gt = await s.txt('.emon-card--gpu');
    if (name === 'asleep') {
      must(gt.includes('asleep') && !gt.includes('VRAM'), `${name}: asleep PC still shows GPU readings: ${gt}`);
      must((await page.locator('.emon-card--logs').innerText()).includes('No engine running.'), `${name}: a log window with no engine is not explained`);
      must((await page.locator('.emon-card--main').innerText()).includes('No requests yet.'), `${name}: a tab with no readings must say so`);
    } else if (name !== 'nohist') {   // the states with no history are checked on their own, below
      must(gt.includes('RTX 5070 Ti') && gt.includes('330 W limit'), `${name}: GPU header wrong: ${gt.split(' | ')[0]}`);
      must(gt.includes('14.7 / 15.9 GiB'), `${name}: VRAM is not GiB with one decimal: ${gt}`);
      must(gt.includes('PCIe 5.0 x16'), `${name}: PCIe link line missing: ${gt}`);
      must((await page.locator('.emon-card--gpu .emon-spark').count()) === 3, `${name}: GPU card traces: ${await page.locator('.emon-card--gpu .emon-spark').count()}`);
      const trace = await page.locator('.emon-card--gpu .emon-spark').first().evaluate(el => {
        const l = el.querySelectorAll('polyline.emon-spark-line'), p = l[0];
        return {lines: l.length, pts: p ? p.points.numberOfItems : 0, len: p ? Number(p.getTotalLength().toFixed(0)) : 0, area: !!el.querySelector('polygon.emon-spark-fill')};
      });
      must(trace.lines === 1 && trace.pts === 60 && trace.len >= 100 && trace.area, `${name}: trace is ${JSON.stringify(trace)}; expected one 60 point trace across the full 100 unit window, with a filled area under it`);
      const hero = await s.txt('.emon-card--speed');
      for (const w of ['Decode', '85.4', 'Prefill', '336.9', 'Prefill · Last request', 'Prompt 80,202 tok · 1.91 s', 'Cache hit 99%', 'Best decode 97.4 tok/s', 'since the engine started'])
        must(hero.includes(w), `${name}: Speed hero missing "${w}": ${hero}`);
      must((await page.locator('.emon-hero .emon-spark').count()) === 2, `${name}: hero traces: ${await page.locator('.emon-hero .emon-spark').count()}`);
      const ttft = await s.txt('.emon-card--speed .emon-totals');
      must(ttft.includes('Time to first byte: median 750 ms · p95 4.8 s') && ttft.includes('48 requests measured'), `${name}: TTFT line wrong: ${ttft}`);
      const sys = await s.txt('.emon-card--system');
      for (const w of ['System', '20 cores', '73%', 'Disk read', '395.3', '31.5 / 31.6 GiB', 'Driver 621.01', 'CUDA 13.5'])
        must(sys.includes(w), `${name}: System card missing "${w}": ${sys}`);
      if (name !== 'weights') {
        const ex = await s.txt('.emon-card--experts');
        for (const w of ['Experts', 'SSD in use', 'VRAM', '36.2%', '57%', '6.8%', '6,059 experts on SSD (10 GiB)', '128 experts', '10,000 experts routed (200/s over 5 s)', '8,400 hits already in VRAM (168/s over 5 s)', '84% served from VRAM'])
          must(ex.includes(w), `${name}: Experts card missing "${w}": ${ex}`);
        must((await page.locator('.emon-card--experts.is-warn').count()) === 1, `${name}: experts served from SSD must mark the card`);
      }
    }
    if (name === 'nolog') {
      must((await page.locator('.emon-card--logs').innerText()).includes('This engine publishes no log.'), `${name}: an engine with no log window must say so`);
      // The engine publishing no log is a gap in one card, not a reason to lose the others.
      for (const sel of ['.emon-card--gpu', '.emon-card--speed', '.emon-card--main', '.emon-card--experts', '.emon-card--system'])
        must((await page.locator(sel).count()) === 1, `${name}: ${sel} disappeared because the engine publishes no log`);
    }
    if (name === 'nohist') {
      const gpu = await s.txt('.emon-card--gpu');
      must(gpu.includes('Load') && gpu.includes('Power') && gpu.includes('Temp'), `${name}: rows disappeared with no history: ${gpu}`);
      must((await page.locator('.emon-card--gpu .emon-spark--empty').count()) === 3, `${name}: a row with no samples must say so: ${gpu}`);
      const sp = await s.txt('.emon-card--speed');
      must(sp.includes('85.4') && sp.includes('336.9') && (await page.locator('.emon-card--speed .emon-spark--empty').count()) === 2, `${name}: rate readings without their traces: ${sp}`);
    }
    if (name === 'weights') {
      const ex = await s.txt('.emon-card--experts');
      must(ex.includes('Weights') && !ex.includes('Experts'), `${name}: a dense model must show where its weights sit, not an expert split: ${ex}`);
      for (const w of ['SSD in use', 'VRAM', '15 GiB', '4 GiB', '10 GiB', '10.0 GiB of weights on SSD'])
        must(ex.includes(w), `${name}: Weights card missing "${w}": ${ex}`);
      must((await page.locator('.emon-card--experts.is-warn').count()) === 1, `${name}: weights spilling to SSD must mark the card`);
      must((await page.locator('.emon-card--logs').innerText()).includes('Engine restarted'), `${name}: a restarted engine must say the log window started again`);
    }
    if (name !== 'asleep' && name !== 'nohist') {
      const main = s.main;
      const tabs = (await main.locator('.emon-tabs button').allInnerTexts()).join(' · ');
      const wantTabs = name === 'multi-slot' ? 'Slots · Context · Requests · Engine queue' : 'Context · Requests · Engine queue';
      must(tabs === wantTabs, `${name}: main card tabs read "${tabs}", expected "${wantTabs}"`);
      const ctx = await s.txt('.emon-ctx');
      // Basalt's Context pane: the window in its own number shape (81.0K / 131K), a meter, the 0-half-full scale,
      // then one column per request (tokens read + tokens written) with a round top and its tick labels.
      must(ctx.includes('81.0K') && ctx.includes('/ 131K') && ctx.includes('62%'), `${name}: context pane: ${ctx}`);
      await page.getByRole('meter', { name: 'Context window used' });
      must((await page.locator('.emon-ctx-scale span').allInnerTexts()).join(' ') === '0 65.5K 131K', `${name}: context scale wrong`);
      const hist = await s.txt('.emon-ctx-hist');
      must(hist.includes('Tokens per request') && hist.includes('Last 12 requests') && hist.includes('Oldest') && hist.includes('Latest'), `${name}: token-per-request chart: ${hist}`);
      must((await page.locator('.emon-ctx-chart .emon-ctx-tk').allInnerTexts()).join(' ') === '10.0K 5.0K 0', `${name}: chart tick labels wrong`);
      must((await page.locator('.emon-ctx-chart rect').count()) === 24, `${name}: ${await page.locator('.emon-ctx-chart rect').count()} chart bars for 12 requests (read + written each)`);
      const tot = await s.txt('.emon-card--main .emon-totals');
      must(tot.includes('48 requests served · 31,660 tokens written · 2,102,575 prompt tokens read in 89.5 s') && tot.includes('decode 6.8 min') && tot.includes('since ') && !tot.includes('cache reused'), `${name}: totals under Context: ${tot}`);
      await s.tab('Requests');
      const req = await s.txt('.emon-card--main');
      // Basalt's request row: time, id, endpoint (shortened), what it wrote, its decode rate and how long it ran.
      // The request still running is listed above the finished ones, from the slot that is working.
      for (const w of ['Time', 'ID', 'Endpoint', 'Output', 'Rate', 'Duration', 'r_0048', 'chat', '554', '62.2', '10.8 s'])
        must(req.includes(w), `${name}: Requests pane missing "${w}": ${req.split(' | ').slice(1, 4).join(' | ')}`);
      // One slot working: its request is listed as Running. More than one: the table says which slot served each one.
      if (name === 'multi-slot') must(req.includes('Slot') && req.includes('s1') && !req.includes('Running'), `${name}: multi-slot requests must name the slot, not a Running row: ${req.split(' | ').slice(1, 3).join(' | ')}`);
      else must(req.includes('Running'), `${name}: a one-slot engine must list the request it is working on: ${req.split(' | ').slice(1, 3).join(' | ')}`);
      must(req.includes('cache reused 2,053,368 (97.7%)'), `${name}: totals under Requests must show the cache reuse: ${req.split(' | ').pop()}`);
      must((await main.locator('.table-scroll').count()) > 0 && (await main.locator('.emon-tbl th').first().evaluate(el => getComputedStyle(el).whiteSpace)) === 'nowrap', `${name}: the request table must scroll sideways in its own box, never squash or wrap its columns`);
      await s.tab('Engine queue');
      must((await main.innerText()).includes('Nothing is waiting for the GPU.'), `${name}: empty queue pane`);
      if (name === 'multi-slot') {
        await s.tab('Slots');
        const sl = await s.txt('.emon-card--main');
        // Basalt's slot row: a running slot prints its rate, what it has written of its budget (220/8,192) and the
        // window in use (81.0k/131k); a slot reading its prompt shows a percentage; an idle one keeps a dimmed row.
        for (const w of ['State', 'Window used', 'decoding', '81.0k/131k', '220/8,192', '84%', 'OpenAI · TTFT 0.6 s', 'Reading the prompt', '50%', 'Idle', '0/131k'])
          must(sl.includes(w), `${name}: Slots pane missing "${w}": ${sl.split(' | ').slice(1, 3).join(' | ')}`);
        const logs = await page.locator('.emon-card--logs').innerText();
        must(logs.includes('3 lines this session'), `${name}: log count wrong: ${logs.split('\n').slice(0, 2).join(' ')}`);
      }
      if (name === 'basalt') {
        const logs = await page.locator('.emon-card--logs').innerText();
        must(logs.includes('2 lines this session') && logs.includes('kv: slot 0 cache evicted') && logs.includes('gpu: request r_0048 finished (stop)'), `${name}: log window: ${logs.replace(/\n/g, ' | ')}`);
        must((await page.locator('.emon-card--logs .is-warn').count()) === 1, `${name}: a warn log line must be marked`);
      }
    }
    } catch (e) { problems.push(name + ': the check threw: ' + String((e && e.message) || e).split('\n')[0]); }
    problems.push(...s.problems);
  }
  // Design review 2026-11-27: the Engine monitor lives on its own Monitor tab only. The other Local AI tabs must
  // not mount it (it filled phone screen 1 and duplicated the RTX 5070 Ti), and only Monitor polls /api/ai/monitor.
  for (const [tab, label] of [['chat', 'Chat & Ask'], ['monitor', 'Monitor'], ['gpus', 'GPUs'], ['history', 'History']]) {
    await page.goto(base);
    await page.getByRole('button', {name: 'Local AI', exact: true}).click();
    await page.locator('.page-tabs[aria-label="Local AI sections"]').getByRole('tab', {name: label, exact: true}).click();
    await page.waitForSelector('#root section', {timeout: 20000});
    await page.waitForTimeout(900);
    const order = await page.evaluate(() => [...document.querySelectorAll('#root section')].map(s => (s.className || '').split(' ')[0]).slice(0, 4));
    if (tab === 'monitor') {
      const grid = await page.locator('.emon-grid').count();
      if (order[0] !== 'emon' || !grid) problems.push(`tab ${tab}: sections read ${order.join(', ')} (grid ${grid}); the Monitor tab must show the Engine monitor`);
      continue;
    }
    if (order.includes('emon')) problems.push(`tab ${tab}: sections read ${order.join(', ')}; the Engine monitor must not mount outside Monitor`);
  }
  // History -> GPUs must show the last reading at once, not pop the panel in above the cards when the next reply
  // lands (Ryan's phone recording, 21 Nov 2026). The next reply is held back 3 s here so only the kept copy can show.
  {
    const tabs = page.locator('.page-tabs[aria-label="Local AI sections"]');
    await tabs.getByRole('tab', {name: 'Monitor', exact: true}).click();
    await page.waitForSelector('.emon-grid', {timeout: 20000});
    await tabs.getByRole('tab', {name: 'History', exact: true}).click();
    await page.waitForTimeout(300);
    await page.unroute('**/api/ai/monitor*');
    await page.route('**/api/ai/monitor*', async r => { await new Promise(res => setTimeout(res, 3000)); await r.fulfill({contentType: 'application/json', body: JSON.stringify(mon)}).catch(() => {}); });
    await tabs.getByRole('tab', {name: 'Monitor', exact: true}).click();
    await page.waitForTimeout(150);
    const first = await page.evaluate(() => (document.querySelector('#root section')?.className || '').split(' ')[0]);
    const grid = await page.locator('.emon-grid').count();
    if (first !== 'emon' || !grid) problems.push(`History -> GPUs: 150 ms after the tap the first section is "${first}" (grid ${grid}); the kept reading must show at once`);
    await page.unroute('**/api/ai/monitor*');
    await page.route('**/api/ai/monitor*', r => r.fulfill({contentType: 'application/json', body: JSON.stringify(mon)}));
  }

  // A phone: one column, nothing wider than its column, and the request table still scrollable.
  await page.setViewportSize({width: 412, height: 800});
  mon = states.basalt;   // the phone check reads the normal payload
  const phoneMonitor = async () => {
    await page.goto(base);
    await page.getByRole('button', {name: 'Local AI', exact: true}).click();
    await page.locator('.page-tabs[aria-label="Local AI sections"]').getByRole('tab', {name: 'Monitor', exact: true}).click();
    await page.waitForSelector('.emon-grid', {timeout: 20000});
  };
  await phoneMonitor();
  // Phones start compact (speeds only) so the Ask box stays near the top; the button opens the rest.
  await page.evaluate(() => { try { localStorage.removeItem('emon-more'); } catch {} });
  await page.reload(); await phoneMonitor();
  if (await page.locator('.emon-card--main').isVisible()) problems.push('phone: detail cards show before Show engine detail');
  if (!(await page.locator('.emon-card--speed').isVisible())) problems.push('phone: the speed card is hidden in compact mode');
  await page.getByRole('button', {name: 'Show engine detail'}).click();
  await page.locator('.emon-card--main .emon-tabs button', {hasText: 'Requests'}).click();
  await page.waitForTimeout(300);
  const phoneCols = (await page.locator('.emon-grid').evaluate(el => getComputedStyle(el).gridTemplateColumns)).split(' ').length;
  if (phoneCols !== 1) problems.push(`phone: monitor grid is ${phoneCols} columns at 412 px, expected 1`);
  // Nothing may make the page itself scroll sideways at 412 px: scrollWidth must stay <= clientWidth.
  const pageFit = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  if (pageFit[0] > pageFit[1]) problems.push(`phone: the page scrolls sideways at 412 px (scrollWidth ${pageFit[0]} > clientWidth ${pageFit[1]})`);
  const overflowing = await page.evaluate(() => [...document.querySelectorAll('.emon-card')].filter(c => c.scrollWidth > c.clientWidth + 2).map(c => c.className.replace('m3-card m3-card--outlined panel ', '')));
  if (overflowing.length) problems.push(`phone: cards overflow their column: ${overflowing.join(', ')}`);
  if (!(await page.locator('.emon-card--main .table-scroll').evaluate(el => el.scrollWidth > el.clientWidth + 2))) problems.push('phone: the request table is not scrollable');
  await page.getByRole('button', {name: 'Show less'}).click();   // back to compact for later runs
  await page.setViewportSize({width: 1280, height: 900});
  await page.waitForTimeout(300);
  if ((await page.locator('.emon-grid').count()) !== 1) problems.push('wide: the monitor grid disappeared');
} finally {
  await browser.close();
}
const all = [...problems, ...errors];
console.log(JSON.stringify({check: 'engine monitor', failures: all.length, problems: all.slice(0, 20)}));
process.exit(all.length ? 1 : 0);
