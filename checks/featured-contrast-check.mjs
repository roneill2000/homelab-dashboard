// Audit #2 B3 & Audit #3 B1: .ai-model.is-featured and .ov-hero--calm must clear 4.5:1 across all 9 colour presets in dark & light.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
const p=await b.newPage({viewport:{width:1440,height:900}});
const PRESETS=['Pine','Ocean','Indigo','Violet','Rose','Ember','Amber','Sage','Slate'];
async function storageMock(route){
 const now=Date.now()/1000;
 const body={collected_at:now,window:3600,sample_seconds:10,bucket_seconds:60,retention_hours:24,source:'mock',
  ai:{manual_paused:false,game_paused:false,webui:{version:'0.13.3',online:true,last_success_at:now},
   desktop:{online:true,last_success_at:now,models:[{id:'qwen3.8-27b',state:'loaded',context_tokens:262144}]},
   kv:{online:false,last_success_at:now,error:'mock'},ink:{online:true,last_success_at:now,loaded:true,model:'inkling-2-mini',context_tokens:65536},
   flash:{online:true,last_success_at:now,loaded:true,model:'qwen3.8-flash-smart-basalt',context_tokens:131072},
   pc:{online:true,via:'mock',observed_at:now}},
  network:{dns:{enabled:true,ads_percentage:2.2,blocked_queries:42,total_queries:1900}},
  gpu:null,pc_gpu:null,activity:{recovery:{ok:true,age_hours:2}},energy:null,ai_history:[],disks:[]};
 await route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
}
async function telemetryMock(route){
 const now=Date.now()/1000;
 const body={collected_at:now,updated_at:now,online_count:21,total_count:21,devices_online:15,errors_24h:0,
  services:[{name:'Proxmox',online:true}],dns:{enabled:true,ads_percentage:2.2,blocked_queries:42,total_queries:1900}};
 await route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
}
async function fleetMock(route){
 const now=Date.now()/1000;
 await route.fulfill({contentType:'application/json',body:JSON.stringify({collected_at:now,cloud_backup:{ok:true,last_ok_at:now},hosts:[]})});
}
await p.route('**/api/storage**',storageMock);
await p.route('**/api/telemetry**',telemetryMock);
await p.route('**/api/fleet**',fleetMock);
await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
let bad=0;
const setTheme=async want=>{
 const cur=await p.evaluate(()=>document.documentElement.dataset.theme||'dark');
 if(cur!==want){await p.locator('.m3-appearance__trigger').first().click();await p.locator(`.m3-appearance__option[role="menuitemradio"]:has-text("${want==='dark'?'Dark':'Light'}")`).first().click();await p.waitForTimeout(40);}
};
const measure=async selMap=>p.evaluate(m=>{
 const parse=c=>{
  const srgb=c.match(/color\(srgb\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)(?:\s*\/\s*([\d.eE+-]+))?\)/);
  if(srgb)return [+srgb[1]*255,+srgb[2]*255,+srgb[3]*255,srgb[4]===undefined?1:+srgb[4]];
  const x=c.match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)/);
  return x?[+x[1],+x[2],+x[3],x[4]===undefined?1:+x[4]]:null;
 };
 const lum=([r,g,bb])=>{const f=v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4};return .2126*f(r)+.7152*f(g)+.0722*f(bb)};
 const bgOf=el=>{const st=[];let e=el;while(e){st.push(getComputedStyle(e).backgroundColor);e=e.parentElement}
  let rgb=[255,255,255];for(let i=st.length-1;i>=0;i--){const c=parse(st[i]);if(c&&c[3]>0)rgb=[0,1,2].map(k=>c[3]*c[k]+(1-c[3])*rgb[k]);}return rgb};
 const ratio=el=>{if(!el)return null;const s=getComputedStyle(el),bg=bgOf(el);let fg=parse(s.color);if(!fg)return null;
  const a=fg[3],over=[0,1,2].map(i=>a*fg[i]+(1-a)*bg[i]);const op=+s.opacity||1;
  const bl=over.map((v,i)=>op*v+(1-op)*bg[i]);const L1=lum(bl),L2=lum(bg);return (Math.max(L1,L2)+.05)/(Math.min(L1,L2)+.05)};
 const out={};for(const [k,sel] of Object.entries(m))out[k]=ratio(document.querySelector(sel));return out;
},selMap);
const summary={};
try{
 for(const preset of PRESETS){
  summary[preset]={};
  await setTheme('dark');
  await p.goto(base+'#/overview',{waitUntil:'domcontentloaded'});await p.waitForSelector('.ov-hero--calm');
  await p.locator('.m3-appearance__trigger').first().click();await p.locator('.m3-appearance__option--link').first().click();
  await p.locator(`.colour-grid [role="radio"]:has-text("${preset}")`).first().click();
  await p.locator('.m3-dialog button:has-text("Done")').click();
  for(const th of ['dark','light']){
   await setTheme(th);
   const calm=await measure({
    title:'.ov-hero--calm .ov-hero__title',sub:'.ov-hero--calm .ov-hero__sub',
    label:'.ov-hero--calm .summary-stat .ov-strip__label',val:'.ov-hero--calm .summary-stat strong',
    ctx:'.ov-hero--calm .summary-stat .ov-strip__context'
   });
   summary[preset][`calm_${th}`]=calm;
   for(const [k,v] of Object.entries(calm)){if(v===null||v<4.5){bad++;console.log(`FAIL ${preset} ${th} calm.${k}: ${v?.toFixed(2)}`);}}
  }
  await setTheme('dark');
  await p.goto(base+'#/ai',{waitUntil:'domcontentloaded'});await p.waitForSelector('.ai-model.is-featured');
  for(const th of ['dark','light']){
   await setTheme(th);
   const feat=await measure({
    badge:'.ai-model.is-featured .ai-featured__badge',h3:'.ai-model.is-featured h3',
    role:'.ai-model.is-featured .ai-role',facts:'.ai-model.is-featured .ai-facts'
   });
   summary[preset][`feat_${th}`]=feat;
   for(const [k,v] of Object.entries(feat)){if(v===null||v<4.5){bad++;console.log(`FAIL ${preset} ${th} feat.${k}: ${v?.toFixed(2)}`);}}
  }
  await setTheme('dark');
 }
 console.log('SUMMARY',JSON.stringify(summary));
}catch(e){console.log('FAIL featured-contrast exception',String(e.message||e).split('\n')[0]);bad++}
await b.close();
if(bad){console.log(`featured-contrast-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS featured-contrast: all 9 presets >= 4.5:1 on calm Overview and featured Local AI in dark and light');
