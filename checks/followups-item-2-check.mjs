// Regression test for SPEC-ui-audit-followups-20261127 item 2: a first-visit sub-tab click focuses the selected tab after the skeleton.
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
await test('the first-visit tab click focuses the selected tab after the skeleton',async()=>{
  const setup=async p=>{
   await p.route('**/api/storage*',async r=>{await new Promise(res=>setTimeout(res,1800));await r.continue()});
  };
  const p=await open(1440,900,'#/ai',setup);
  const gpus=await waitTab(p,/GPUs/);
  await gpus.click();
  await p.waitForTimeout(200);
  await expect(p.locator('.page-tabs [aria-selected="true"]')).toHaveCount(1,{timeout:30000});
  const focused=await p.evaluate(()=>(document.activeElement?.textContent||'').replace(/\s+/g,' ').trim().slice(0,40));
  expect(focused.toLowerCase()).toContain('gpus');
  await p.close()});
}finally{await b.close()}
if(failures){console.log(`${failures} FAILED`);process.exit(1)}console.log('PASS: audit follow-ups');
