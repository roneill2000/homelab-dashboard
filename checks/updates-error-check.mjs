// Audit #2 B2: with /api/updates answering 500 (and later an unreachable service), Hosts → Updates must show a
// warning with a retry path, not an endless skeleton.
import {chromium} from 'playwright';import {expect} from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
const now=Math.floor(Date.now()/1000);
const FIX={job:{kind:'check',status:'complete',started_at:now-60,finished_at:now-30},checked_at:now-30,
 items:[{id:'lxc:103',vmid:103,name:'kasm',kind:'LXC',state:'pending',detail:'12 packages'},
  {id:'lxc:113',vmid:113,name:'memos',kind:'LXC',state:'current',detail:'Up to date'}]};
let mode='500';
try{
 const p=await b.newPage({viewport:{width:1280,height:900}});const errors=[];p.on('pageerror',e=>errors.push(e.message));
 await p.route('**/api/updates',r=>{if(r.request().method()==='POST')return r.abort();
  if(mode==='500')return r.fulfill({status:500,contentType:'application/json',body:'{"ok":false,"error":"probe failed"}'});
  if(mode==='ok')return r.fulfill({json:FIX});
  return r.abort()}); // unreachable service
 await p.route('**/api/action/**',r=>r.abort());await p.route('**/api/qwen',r=>r.request().method()==='POST'?r.abort():r.continue());
 await p.goto(base+'#/fleet/updates');await p.reload();
 const panel=p.locator('.updates-panel');
 await panel.waitFor({state:'visible',timeout:20000});
 // 1) an error notice is shown where the skeleton used to sit forever
 const notice=p.locator('.notice.warning').filter({hasText:/update/i}).first();
 await expect(notice).toBeVisible({timeout:15000});
 // 2) the retry path exists and works: Try again re-asks the service, which now answers
 const retry=p.getByRole('button',{name:/try again/i});
 await expect(retry).toBeVisible({timeout:5000});
 mode='ok'; // service back
 await retry.click();
 await expect(panel).toContainText('kasm',{timeout:15000});
 // 3) no endless skeleton left over
 expect(await p.locator('.update-row--skeleton').count()).toBe(0);
 // 4) the header status line and the panel-header badge both say unknown again while data is missing
 mode='500';
 await p.goto(base);await p.goto(base+'#/fleet/updates');await p.reload();
 await expect(p.locator('.updates-panel .updates-title-line').first()).toContainText('Unknown',{timeout:15000});
 await expect(p.locator('.panel-title p').filter({hasText:/Status unknown/}).first()).toBeVisible({timeout:5000});
 // 5) B6: clicking Try again on repeat 500 must show Checking... in-flight and notify on repeat failure.
 await p.route('**/api/updates',async r=>{
  if(r.request().method()==='POST')return r.abort();
  await new Promise(res=>setTimeout(res,300));
  return r.fulfill({status:500,contentType:'application/json',body:'{"ok":false,"error":"probe failed"}'});
 });
 const retry2=p.getByRole('button',{name:/try again/i});
 await retry2.click();
 await expect(p.getByRole('button',{name:/checking/i})).toBeVisible({timeout:2000});
 await expect(p.locator('.m3-snackbar').filter({hasText:/still unreachable/i})).toBeVisible({timeout:5000});
 expect(errors).toEqual([]);
 console.log('PASS updates error state: 500 and unreachable service show a warning + working Try again, repeat-fail feedback, no endless skeleton, panel-header badge reads Unknown.');
}catch(e){console.log('FAIL updates error state',e.message.split('\n').slice(0,6).join(' | '));process.exitCode=1}
await b.close();
