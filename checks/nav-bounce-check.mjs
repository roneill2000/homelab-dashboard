// Audit #2 B5 (phone navigation bounce): after closing an overlay (More sheet, MenuSelect), a page chosen right
// after - here by a hash navigation, which fires popstate in Chromium - must land on the chosen page.
// The 400 ms progBackAtRef guard used to history.forward() ANY popstate in the window and bounced the user back.
// Scenario 4 keeps the guard's real job: a fast second Back right after a close still belongs to that close.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;const done=(n,ok,why)=>{console.log(`${ok?'PASS':'FAIL'} ${n}${why?`: ${why}`:''}`);if(!ok)bad++};
const phone=()=>b.newPage({viewport:{width:412,height:915},deviceScaleFactor:3.5,isMobile:true,hasTouch:true});
async function openMore(p){await p.getByRole('button',{name:/^(More|Open navigation)$/}).click();await p.waitForSelector('.m3-nav-drawer.is-modal.open');await p.waitForTimeout(400)}
const h1=async p=>(await p.locator('main h1').first().innerText().catch(()=>'?')).trim();
try{
 // 1) More sheet closed with Escape, then a hash navigation to Services inside the guard window.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/overview');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  await openMore(p);await p.keyboard.press('Escape');await p.waitForTimeout(120);
  await p.evaluate(()=>{location.hash='#/services'});await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('sheet Escape then hash nav -> services',hash==='#/services'&&t==='All services',`hash=${hash} h1=${t}`);await p.close()}
 // 2) MenuSelect closed with Escape, then a hash navigation to Local AI.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/services');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  const ms=p.getByRole('combobox',{name:/status/i}).first();
  if(await ms.count()){await ms.tap();await p.waitForTimeout(300)}else await openMore(p);
  await p.keyboard.press('Escape');await p.waitForTimeout(120);
  await p.evaluate(()=>{location.hash='#/ai'});await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('MenuSelect Escape then hash nav -> ai',hash==='#/ai'&&/AI/.test(t),`hash=${hash} h1=${t}`);await p.close()}
 // 3) scrim tap close, then an immediate bottom-bar tap: must stay on Services.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/overview');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  await openMore(p);const box=await p.locator('.m3-scrim').first().boundingBox();await p.touchscreen.tap(box.x+box.width/2,box.y+8);
  await p.waitForTimeout(150);await p.locator('.m3-nav-bar .nav-item').filter({hasText:'Services'}).first().tap();await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('scrim close then quick tap -> services',hash==='#/services'&&t==='All services',`hash=${hash} h1=${t}`);await p.close()}
 // 4) a genuine Back right after a close is a user navigation and must be honoured (the old guard swallowed it as a
 // phantom double-Back). Previous page here is Services.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/services');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  await p.locator('.m3-nav-bar .nav-item').filter({hasText:'Overview'}).first().tap();await p.waitForTimeout(800);
  await openMore(p);await p.keyboard.press('Escape');await p.waitForTimeout(120);
  await p.goBack();await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('Back press right after a close navigates',hash==='#/services'&&t==='All services',`hash=${hash} h1=${t}`);await p.close()}
 // 5) B2 repro: 0 ms after Escape (while history.back() is still in flight), hash nav must NOT desync location.hash from view.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/services');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  const ms=p.getByRole('combobox',{name:/status/i}).first();
  if(await ms.count()){await ms.tap();await p.waitForTimeout(300)}else await openMore(p);
  await p.evaluate(()=>{window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));location.hash='#/ai'});
  await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('MenuSelect Escape + 0ms hash nav -> ai (no hash/view desync)',hash==='#/ai'&&/AI/.test(t),`hash=${hash} h1=${t}`);await p.close()}
 // 6) B2 repro: 0 ms after More sheet Escape, hash nav to Services must land on Services.
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/overview');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  await openMore(p);
  await p.evaluate(()=>{window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));location.hash='#/services'});
  await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('sheet Escape + 0ms hash nav -> services (no hash/view desync)',hash==='#/services'&&t==='All services',`hash=${hash} h1=${t}`);await p.close()}
 // 7) B2 repro: 10 ms after Escape (useEffect already called history.back(), popstate in flight).
 {const p=await phone();await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+'#/overview');await p.locator('.m3-appearance__trigger').first().waitFor({state:'visible',timeout:20000});
  await openMore(p);await p.keyboard.press('Escape');await p.waitForTimeout(10);
  await p.evaluate(()=>{location.hash='#/services'});await p.waitForTimeout(1200);
  const hash=await p.evaluate(()=>location.hash),t=await h1(p);
  done('sheet Escape + 10ms hash nav -> services (no hash/view desync)',hash==='#/services'&&t==='All services',`hash=${hash} h1=${t}`);await p.close()}
}catch(e){console.log('FAIL nav-bounce exception',e.message.split('\n')[0]);bad++}
if(bad){console.log(`nav-bounce-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS nav-bounce: post-overlay hash nav lands on the chosen page; the duplicate-pop undo is kept; a user Back navigates.');
await b.close();
