// Local AI controls (SPEC 2026-11-19): GPU lease release, gaming-mode pause and the Agents & queue card,
// all against fixtures. Every action POST is captured and answered locally - nothing reaches the broker.
import {chromium} from 'playwright';import {expect} from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
const now=Math.floor(Date.now()/1000);
const posts=[];
const queue={enabled:true,holder:{session:'aaaa-1111',client:'192.168.0.21',state:'done',hold_s:600,idle_s:300},
 queue:[{position:1,session:'bbbb-2222',client:'192.168.0.16',age_s:45}],manual_paused:false,manual_pause_since:null,game_paused:false};
const live={gpu:{latest:null,history:[],error:null},active_speed:null,is_active:false,is_recent:false,active_model:null,online:false,
 manual_paused:false,manual_pause_since:null,game_paused:false};
const agents={ok:true,available:true,observed_at:now,
 queue:{paused:false,service:'active',running:[{id:'20261119-090000-1',name:'Build the dflash2 spec',model:'homelab/basalt-flash',started_at:now-3000}],
  pending:[{id:'20261119-090100-2',name:'Second job',model:'homelab/x'}],
  done:[{id:'20261118-220000-3',name:'Yesterday job',model:'homelab/x',finished_at:now-80000}],failed:[]},
 units:[{unit:'pi-pocket.service',active:'active',sub:'running'},{unit:'paseo.service',active:'active',sub:'running'},{unit:'sync-agent-context.timer',active:'active',sub:'waiting'}],
 recent_changes:[{ts:'2026-11-18 23:06',what:'fixed the timeline filter',where:'LXC 104'},{ts:'2026-11-17 10:00',what:'added the queue release route',where:'LXC 104'}]};
