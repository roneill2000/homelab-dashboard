// Audit #2 B8: ".gpu-memory .vram-hint" was white-space:nowrap + ellipsis, so the VRAM note lost "(reserved
// memory)" at 412 px. It now wraps. The check reads the hint at phone width and requires the full text visible
// (no horizontal overflow inside the element).
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
for(const [name,vp,extra] of [['phone',{width:412,height:915},{deviceScaleFactor:3.5,isMobile:true,hasTouch:true}],['desktop',{width:1440,height:900},{}]]){
 try{
  const p=await b.newPage({viewport:vp,...extra});
  await p.goto(base+'#/ai/gpus',{waitUntil:'domcontentloaded'});
  await p.waitForTimeout(4000);
  const r=await p.evaluate(()=>{const el=document.querySelector('.gpu-memory .vram-hint');if(!el)return null;
   return{sw:el.scrollWidth,cw:el.clientWidth,txt:el.textContent.slice(-30),overflow:getComputedStyle(el).textOverflow,lines:Math.round(el.getBoundingClientRect().height/parseFloat(getComputedStyle(el).lineHeight))}});
  const ok=r&&r.sw<=r.cw+1&&r.txt.includes('(reserved memory)');
  if(!ok)bad++;
  console.log(`${ok?'PASS':'FAIL'} vram-hint ${name}:`,JSON.stringify(r));
  await p.close();
 }catch(e){console.log(`FAIL vram-hint ${name} exception`,String(e.message||e).split('\n')[0]);bad++}
}
if(bad){console.log(`vram-hint-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS vram-hint: the NVML note wraps instead of clipping "(reserved memory)" on phone');
await b.close();
