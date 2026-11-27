// Audit #2 B3: the featured model card's badge/role/facts on primary-container (dark) must clear 4.5:1 in BOTH themes.
// Before fix: dark badge 3.77, role/facts 3.92 (opacity .85/.88 on on-primary-container). The check mocks /api/storage
// with an engine loaded so the card renders, composites foreground alpha onto the card background, and asserts >= 4.5.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
const p=await b.newPage({viewport:{width:1440,height:900}});
async function storageMock(route){
 const now=Date.now()/1000;
 const body={collected_at:now,window:3600,sample_seconds:10,bucket_seconds:60,retention_hours:24,source:'mock',
  ai:{manual_paused:false,game_paused:false,webui:{version:'0.13.3',online:true,last_success_at:now},
   desktop:{online:true,last_success_at:now,models:[{id:'qwen3.8-27b',state:'loaded',context_tokens:262144}]},
   kv:{online:false,last_success_at:now,error:'mock'},ink:{online:false,last_success_at:now,error:'mock'},
   strata:{online:true,last_success_at:now,model:'qwen3.8-flash-next-iq3_xxs',loaded:true,context_tokens:65536},
   coder:{online:false,last_success_at:now,error:'mock'},pc:{online:true,via:'mock',observed_at:now}},
  network:{},gpu:null,pc_gpu:null,activity:[],energy:null,ai_history:[],disks:[]};
 await route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
}
await p.route('**/api/storage**',storageMock);
await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
let bad=0;
try{
 await p.goto(base+'#/ai',{waitUntil:'domcontentloaded'});await p.waitForTimeout(4000);
 if(!(await p.locator('.ai-model.is-featured').count()))throw Error('featured card did not render');
 const r=await p.evaluate(()=>{
  const parse=c=>{const m=c.match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)/);return m?[+m[1],+m[2],+m[3],m[4]===undefined?1:+m[4]]:null};
  const lum=([r,g,bb])=>{const f=v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4};return .2126*f(r)+.7152*f(g)+.0722*f(bb)};
  const bgOf=el=>{let e=el;while(e){const c=parse(getComputedStyle(e).backgroundColor);if(c&&c[3]===1)return c;e=e.parentElement}return [255,255,255,1]};
  const ratio=el=>{const s=getComputedStyle(el),bg=bgOf(el.parentElement||el);let fg=parse(s.color);if(!fg)return null;
   const a=fg[3],over=[0,1,2].map(i=>a*fg[i]+(1-a)*bg[i]);const op=+s.opacity||1;
   const bl=over.map((v,i)=>op*v+(1-op)*bg[i]);const L1=lum(bl),L2=lum(bg);return (Math.max(L1,L2)+.05)/(Math.min(L1,L2)+.05)};
  const out={};
  for(const theme of ['dark','light']){
   document.documentElement.dataset.theme=theme;
   const card=document.querySelector('.ai-model.is-featured');
   out[theme]={badge:ratio(card.querySelector('.ai-featured__badge')),h3:ratio(card.querySelector('h3')),role:ratio(card.querySelector('.ai-role')),facts:ratio(card.querySelector('.ai-facts'))};
  }
  document.documentElement.dataset.theme='dark';
  return out;
 });
 for(const th of ['dark','light'])for(const [k,v] of Object.entries(r[th])){
  const pass=v>=4.5;if(!pass)bad++;
  console.log(`${pass?'PASS':'FAIL'} ${th} ${k}: ${v.toFixed(2)}:1`);
 }
}catch(e){console.log('FAIL featured-contrast exception',String(e.message||e).split('\n')[0]);bad++}
if(bad){console.log(`featured-contrast-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS featured-contrast: featured card text >= 4.5:1 in dark and light');
await b.close();
