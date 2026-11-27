// Regression test for SPEC-ui-audit-followups-20261127 item 5: phone touch targets are at least 48px tall.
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
await test('phone (412px) targets are at least 48px tall',async()=>{
  const p=await open(412,915,'#/fleet/updates');
  await p.waitForTimeout(600);
  const link=p.locator('.update-detail__link').first();
  await expect(link).toBeVisible({timeout:10000});
  const linkH=await link.evaluate(el=>getComputedStyle(el).minHeight);
  expect(parseFloat(linkH)>=48,`update-detail__link min-height ${linkH}`).toBe(true);
  const sum=p.locator('summary.update-group__title').first();
  await expect(sum).toBeVisible({timeout:10000});
  const sumH=await sum.evaluate(el=>getComputedStyle(el).minHeight);
  expect(parseFloat(sumH)>=48,`update-group__title min-height ${sumH}`).toBe(true);
  await p.close();
  const p2=await open(412,915,'#/storage');
  await p2.waitForTimeout(600);
  const inline=p2.locator('.text-button.inline').first();
  await expect(inline).toBeVisible({timeout:10000});
  const hit=await inline.evaluate(el=>parseFloat(getComputedStyle(el,'::after').height));
  expect(hit>=48,`inline hit area ${hit}px`).toBe(true);
  await p2.close()});
}finally{await b.close()}
if(failures){console.log(`${failures} FAILED`);process.exit(1)}console.log('PASS: audit follow-ups');
