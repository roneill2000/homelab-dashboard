// Audit #2 B6: on Services, pinning/unpinning the last (or only) card in a .service-list group dropped focus to
// body: the card pool stopped at the inner list (no `next`) and the fallback heading selector had no real target
// (serviceDirectory was a bare Fragment). Now the pool is the whole .service-groups grid and the fallback targets
// .service-directory .section-heading h2. This check pins a singleton-group card, then unpins it from the Pinned
// group, and requires focus to land on another card's pin button or the Services heading - never body.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
for(const [name,vp,extra] of [['desktop',{width:1440,height:900},{}],['phone',{width:412,height:915},{deviceScaleFactor:3.5,isMobile:true,hasTouch:true}]]){
 try{
  const p=await b.newPage({viewport:vp,...extra});
  await p.goto(base+'#/services',{waitUntil:'domcontentloaded'});
  await p.waitForTimeout(3500);
  // Make the repro deterministic: filter the directory down to one service, so that card is the only member of its
  // group - the exact B6 situation (FileBrowser / Pi Pocket in the audit). The name must come from the h3's own text
  // nodes: a service that is down carries its icon and status badge inside the same h3 ("MinecraftUnreachable"), and
  // searching for that string matches nothing (30 Nov 2026: a deliberately stopped Minecraft broke this setup). Cards
  // are tried from the end until one isolates cleanly, so the repro does not depend on the live states.
  const cards=await p.evaluate(()=>[...document.querySelectorAll('.service-groups .service-card')].map(c=>({
    name:[...(c.querySelector('h3')?.childNodes||[])].filter(n=>n.nodeType===3).map(n=>n.textContent).join('').trim()})).filter(c=>c.name));
  if(!cards.length)throw new Error('no service card found');
  let name=null,ok1=false;
  for(const cand of [...cards].reverse()){
    await p.fill('.inline-search input',cand.name);
    await p.waitForTimeout(400);
    ok1=await p.evaluate(()=>{const c=document.querySelector('.service-groups .service-card');const b=c?.querySelector('.pin-button');if(!b||c.closest('.service-list')?.querySelectorAll('.service-card').length!==1)return false;b.focus();return true});
    if(ok1){name=cand.name;break}
  }
  if(!ok1)throw new Error(`filter repro failed: none of ${cards.length} cards isolated with the search box`);
  const probes=['pin singleton','unpin from Pinned'];
  for(const label of probes){
   const info=await p.evaluate(()=>{
    const card=[...document.querySelectorAll('.service-groups .service-card')].find(c=>{const l=c.closest('.service-list');return l&&l.querySelectorAll('.service-card').length===1});
    const btn=card?.querySelector('.pin-button');if(!btn)return null;
    btn.focus();return{label:btn.getAttribute('aria-label'),id:card.dataset.id}});
   if(!info)throw new Error(`${label}: no singleton card to probe`);
   await p.click(`.service-card[data-id="${info.id}"] .pin-button`);
   await p.waitForTimeout(500);
   const act=await p.evaluate(()=>{const a=document.activeElement;return a?(a.tagName+'|'+(a.getAttribute('aria-label')||a.className||'')):'BODY(null)'});
   const ok=act!=='BODY(null)'&&!act.startsWith('BODY|')&&(act.includes('pin-button')||act.includes('section-heading')||act.startsWith('H2|')||act.startsWith('H1|'));
   if(!ok)bad++;
   console.log(`${ok?'PASS':'FAIL'} services pin focus ${name} ${info.label}: activeElement ${act}`);
  }
  await p.close();
 }catch(e){console.log(`FAIL services pin focus ${name} exception`,String(e.message||e).split('\n')[0]);bad++}
}
if(bad){console.log(`services-pin-focus-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS services-pin-focus: last-card pin/unpin keeps focus (next card or Services heading)');
await b.close();
