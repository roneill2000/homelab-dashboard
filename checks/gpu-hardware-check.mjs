// Local AI > Engine monitor > GPUs card: the hardware detail (PCIe link, SM/memory clocks, P-state, clocks-event
// reason), which moved here from the Gaming PC card on 21 Nov 2026 so the page shows it once.
// /api/ai/monitor is mocked here, so the check is deterministic and never needs the PC awake. The layout follows
// Basalt's own monitor page (MIT, Jesus Gulfo).
import {chromium,expect} from '@playwright/test';
import {mkdir} from 'node:fs/promises';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const browser=await chromium.launch({...(process.env.PW_NO_CHROME?{}:{channel:'chrome'}),headless:true});
try{
 const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
 // Phones show the Engine monitor compact (speeds only) until 'Show engine detail'; this check reads the GPU card at
 // phone widths too, so it starts with the detail open.
 await page.addInitScript(()=>{try{localStorage.setItem('emon-more','true')}catch{}});
 const now=()=>Math.floor(Date.now()/1000);
 const HW=['pcie_gen','pcie_gen_max','pcie_width','pcie_width_max','sm_clock_mhz','mem_clock_mhz','pstate','clock_reasons'];
 const full={name:'NVIDIA GeForce RTX 5070 Ti',observed_at:now(),power_w:152.5,power_limit_w:300,temperature_c:55,
  utilization_pct:84,vram_used_mib:14670,vram_total_mib:16303,fan_pct:40,clock_mhz:3180,
  pcie_gen:5,pcie_gen_max:5,pcie_width:16,pcie_width_max:16,sm_clock_mhz:3180,mem_clock_mhz:16301,pstate:1,clock_reasons:0x4};
 const storage=await(await page.request.get(base+'/api/storage?window=3600&sections=ai,gpu,pc_gpu,recovery')).json();
 storage.collected_at=now();
 storage.pc_gpu={latest:{...full},history:[{ts:now()-120,power_w:120.4,temperature_c:52,utilization_pct:40,vram_used_mib:9100},
  {ts:now()-60,power_w:141.0,temperature_c:54,utilization_pct:70,vram_used_mib:12800},{ts:now()-10,power_w:152.5,temperature_c:55,utilization_pct:84,vram_used_mib:14670}],
  history_since:now()-3600,bucket_seconds:10};
 const live={gpu:{latest:{...full},history:[],error:null},is_active:true,is_recent:true,active_speed:85.4,active_model:'qwen3.8-flash-basalt',online:true};
 // One Engine monitor payload: the GPU fields arrive from the PC's exporter (pc/gpu_metrics.py on :9835).
 const mon={engine:'basalt',host:'192.168.0.12:8090',model:'qwen3.8-flash-basalt',version:'0.5.0',state:'generating',
  label:'Thinking',phase:'generating',load_percent:84,queued:0,error:null,
  gpu:{...full,hist:{load:[80,84],power:[148.2,152.5],temp:[54,55]}},
  system:{cpu_name:'AMD Ryzen 7 870G',cores:12,cpu_pct:72.6,ram_used_mib:32246,ram_total_mib:32361,disk_read_mb:395.3,
   driver:'577.53',cuda:'12.9'},
  experts:null,speed:null,context:null,totals:null,requests:[],queue:null,logs:[],logs_reset:null,slots:[]};
 await page.route('**/api/action/**',r=>r.abort());
 await page.route('**/api/storage*',r=>r.fulfill({contentType:'application/json',body:JSON.stringify(storage)}));
 await page.route('**/api/ai/live*',r=>r.fulfill({contentType:'application/json',body:JSON.stringify(live)}));
 await page.route('**/api/ai/monitor*',r=>r.fulfill({contentType:'application/json',body:JSON.stringify(mon)}));
 // The app re-reads /api/ai/monitor every 2 s, so changing the fixture and waiting is enough; fields absent from
 // the body are what an older exporter or an engine that does not report them sends.
 const fix=(base,fields,drop)=>{const s={...base,...fields,observed_at:now()};drop.forEach(k=>delete s[k]);return s};
 const publish=(fields={})=>{mon.gpu=fix(mon.gpu,fields,[])};
 const strip=keys=>{mon.gpu=fix(mon.gpu,{},keys)};
 // Reading the card's hardware lines exactly as rendered (null when the block is not there at all).
 const lines=async()=>{const hw=page.locator('.emon-card--gpu .gpu-hw');if(await hw.count()===0)return null;
  return hw.evaluate(el=>[...el.querySelectorAll(':scope>span')].map(s=>s.textContent.replace(/\s+/g,' ').trim()))};
 const expectLines=want=>expect.poll(lines,{timeout:25000}).toEqual(want);
 const expectNoBlock=()=>expect.poll(async()=>page.locator('.emon-card--gpu .gpu-hw').count(),{timeout:25000}).toBe(0);

 await page.goto(base);
 await page.getByRole('button',{name:'Local AI',exact:true}).click();
 await page.getByRole('tab',{name:'Monitor',exact:true}).click();   // the Engine monitor lives on its own tab (design review 27 Nov)
 const card=page.locator('.emon-card--gpu');
 await expect(card).toBeVisible();await expect(card).toContainText('RTX 5070 Ti');

 // 1. Full link, full speed clocks, held by its power limit. No max note when current equals max.
 await expectLines(['PCIe 5.0 x16','SM 3,180 MHz · Memory 16,301 MHz','P1','Clock reason: power limit']);
 await expect(card.locator('.gpu-hw__warn')).toHaveCount(0);

 // 2. Link below what the board can do while the card is busy: the maximum is appended, as a warning.
 publish({pcie_gen:4,pcie_width:8});
 await expectLines(['PCIe 4.0 x8 (max 5.0 x16)','SM 3,180 MHz · Memory 16,301 MHz','P1','Clock reason: power limit']);
 await expect(card.locator('.gpu-hw .gpu-hw__warn')).toHaveText(/\(max 5\.0 x16\)/);
 // 2b. Idle card (P8, no load) on a power-saving link: the maximum is shown plainly, never as a warning.
 publish({pcie_gen:1,pcie_width:16,pstate:8,utilization_pct:0});
 await expectLines(['PCIe 1.0 x16 (power saving, max 5.0 x16)','SM 3,180 MHz · Memory 16,301 MHz','P8','Clock reason: power limit']);
 await expect(card.locator('.gpu-hw__warn')).toHaveCount(0);
 publish({pcie_gen:5,pcie_width:16,pstate:1,utilization_pct:84});

 // 3. Clock reasons: every word, several at once, 0 meaning nothing is holding the clocks down.
 for(const [mask,text] of [[0x0,'none (full speed)'],[0x1,'idle'],[0x2,'application clock setting'],[0x4,'power limit'],
  [0x8,'hardware slowdown'],[0x20,'thermal (software)'],[0x40,'thermal (hardware)'],[0x80,'power brake'],[0x100,'display clock'],[0x400,'reliability policy'],
  [0x4|0x40,'power limit · thermal (hardware)'],[0x4|0x8|0x80,'power limit · hardware slowdown · power brake'],
  [0x200,'0x200']]){  // a reason this build does not name: shown as hex, never hidden
  publish({clock_reasons:mask});
  await expectLines(['PCIe 5.0 x16','SM 3,180 MHz · Memory 16,301 MHz','P1',`Clock reason: ${text}`]);
 }

 // 4. Part of the detail missing: that line disappears, the rest of the block stays.
 publish({clock_reasons:0x4});
 strip(['pstate','mem_clock_mhz']);
 await expectLines(['PCIe 5.0 x16','SM 3,180 MHz','Clock reason: power limit']);
 strip(['clock_reasons']);
 await expectLines(['PCIe 5.0 x16','SM 3,180 MHz']);

 // 5. An exporter that never sent the hardware fields: no hardware block, and the card exactly as before.
 strip(HW);
 await expectNoBlock();
 await expect(card).toContainText('152.5');            // power tile
 await expect(card.locator('.emon-mem')).toBeVisible(); // VRAM meter
 // The Gaming PC card lower on the tab no longer repeats the detail (it is shown once per page).
 await expect(page.locator('.pc-gpu .gpu-hw')).toHaveCount(0);

 // 6. The PC exporter is unreachable: the card says so and still shows whatever the engine reported.
 mon.gpu=fix(mon.gpu,{error:'GPU metrics unavailable',temperature_c:55,utilization_pct:100},['power_w','power_limit_w','fan_pct']);
 await expect(card.locator('.emon-note')).toContainText('GPU metrics unavailable');
 await expect(card).toContainText('100');

 // 7. Layout: the block wraps inside the card at phone and wide widths.
 await mkdir('.preview',{recursive:true});
 mon.gpu={...full,hist:{load:[80,84],power:[148.2,152.5],temp:[54,55]}};   // section 5 removed the detail: put it back
 for(const width of [360,448,1920,3440]){
  await page.setViewportSize({width,height:1100});
  await expect(card.locator('.gpu-hw')).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect(await card.evaluate(e=>e.scrollWidth<=e.clientWidth)).toBe(true);
  expect(await card.locator('.gpu-hw').evaluate(e=>e.scrollWidth<=e.clientWidth)).toBe(true);
  await card.screenshot({path:`.preview/gpu-hardware-${width}.png`});
 }
 expect(errors).toEqual([]);
 console.log('PASS: Engine monitor GPUs card - PCIe 5.0 x16, max note as a warning only when busy (PCIe 4.0 x8 (max 5.0 x16)) and plain when idle, SM/memory clocks, P1/P8, all 8 clock-reason words plus 0x0 (none (full speed)) and an unnamed bit as hex, missing fields hide only their line, no block at all for an exporter without the fields, Gaming PC card no longer repeats it, unreachable exporter keeps a note, 360/448/1920/3440px, no page errors.');
}finally{await browser.close()}
