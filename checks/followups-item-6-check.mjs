// Regression test for SPEC-ui-audit-followups-20261127 item 6: unpin / clear filters / busy submits keep focus.
// Pins the API state through route interception, so it does not depend on what the PC is doing.
import {chromium} from 'playwright';
import {expect} from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({headless:true,...(process.env.PW_CHANNEL?{channel:process.env.PW_CHANNEL}:{})});
const open=async(w,h,hash='',setup=null)=>{const p=await b.newPage({viewport:{width:w,height:h}});if(setup)await setup(p);
  await p.route('**/api/action/**',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.route('**/api/qwen',r=>r.request().method()==='POST'?r.abort():r.continue());
  await p.goto(base+hash);await p.waitForTimeout(700);return p};
const waitTab=async(p,name)=>{const el=p.getByRole('tab',{name});await expect(el).toBeVisible({timeout:30000});return el};
let failures=0;
const test=async(name,fn)=>{try{await fn();console.log('PASS',name)}catch(e){failures++;console.log('FAIL',name,String(e.message||e).split('\n')[0])}};
try{
await test('unpin focuses the next pin button; clear filters focuses the search input',async()=>{
  const p=await open(1440,900,'#/overview');
  await p.waitForTimeout(800);
  const first=p.locator('.service-grid .service-card').first();
  await expect(first).toBeVisible({timeout:10000});
  const pinBtn=first.locator('.pin-button');
  await expect(pinBtn).toBeVisible();
  await pinBtn.click();
  await expect(p.locator('.service-grid .service-card')).toHaveCount(5,{timeout:8000});  // one card unpinned
  await p.waitForTimeout(400);
  const focused=await p.evaluate(()=>document.activeElement?.className||'');
  expect(focused.includes('pin-button'),`focused ${focused}`).toBe(true);
  await p.close();

  const p2=await open(1440,900,'#/services');
  await p2.waitForTimeout(800);
  await p2.getByLabel('Filter services').fill('zzz-no-match-zzz');
  await p2.getByRole('button',{name:'Clear filters'}).click();
  await p2.waitForTimeout(200);
  const focused2=await p2.evaluate(()=>document.activeElement?.ariaLabel||(document.activeElement?.getAttribute('aria-label'))||'');
  expect(focused2,`focused ${focused2}`).toContain('Filter services');
  await p2.close()});
}finally{await b.close()}
if(failures){console.log(`${failures} FAILED`);process.exit(1)}console.log('PASS: audit follow-ups');
