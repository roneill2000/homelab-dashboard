// Audit #2 B4 & Audit #3 B4: Operations -> Timeline must have < 0.02 CLS on desktop & phone across cold load,
// Logs -> Timeline tab switch, and available:false /api/agents responses.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
const obsInit=()=>{window.__e=[];try{new PerformanceObserver(l=>{for(const e of l.getEntries())if(!e.hadRecentInput)window.__e.push([e.value,e.startTime,(e.sources||[]).map(s=>(s.node?.tagName||'')+'.'+(s.node?.className||''))])}).observe({type:'layout-shift',buffered:true})}catch{}};
async function measureCls(name,vp,extra,fn){
 try{
  const p=await b.newPage({viewport:vp,...extra});
  await p.addInitScript(obsInit);
  const {cls,srcs}=await fn(p);
  const ok=cls<0.02;if(!ok)bad++;
  console.log(`${ok?'PASS':'FAIL'} ${name}: CLS ${cls.toFixed(4)} ${ok?'':JSON.stringify(srcs)}`);
  await p.close();
 }catch(e){console.log(`FAIL ${name} exception`,String(e.message||e).split('\n')[0]);bad++}
}
const D=['desktop',{width:1440,height:900},{}];
const P=['phone',{width:412,height:915},{deviceScaleFactor:3.5,isMobile:true,hasTouch:true}];

// 1) Delayed /api/agents (1500ms) on cold #/ops/timeline (Desktop & Phone)
for(const [nm,vp,ex] of [D,P]){
 await measureCls(`cold delayed agents (${nm})`,vp,ex,async p=>{
  await p.route('**/api/agents**',async r=>{await new Promise(res=>setTimeout(res,1500));await r.continue()});
  await p.goto(base+'#/ops/timeline',{waitUntil:'domcontentloaded'});
  await p.waitForTimeout(4000);
  const entries=await p.evaluate(()=>window.__e);
  const f=entries.filter(e=>e[1]>=1000);return {cls:f.reduce((s,e)=>s+e[0],0),srcs:f.map(e=>e[2])};
 });
}
// 2) Phone Logs -> Timeline tab switch (with /api/agents delayed 600ms)
await measureCls('phone Logs -> Timeline',P[1],P[2],async p=>{
 await p.route('**/api/agents**',async r=>{await new Promise(res=>setTimeout(res,600));await r.continue()});
 await p.goto(base+'#/ops/logs',{waitUntil:'domcontentloaded'});
 await p.waitForSelector('.page-tabs');await p.waitForTimeout(800);
 await p.evaluate(()=>{window.__t0=performance.now();window.__e=[]});
 await p.locator('.page-tabs button:has-text("Timeline")').click();
 await p.waitForTimeout(2500);
 const entries=await p.evaluate(()=>window.__e);
 return {cls:entries.reduce((s,e)=>s+e[0],0),srcs:entries.map(e=>e[2])};
});
// 3) /api/agents available: false (Desktop & Phone, delayed 1500ms)
for(const [nm,vp,ex] of [D,P]){
 await measureCls(`agents available:false (${nm})`,vp,ex,async p=>{
  await p.route('**/api/agents**',async r=>{await new Promise(res=>setTimeout(res,1500));await r.fulfill({contentType:'application/json',body:JSON.stringify({available:false})})});
  await p.goto(base+'#/ops/timeline',{waitUntil:'domcontentloaded'});
  await p.waitForTimeout(4000);
  const entries=await p.evaluate(()=>window.__e);
  const f=entries.filter(e=>e[1]>=1000);return {cls:f.reduce((s,e)=>s+e[0],0),srcs:f.map(e=>e[2])};
 });
}
if(bad){console.log(`timeline-cls-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS timeline-cls: all Timeline scenarios < 0.02 CLS');
await b.close();