try{
 for(const width of [412,1440]){
  // The fixtures below are mutated through the steps; reset them for every width iteration.
  queue.holder.state='done';queue.manual_paused=false;queue.manual_pause_since=null;queue.game_paused=false;
  const p=await b.newPage({viewport:{width,height:900}});const errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/api/ai/queue',r=>r.fulfill({json:queue}));
  await p.route('**/api/ai/live',r=>r.fulfill({json:live}));
  await p.route('**/api/agents',r=>r.fulfill({json:agents}));
  // Pause AI is gated on the PC being online (audit #2 B7); pin the fixture to an online PC so the control is live.
  await p.route('**/api/storage**',async r=>{try{const res=await fetch(r.request().url(),{cache:'no-store'});const j=await res.json();j.ai={...(j.ai||{}),pc:{online:true},desktop:{online:true,last_success_at:now}};return r.fulfill({json:j})}catch{return r.continue()}});
  // Playwright matches the last-registered route first: the generic aborts come before the specific
  // action routes so the fixtures win, and every other POST still dies on the generic abort.
  await p.route('**/api/action/**',r=>r.abort());await p.route('**/api/qwen',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.route('**/api/action/ai-queue-release',r=>{posts.push(['ai-queue-release',r.request().postData(),r.request().headers()['x-dashboard-action']]);return r.fulfill({json:{ok:true,released:true,now_holder:null}})});
  await p.route('**/api/action/ai-pause',r=>{posts.push(['ai-pause',r.request().postData(),r.request().headers()['x-dashboard-action']]);return r.fulfill({json:{ok:true,paused:true,since:now,unloaded:{llama:'unloaded',kvllama:'unloaded',basalt:'not-loaded',inkbasalt:'not-loaded'}}})});
  await p.route('**/api/action/ai-unload',r=>{posts.push(['ai-unload',r.request().postData(),r.request().headers()['x-dashboard-action']]);return r.fulfill({json:{ok:true,unloaded:{llama:'unloaded',kvllama:'unloaded',basalt:'not-loaded',inkbasalt:'not-loaded',q4basalt:'unloaded'}}})});
  await p.goto(base+'#/ai');
  const card=p.locator('.ai-queue-bar');   // design review 2026-11-27: the compact queue bar, not the old card
  await expect(card).toContainText('pi (agents)');
  await expect(card).toContainText('1 waiting');
  // one compact bar under the loaded model: flex row, not stacked blocks
  expect(await card.evaluate(el => getComputedStyle(el).display)).toBe('flex');
  // 1. Done holder: Release lease, dialog first, no POST until confirmed.
  // posts accumulates across width iterations, so assert against per-iteration baselines.
  const before=posts.length,relBase=posts.filter(x=>x[0]==='ai-queue-release').length,pauseBase=posts.filter(x=>x[0]==='ai-pause').length;
  await p.getByRole('button',{name:'Release lease'}).first().click();
  const dlg=p.getByRole('dialog');
  await expect(dlg).toContainText('Release GPU lease?');
  expect(posts.length).toBe(before);
  await dlg.getByRole('button',{name:'Release lease'}).click();
  await expect(p.locator('.m3-snackbar-region')).toContainText('GPU lease released.');
  await p.waitForTimeout(200);
  expect(posts.filter(x=>x[0]==='ai-queue-release').length).toBe(relBase+1);
  // 2. Working holder: Force release sends {session, force: true}.
  queue.holder.state='working';
  await p.waitForTimeout(5200);
  await p.getByRole('button',{name:'Force release'}).first().click();
  await expect(dlg).toContainText('Force-release active GPU lease?');
  expect(posts.filter(x=>x[0]==='ai-queue-release').length).toBe(relBase+1);
  await dlg.getByRole('button',{name:'Force release'}).click();
  await p.waitForTimeout(200);
  const force=posts.filter(x=>x[0]==='ai-queue-release').at(-1);
  expect(JSON.parse(force[1])).toEqual({session:'aaaa-1111',force:true});
  expect(force[2]).toBe('1');
  // 3. Pause: dialog first, POST {paused:true}, banner appears, button flips to Resume AI.
  const pauseBtn=p.getByRole('button',{name:'Pause AI · Free VRAM'});
  await expect(pauseBtn).toBeVisible();
  await pauseBtn.click();
  const pdlg=p.getByRole('dialog');
  await expect(pdlg).toContainText('Unload models & pause AI?');
  await expect(pdlg).toContainText('Unloads any model in RTX 5070 Ti VRAM');
  await pdlg.getByRole('button',{name:'Pause AI · Free VRAM'}).click();
  await p.waitForTimeout(200);
  expect(posts.filter(x=>x[0]==='ai-pause').length).toBe(pauseBase+1);
  expect(JSON.parse(posts.filter(x=>x[0]==='ai-pause').at(-1)[1])).toEqual({paused:true});
  queue.manual_paused=true;queue.manual_pause_since=now-120;
  const banner=p.locator('.ai-pause-banner.is-manual');
  await p.waitForTimeout(5200); // the next /api/ai/queue poll picks up the new fixture (5 s interval)
  await expect(banner).toContainText('Paused for gaming from the dashboard.');
  await expect(p.getByRole('button',{name:'Resume AI'})).toBeVisible();
  // SPEC 2 styles: the banner is a flex row and the manual state carries the tertiary-container tone.
  const bannerStyle=await banner.evaluate(el=>{
    const ref=document.createElement('div');ref.style.background='var(--md-sys-color-tertiary-container)';
    document.body.appendChild(ref);const tertiary=getComputedStyle(ref).backgroundColor;ref.remove();
    return {display:getComputedStyle(el).display,background:getComputedStyle(el).backgroundColor,tertiary};
  });
  expect(bannerStyle.display).toBe('flex');
  expect(bannerStyle.background).toBe(bannerStyle.tertiary);
  expect(bannerStyle.background).not.toBe('rgba(0, 0, 0, 0)');
  // 3b. Unload all: dialog first, POST /api/action/ai-unload without pausing AI.
  const unloadBase=posts.filter(x=>x[0]==='ai-unload').length;
  const unloadBtn=p.getByRole('button',{name:'Unload all'});
  await expect(unloadBtn).toBeVisible();
  await unloadBtn.click();
  const udlg=p.getByRole('dialog');
  await expect(udlg).toContainText('Unload all AI models?');
  await udlg.getByRole('button',{name:'Unload all'}).click();
  await expect(p.locator('.m3-snackbar-region')).toContainText('All AI engines unloaded');
  await p.waitForTimeout(200);
  expect(posts.filter(x=>x[0]==='ai-unload').length).toBe(unloadBase+1);
  expect(posts.filter(x=>x[0]==='ai-unload').at(-1)[2]).toBe('1');
  // 4. Resume: dialog, POST {paused:false}, banner goes away.
  await p.getByRole('button',{name:'Resume AI'}).click();
  await expect(p.getByRole('dialog')).toContainText('Resume Local AI?');
  await p.getByRole('dialog').getByRole('button',{name:'Resume AI'}).click();
  await p.waitForTimeout(200);
  expect(JSON.parse(posts.filter(x=>x[0]==='ai-pause').at(-1)[1])).toEqual({paused:false});
  queue.manual_paused=false;queue.manual_pause_since=null;
  await p.waitForTimeout(5200);
  await expect(banner).toHaveCount(0);
  // 5. Auto-detected game pause shows the neutral banner instead.
  queue.game_paused=true;
  await p.waitForTimeout(5200);
  await expect(p.locator('.ai-pause-banner')).toContainText('A game is running on the Gaming PC.');
  queue.game_paused=false;
  // 6. Agents & queue card on Operations -> Timeline.
  await p.goto(base+'#/ops/timeline');
  const ag=p.locator('.agents-card');
  await expect(ag).toContainText('Agents & queue');
  await expect(ag).toContainText('Build the dflash2 spec');
  await expect(ag).toContainText('homelab/basalt-flash');
  await expect(ag).toContainText('Second job');
  await expect(ag).toContainText('Yesterday job');
  await expect(ag).toContainText('pi-pocket');
  await expect(ag).toContainText('sync-agent-context (timer)');
  await expect(ag).toContainText('fixed the timeline filter');
  await expect(ag).toContainText('runner active');
  // SPEC 2 styles: a running job's dot takes the primary role colour, queued dots stay surface-variant.
  const dotStyle=await p.evaluate(()=>{
    const resolve=varName=>{const d=document.createElement('div');d.style.background=varName;document.body.appendChild(d);const c=getComputedStyle(d).backgroundColor;d.remove();return c};
    const run=document.querySelector('.agents-job__dot.is-run');
    const queued=document.querySelector('.agents-job__dot:not(.is-run)');
    return {run:run?getComputedStyle(run).backgroundColor:null,queued:queued?getComputedStyle(queued).backgroundColor:null,
            primary:resolve('var(--md-sys-color-primary)'),surface:resolve('var(--md-sys-color-surface-variant)')};
  });
  expect(dotStyle.run).toBe(dotStyle.primary);
  expect(dotStyle.queued).toBe(dotStyle.surface);
  expect(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  // 7. Unavailable degrades to the quiet note.
  await p.route('**/api/agents',r=>r.fulfill({json:{ok:false,available:false}}));
  await p.reload();
  await expect(p.locator('.agents-card')).toContainText('Agent queue status is unavailable.');
  expect(errors).toEqual([]);
  await p.close();
 }
 // Dark + light screenshots at both widths for the report.
 for(const scheme of ['dark','light']){
  const p=await b.newPage({viewport:{width:412,height:900},colorScheme:scheme});
  await p.route('**/api/ai/queue',r=>r.fulfill({json:{...queue,manual_paused:true,manual_pause_since:now-60}}));
  await p.route('**/api/ai/live',r=>r.fulfill({json:live}));
  await p.route('**/api/agents',r=>r.fulfill({json:agents}));
  await p.route('**/api/storage**',async r=>{try{const res=await fetch(r.request().url(),{cache:'no-store'});const j=await res.json();j.ai={...(j.ai||{}),pc:{online:true},desktop:{online:true,last_success_at:now}};return r.fulfill({json:j})}catch{return r.continue()}});
  await p.route('**/api/action/**',r=>r.abort());await p.route('**/api/qwen',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/ai');
  await expect(p.locator('.ai-pause-banner.is-manual')).toBeVisible();
  await p.screenshot({path:`.preview/ai-controls-412-${scheme}.png`,fullPage:true});
  await p.setViewportSize({width:1440,height:900});
  await p.screenshot({path:`.preview/ai-controls-1440-${scheme}.png`,fullPage:true});
  await p.close();
 }
 const rel=posts.filter(x=>x[0]==='ai-queue-release').length,pauses=posts.filter(x=>x[0]==='ai-pause').length;
 if(rel!==4||pauses!==4)throw new Error(`unexpected POST counts: release=${rel} pause=${pauses}`);
 if(!posts.every(x=>x[2]==='1'))throw new Error('a POST missed the X-Dashboard-Action header');
 console.log(`PASS ai controls: release/force-release dialogs gate the POSTs (${rel}), pause/resume dialogs gate the POSTs (${pauses}), pause + game banners, Agents card with jobs/units/changes and the unavailable note; 412/1440px no overflow, no JS errors.`);
}finally{await b.close()}
