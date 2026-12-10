// Restore Drill row (SPEC-backup-restore-verify-20261210). The drill result travels from
// /var/lib/homelab-restore-verify/last.json through the Proxmox host probe into /api/storage, so this
// check injects the four states the row can receive and asserts each one renders. Nothing is read
// from a live drill, so the check passes before and after the drill is deployed.
import {chromium,expect} from '@playwright/test';
const browser=await chromium.launch({...(process.env.PW_NO_CHROME?{}:{channel:'chrome'}),headless:true});
const p=await browser.newPage({viewport:{width:448,height:998},isMobile:true,hasTouch:true});
await p.route('**/api/action/**',r=>r.abort());
let original={};
try{const r=await p.request.get(process.env.LIVE_STORAGE||'http://192.168.0.2/api/storage');if(r.ok())original=await r.json();}catch{}
const now=Math.floor(Date.now()/1000);
const drill=state=>{
 if(state==='missing')return undefined;
 const target=(name,passed,detail,required=true)=>({target:name,required,passed,archive:`${name}-20261210.tgz`,age_s:34923,size_bytes:475405,detail});
 if(state==='failed')return{verified_at:now-4*3600,ok:false,duration_s:4.4,total:9,passed:7,required:8,failed_required:2,stale:false,
   targets:[target('vzdump-stream',false,'zstd -t of 276 MiB failed'),target('caddy-config',false,'Caddyfile braces do not balance'),
            target('router-config',true,'5 key files present'),target('pihole-rsync-archive',false,'job looks retired',false)]};
 if(state==='stale')return{verified_at:now-40*86400,ok:true,duration_s:4.4,total:9,passed:8,required:8,failed_required:0,stale:true,
   targets:[target('router-config',true,'5 key files present'),target('pihole-rsync-archive',false,'job looks retired',false)]};
 return{verified_at:now-4*3600,ok:true,duration_s:4.4,total:9,passed:8,required:8,failed_required:0,stale:false,
   targets:[target('router-config',true,'5 key files present'),target('pihole-rsync-archive',false,'job looks retired',false)]};
};
let body='{}';
const serve=async state=>{
 const data=structuredClone(original);
 data.activity=data.activity||{};
 const backup=(data.activity.recovery=data.activity.recovery||{}).backup=data.activity.recovery.backup||{};
 backup.observed_at=now;
 const d=drill(state);
 if(d===undefined)delete backup.restore_drill;else backup.restore_drill=d;
 body=JSON.stringify(data);          // one route, registered once: it reads this at request time
 if(first){await p.goto(`${process.env.DASHBOARD_URL||'http://127.0.0.1:8799/'}#/ops/backups`);first=false;}
 else await p.reload();               // same hash, so goto would not refetch: reload instead
 await p.waitForTimeout(700);
 return p.locator('.restore-drill').first();
};
let first=true;
await p.route('**/api/storage',async r=>r.fulfill({contentType:'application/json',body}));
await p.route('**/api/storage?*',async r=>r.fulfill({contentType:'application/json',body}));
const row=await serve('pass');
await expect(row).toBeVisible();
await expect(row.getByRole('heading',{name:'Restore drill'})).toBeVisible();
await expect(row.locator('.recovery-value')).toHaveText('8 / 9 targets OK');
await expect(row.locator('.badge')).toHaveText('Verified');
await expect(row).toContainText('Last verified');
await expect(row).not.toContainText('Overdue');
// A retired job may report a failure without gating the row: still 'Verified', and the detail is listed.
await expect(row.locator('details summary')).toContainText('1 target did not verify');
await row.locator('details summary').click();
await expect(row.locator('details')).toContainText('pihole-rsync-archive');
await expect(row.locator('details')).toContainText('not gating');

const failed=await serve('failed');
await expect(failed.locator('.badge')).toHaveText('Failed');
await expect(failed.locator('.recovery-value')).toHaveText('7 / 9 targets OK');
const disclosure=failed.locator('details');
await expect(disclosure.locator('summary')).toContainText('3 targets did not verify');   // the retired job is listed too
await expect(disclosure).not.toHaveAttribute('open');                                   // collapsed by default
await disclosure.locator('summary').click();
await expect(disclosure).toHaveAttribute('open');
await expect(disclosure).toContainText('vzdump-stream');
await expect(disclosure).toContainText('zstd -t of 276 MiB failed');
await expect(disclosure.locator('li').filter({hasText:'pihole-rsync-archive'})).toContainText('not gating');
await expect(disclosure.locator('li').filter({hasText:'router-config'})).toHaveCount(0);  // passing targets are not shown

const stale=await serve('stale');
await expect(stale.locator('.badge')).toHaveText('Overdue');
await expect(stale).toContainText('No drill report in 40 days');

const absent=await serve('missing');
await expect(absent.locator('.badge')).toHaveText('No drill yet');
await expect(absent).toContainText('No report from Proxmox yet');
await expect(absent).not.toContainText('0 / 0');
console.log('PASS: restore drill row shows verified, failed with expandable target detail, overdue, and no-report-yet.');
await browser.close();
