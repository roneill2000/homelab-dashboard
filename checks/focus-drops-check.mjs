// Audit #3 B5: five controls that previously dropped focus to document.body (including inside open modal dialogs).
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
const check=(name,ok,why)=>{console.log(`${ok?'PASS':'FAIL'} ${name}${why?`: ${why}`:''}`);if(!ok)bad++};
const activeInfo=p=>p.evaluate(()=>{const a=document.activeElement;return{tag:a?.tagName||null,cls:a?.className||'',aria:a?.getAttribute?.('aria-label')||'',inDialog:!!a?.closest?.('.m3-dialog')}});
try{
 // 1) Chart modal Zoom out & Reset zoom must keep focus inside open .m3-dialog (not body).
 {const p=await b.newPage({viewport:{width:1440,height:900}});
  await p.goto(base+'#/storage',{waitUntil:'domcontentloaded'});
  await p.locator('.chart__expand').first().waitFor({state:'visible',timeout:20000});
  await p.locator('.chart__expand').first().click();
  await p.waitForSelector('.m3-dialog .chart--dialog');
  await p.locator('.m3-dialog button[aria-label="Zoom in"]').click();
  await p.locator('.m3-dialog button[aria-label="Zoom out"]').click();
  const a1=await activeInfo(p);
  check('Chart modal Zoom out keeps focus in dialog',a1.tag!=='BODY'&&a1.inDialog,JSON.stringify(a1));
  await p.locator('.m3-dialog button:has-text("Fit to data")').click();
  await p.locator('.m3-dialog button[aria-label="Reset zoom"]').click();
  const a2=await activeInfo(p);
  check('Chart modal Reset zoom keeps focus in dialog',a2.tag!=='BODY'&&a2.inDialog,JSON.stringify(a2));
  await p.close();}
 // 2) Hosts empty search Clear search focuses filter input.
 {const p=await b.newPage({viewport:{width:1440,height:900}});
  await p.goto(base+'#/fleet',{waitUntil:'domcontentloaded'});
  const inp=p.locator('input[aria-label="Filter hosts and containers"]');
  await inp.waitFor({state:'visible',timeout:20000});
  await inp.fill('zzzznohostmatch');
  await p.locator('.fleet-table .empty button:has-text("Clear search")').click();
  await p.waitForTimeout(50);
  const a=await activeInfo(p);
  check('Hosts Clear search focuses filter input',a.aria==='Filter hosts and containers',JSON.stringify(a));
  await p.close();}
 // 3) Media TextField Clear focuses input & dl-nomatch Clear filters focuses .dl-filters.
 {const p=await b.newPage({viewport:{width:1440,height:900}});
  await p.route('**/api/downloads/search**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify({q:'ubuntu',kind:'torrent',results:[
   {id:'1',title:'Ubuntu.24.04.1080p.WEB-DL',size:1e9,seeders:10,indexer:'Mock'},
   {id:'2',title:'Ubuntu.24.04.2160p.4K.DV.WEB-DL',size:2e9,seeders:5,indexer:'Mock'}
  ]})}));
  await p.goto(base+'#/media',{waitUntil:'domcontentloaded'});
  const inp=p.locator('input[aria-label="Search indexers, or paste a download link"]');
  await inp.waitFor({state:'visible',timeout:20000});
  await inp.fill('ubuntu');
  await p.locator('.m3-field__clear').click();
  const a1=await activeInfo(p);
  check('Media TextField Clear focuses search input',a1.aria==='Search indexers, or paste a download link',JSON.stringify(a1));
  await inp.fill('ubuntu');
  await p.locator('.dl-form button[type="submit"]').click();
  await p.locator('.dl-filter:has-text("1080p")').click();
  await p.locator('.dl-filter:has-text("DV")').click();
  await p.locator('.dl-nomatch button:has-text("Clear filters")').click();
  await p.waitForTimeout(50);
  const inFilters=await p.evaluate(()=>!!document.activeElement?.closest?.('.dl-filters'));
  const a2=await activeInfo(p);
  check('Media dl-nomatch Clear filters focuses .dl-filters',a2.tag!=='BODY'&&inFilters,JSON.stringify(a2));
  await p.close();}
 // 4) Network Hide WAN address returns focus to .copy-ip.
 {const p=await b.newPage({viewport:{width:1440,height:900}});
  await p.goto(base+'#/network',{waitUntil:'domcontentloaded'});
  await p.locator('.copy-ip').waitFor({state:'visible',timeout:20000});
  await p.locator('.copy-ip').click();
  await p.locator('button.wan-hide').click();
  await p.waitForTimeout(50);
  const a=await activeInfo(p);
  check('Network Hide WAN returns focus to .copy-ip',a.cls.includes('copy-ip'),JSON.stringify(a));
  await p.close();}
 // 5) Ops -> Logs FineMark Save mark stays focused (aria-disabled, not disabled) while POST is in flight.
 {const p=await b.newPage({viewport:{width:1440,height:900}});
  await p.route('**/api/storage**',async r=>{
   const res=await r.fetch();const j=await res.json();const now=Date.now()/1000;
   j.activity={...(j.activity||{}),nightly:{status:'complete',completed_at:now-3600,evidence:{distinct_groups:1,matched_entries:2,files_scanned:3,window_start:now-7200,window_end:now,groups:[{id:'g1',host:'pve',level:'err',count:2,message:'mock warn',first_at:now-3600,last_at:now-60,current_service_state:{state:'running'}}]},findings:[]}};
   await r.fulfill({contentType:'application/json',body:JSON.stringify(j)});
  });
  await p.route('**/api/action/nightly-fine**',async r=>{await new Promise(res=>setTimeout(res,400));await r.fulfill({status:405,contentType:'application/json',body:JSON.stringify({error:'disabled in preview'})})});
  await p.goto(base+'#/ops/logs',{waitUntil:'domcontentloaded'});
  // Collapsed by default (no act findings in this fixture): expand the one-row head first.
  await p.locator('.nightly-head').waitFor({state:'visible',timeout:20000});
  if ((await p.locator('.nightly-head').getAttribute('aria-expanded')) !== 'true') await p.locator('.nightly-head').click();
  await p.locator('button:has-text("This is fine")').first().click();
  await p.locator('button:has-text("Save mark")').first().click();
  await p.waitForTimeout(50);
  const a=await activeInfo(p);
  check('Ops Logs FineMark Save mark keeps focus in-flight',a.tag==='BUTTON',JSON.stringify(a));
  await p.close();}
}catch(e){console.log('FAIL focus-drops exception',String(e.message||e).split('\n')[0]);bad++}
await b.close();
if(bad){console.log(`focus-drops-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS focus-drops: all 5 controls retain focus');
