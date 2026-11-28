// Regression test for SPEC-ui-audit-followups-20261127 item 1: a failed action closes the dialog, shows the snackbar, and returns focus to the opener.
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
await test('a failed confirm closes the dialog, shows the snackbar, returns focus to the opener',async()=>{
  const p=await open(1440,900,'#/overview');
  await p.waitForTimeout(600);
  const opener=p.getByRole('button',{name:/Pause DNS/i}).first();
  await expect(opener).toBeVisible({timeout:10000});
  await opener.click();
  const confirm=p.getByRole('button',{name:/^Pause DNS \(5 min\)$/});
  await expect(confirm).toBeVisible({timeout:8000});
  await confirm.click();
  await expect(p.getByRole('dialog')).toHaveCount(0,{timeout:8000});
  await expect(p.locator('.m3-snackbar')).toBeVisible({timeout:8000});
  const inInert=await p.evaluate(()=>{const el=document.querySelector('.m3-snackbar');return !!(el&&(el.closest('[inert]')||el.closest('[aria-hidden="true"]')))});
  expect(inInert).toBe(false);
  const rootInert=await p.evaluate(()=>document.getElementById('root').inert);
  expect(rootInert).toBe(false);
  const focused=await p.evaluate(()=>(document.activeElement?.textContent||'').trim().slice(0,40));
  expect(focused.toLowerCase()).toContain('pause dns');
  await p.close()});

await test('a failed snooze choice closes the dialog and keeps the snackbar',async()=>{
  const setup=async p=>{
   await p.route('**/api/maintenance',r=>r.request().method()==='GET'?r.fulfill({contentType:'application/json',body:JSON.stringify({active:false,until:null,now:Math.floor(Date.now()/1000)})}):r.continue());
   await p.route('**/api/action/maintenance',r=>r.request().method()==='POST'?r.abort():r.continue());
  };
  const p=await open(1440,900,'#/overview',setup);
  await p.waitForTimeout(600);
  const opener=p.getByRole('button',{name:'Snooze alerts'}).first();
  await expect(opener).toBeVisible({timeout:10000});
  await opener.click();
  const choice=p.getByRole('button',{name:'30 min'});
  await expect(choice).toBeVisible({timeout:8000});
  await choice.click();
  await expect(p.getByRole('dialog')).toHaveCount(0,{timeout:8000});
  await expect(p.locator('.m3-snackbar')).toBeVisible({timeout:8000});
  const focused=await p.evaluate(()=>(document.activeElement?.textContent||'').trim().slice(0,40));
  expect(focused.toLowerCase()).toContain('snooze alerts');
  await p.close()});
}finally{await b.close()}
if(failures){console.log(`${failures} FAILED`);process.exit(1)}console.log('PASS: audit follow-ups');
