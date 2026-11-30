// Audit #2 B7: with the gaming PC asleep, Engine monitor kept an empty ~320 px side column (no gpu/system/experts
// data) and "Pause AI · Free VRAM" stayed enabled next to Wake PC. Now .emon-grid--no-side collapses the grid to
// hero/main/logs and the pause button is disabled while the PC is offline (unless AI is already paused).
// Mocks: /api/storage with ai.pc.online:false + every ai source stamped stale; /api/ai/monitor offline, no gpu/system.
// Design review 2026-11-27: the Engine monitor is the Monitor tab; Pause AI sits on Chat & Ask, so both are visited.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
const ok=c=>{console.log(c?'PASS':'FAIL');if(!c)bad++};
const p=await b.newPage({viewport:{width:1440,height:900}});
await p.route('**/api/storage*',async req=>{
 try{const r=await req.resume();const j=await r.json();
  const ai=j.ai||{};ai.pc={online:false,...(ai.pc||{})};
  for(const k of['desktop','webui','kv','ink','flash'])if(ai[k])ai[k]={...ai[k],online:false,last_success_at:1};
  j.ai=ai;await req.fulfill({status:200,body:JSON.stringify(j),headers:{'content-type':'application/json'}});
 }catch{await req.fulfill({status:500,body:'{}'})}});
await p.route('**/api/ai/monitor*',req=>req.fulfill({status:200,body:JSON.stringify({state:'offline',gpu:null,system:null,speed:null,model:null,updated:Math.floor(Date.now()/1000)}),headers:{'content-type':'application/json'}}));
await p.goto(base+'#/ai/monitor',{waitUntil:'domcontentloaded'});
await p.waitForTimeout(5000);
const side=await p.evaluate(()=>{
 const g=document.querySelector('.emon-grid');if(!g)return{grid:false};
 return{grid:true,noSide:g.classList.contains('emon-grid--no-side'),side:!!g.querySelector('.emon-side'),
  cols:getComputedStyle(g).gridTemplateColumns.split(' ').length};});
await p.goto(base+'#/ai',{waitUntil:'domcontentloaded'});
await p.waitForTimeout(3000);
Object.assign(side,await p.evaluate(()=>({pause:document.querySelector('.ai-pause-toggle')?.disabled===true,pauseTxt:document.querySelector('.ai-pause-toggle')?.textContent||''})));
console.log('asleep mock:',JSON.stringify(side));
console.log('asleep grid collapsed:');ok(side.grid&&side.noSide&&!side.side&&side.cols===2);
console.log('asleep Pause AI disabled:');ok(side.pause&&side.pauseTxt.includes('Pause AI'));
await p.close();
// Sanity pass against the real preview feed: the DOM must match what the feed says (side column iff the monitor
// has gpu/system data; pause disabled iff the PC is offline and AI is not already paused - sourceFresh logic).
const mon=await (await fetch(base.replace(/\/$/,'')+'/api/ai/monitor')).json();
const st=await (await fetch(base.replace(/\/$/,'')+'/api/storage')).json().catch(()=>({}));
const q2=await (await fetch(base.replace(/\/$/,'')+'/api/ai/queue')).json().catch(()=>({}));
const isFresh=s=>s?.online===true&&(!('last_success_at'in s)||(s.last_success_at&&Date.now()/1000-s.last_success_at<45))&&!s.error;
const a=st.ai||{};const realOnline=a.pc?.online===true||['desktop','kv','ink','flash'].some(k=>isFresh(a[k]));   // same rule as PcPowerControl: online or an explicit offline reading
const realPaused=q2?.manual_paused===true;const expectSide=!!(mon.gpu||mon.system);
const q=await b.newPage({viewport:{width:1440,height:900}});
await q.goto(base+'#/ai/monitor',{waitUntil:'domcontentloaded'});
await q.waitForTimeout(4000);
const norm=await q.evaluate(()=>{const g=document.querySelector('.emon-grid');
 return{side:!!g?.querySelector('.emon-side'),noSide:g?.classList.contains('emon-grid--no-side')}});
await q.goto(base+'#/ai',{waitUntil:'domcontentloaded'});
await q.waitForTimeout(3000);
norm.pause=await q.evaluate(()=>document.querySelector('.ai-pause-toggle')?.disabled===true);
console.log('normal feed:',JSON.stringify(norm),'expected side',expectSide,'pause-disabled',!realOnline&&!realPaused);
console.log('normal consistent with feed:');ok(norm.side===expectSide&&norm.noSide===!expectSide&&norm.pause===(!realOnline&&!realPaused));
if(bad){console.log(`ai-asleep-check: ${bad} failure(s)`);await b.close();process.exit(1)}
console.log('PASS ai-asleep: emon grid collapses without side data, Pause AI disabled while the PC is offline');
await b.close();
