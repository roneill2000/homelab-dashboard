import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
fs.mkdirSync('.preview',{recursive:true});
const browser = await chromium.launch({headless:true,...(process.env.PW_CHANNEL?{channel:process.env.PW_CHANNEL}:{})});
const context = await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
await context.route('**/api/action/**',r=>r.abort());
const page = await context.newPage();
page.setDefaultTimeout(15000);
const errors=[];page.on('pageerror',e=>errors.push(e.message));
await page.goto(process.env.DASHBOARD_URL||'http://192.168.0.2/',{waitUntil:'domcontentloaded'});
await page.getByRole('heading',{name:'Overview',exact:true}).waitFor();
await page.locator('.ov-hero').waitFor(); // Overview v2: storage charts live on the Storage page (checked below)
await page.screenshot({path:'.preview/desktop.png',fullPage:true});
await page.getByRole('button',{name:'Storage',exact:true}).click();
await page.locator('.storage-card .chart').first().waitFor();
// Flat zero-rate paths have zero-height SVG bounds and are still valid charts.
await page.locator('.storage-card .chart path').first().waitFor({state:'attached'});
assert.ok((await page.locator('.storage-card .chart path').first().getAttribute('d'))?.startsWith('M'));
for(const range of ['15m','1h','6h','24h']){
 const response=page.waitForResponse(r=>r.url().includes('/api/storage?window=')&&r.ok());
 await page.getByRole('button',{name:range,exact:true}).click();await response;
 assert.equal(await page.locator('.storage-card').count(),4);
 // The preview builds its own storage history on Proxmox only while it runs, so 6 h / 24 h hold a few
 // far-apart points and the chart (correctly) draws no line across gaps. Require lines only where the
 // preview has dense data; for the long ranges check that every card still renders its chart.
 const first=page.locator('.storage-card').first();
 if(range==='15m'||range==='1h') await first.locator('.chart path').first().waitFor({state:'attached'});
 else assert.equal(await page.locator('.storage-card .chart').count(),4);
}
await page.getByRole('button',{name:'Capacity used',exact:true}).click();
await page.getByText('Parity has no filesystem capacity to chart.').waitFor();
await page.screenshot({path:'.preview/storage.png',fullPage:true});
await page.getByRole('button',{name:/^All services \d+$/}).click();
await page.getByRole('textbox',{name:'Filter services',exact:true}).fill('does-not-exist');
await page.getByRole('heading',{name:'No matching services'}).waitFor();
await page.getByRole('button',{name:'Clear filters',exact:true}).click();
await page.getByRole('button',{name:'Pin Scrutiny',exact:true}).click();
await page.reload();
await page.getByRole('button',{name:'Unpin Scrutiny',exact:true}).waitFor();
await page.getByRole('button',{name:'Unpin Scrutiny',exact:true}).click();
await page.keyboard.press('Control+k');
await page.getByRole('combobox',{name:'Search service names, IPs or the web'}).fill('sab');
assert.equal(await page.locator('.command-results a').count(),1);
assert.equal(await page.locator('.command-results a').getAttribute('href'),'https://sab.lan');
assert.equal(await page.locator('.command-results .service-dot').count(),1);
assert.equal(await page.locator('.command-web a').getAttribute('href'),'https://search.lan/search?q=sab');
// Cmd-K page navigation via ArrowDown + Enter
await page.getByRole('combobox',{name:'Search service names, IPs or the web'}).fill('energy');
await page.keyboard.press('Enter');
await page.waitForTimeout(300);
assert.equal(await page.evaluate(()=>location.hash),'#/ops/energy');
// Cmd-K safe quick action opens confirm dialog (no direct POST)
await page.keyboard.press('Control+k');
await page.getByRole('combobox',{name:'Search service names, IPs or the web'}).fill('check for updates');
await page.keyboard.press('Enter');
await page.getByRole('dialog').waitFor();
await page.getByRole('button',{name:'Cancel',exact:true}).click();
assert.equal(await page.getByRole('dialog').count(),0);
// Operations tabs + legacy #/infra redirect
await page.goto((process.env.DASHBOARD_URL||'http://192.168.0.2/')+'#/infra',{waitUntil:'domcontentloaded'});
await page.waitForTimeout(300);
assert.equal(await page.evaluate(()=>location.hash),'#/ops/backups');
await page.getByRole('tab',{name:'Logs & review'}).click();
assert.equal(await page.evaluate(()=>location.hash),'#/ops/logs');
await page.getByRole('tab',{name:'Timeline'}).click();
assert.equal(await page.evaluate(()=>location.hash),'#/ops/timeline');
// Local AI sub-tabs (and no duplicated Nightly log review on Local AI)
await page.getByRole('button',{name:'Local AI',exact:true}).click();
assert.equal(await page.getByRole('heading',{name:'Nightly log review'}).count(),0);
await page.getByRole('tab',{name:'GPUs'}).click();
assert.equal(await page.evaluate(()=>location.hash),'#/ai/gpus');
await page.getByRole('tab',{name:'History'}).click();
assert.equal(await page.evaluate(()=>location.hash),'#/ai/history');
await page.getByRole('button',{name:'Network & DNS',exact:true}).click();
await page.getByRole('button',{name:'Pause DNS 5 min',exact:true}).click();
await page.getByRole('dialog').waitFor();
await page.getByRole('button',{name:'Cancel',exact:true}).click();
assert.equal(await page.getByRole('dialog').count(),0);
await page.setViewportSize({width:390,height:844});
await page.getByRole('button',{name:/^(More|Open navigation)$/}).click();
await page.getByRole('button',{name:'Storage',exact:true}).click();
assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
await page.screenshot({path:'.preview/mobile.png',fullPage:true});
await page.getByRole('button',{name:'Find a service',exact:true}).click();
await page.getByRole('combobox',{name:'Search service names, IPs or the web'}).fill('pve');
await page.keyboard.press('Escape');
assert.deepEqual(errors,[]);
console.log('PASS: desktop/mobile, all history ranges, charts, capacity, search, favorites persistence, dialog cancel, no page errors or mobile overflow.');
await browser.close();
