// Regression test for SPEC-ui-audit-followups-20261127 item 3: the Recorded benchmarks card and AskQwen pcOff key on the pc device signal.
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
await test('Recorded benchmarks stay hidden while the PC is online (desktop down, engine up)',async()=>{
  const now=Math.floor(Date.now()/1000);
  const up={collected_at:now,ai:{pc:{online:true},desktop:{online:false,last_success_at:now-60},strata:{online:true,last_success_at:now},coder:{online:false,last_success_at:now-60},kv:{online:false,last_success_at:now-60},ink:{online:true,last_success_at:now},webui:{online:false},manual_paused:false,game_paused:false},recovery:{updated_at:now}};
  const p=await open(1440,900,'#/ai',async p=>{
   await p.route('**/api/storage**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify(up)}))});
  await p.waitForTimeout(1200);
  expect(await p.getByText(/Recorded benchmarks/i).count()).toBe(0);
  await p.close();

  const down={collected_at:now,ai:{pc:{online:false},desktop:{online:false,last_success_at:null},strata:{online:false,last_success_at:null},coder:{online:false,last_success_at:null},kv:{online:false,last_success_at:null},ink:{online:false,last_success_at:null},webui:{online:false},manual_paused:false,game_paused:false},recovery:{updated_at:now}};
  const p2=await open(1440,900,'#/ai',async p=>{
   await p.route('**/api/storage**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify(down)}))});
  await p2.waitForTimeout(1200);
  await expect(p2.getByText(/Recorded benchmarks/i).first()).toBeVisible({timeout:10000});
  await p2.close()});
}finally{await b.close()}
if(failures){console.log(`${failures} FAILED`);process.exit(1)}console.log('PASS: audit follow-ups');
