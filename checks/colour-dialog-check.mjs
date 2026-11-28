// Audit #3 B7: ColourDialog Custom input must show a visible focus ring on its label, and the 9-swatch radiogroup
// must use roving tabIndex + arrow-key navigation.
import { chromium } from '@playwright/test';
const base=process.env.DASHBOARD_URL||'http://127.0.0.1:8799/';
const b=await chromium.launch({channel:process.env.PW_CHANNEL,headless:true});
let bad=0;
const check=(name,ok,why)=>{console.log(`${ok?'PASS':'FAIL'} ${name}${why?`: ${why}`:''}`);if(!ok)bad++};
try{
 const p=await b.newPage({viewport:{width:1440,height:900}});
 await p.goto(base+'#/overview',{waitUntil:'domcontentloaded'});
 await p.locator('.m3-appearance__trigger').first().click();await p.locator('.m3-appearance__option--link').first().click();
 await p.waitForSelector('.colour-grid[role="radiogroup"]');

 // 1) Only 1 radio in the radiogroup should have tabIndex=0 (roving tabIndex).
 const tabbableCount=await p.locator('.colour-grid [role="radio"]').evaluateAll(els=>els.filter(e=>e.tabIndex===0).length);
 check('ColourDialog radiogroup uses roving tabIndex (1 tabbable radio)',tabbableCount===1,`tabbable=${tabbableCount}`);

 // 2) Pressing ArrowRight moves focus and selection to Ocean.
 await p.locator('.colour-grid [role="radio"]').first().focus();
 await p.keyboard.press('ArrowRight');
 const afterArrow=await p.evaluate(()=>({label:document.activeElement?.textContent?.trim(),checked:document.activeElement?.getAttribute('aria-checked')}));
 check('ColourDialog ArrowRight moves focus & selection',afterArrow.label?.includes('Ocean')&&afterArrow.checked==='true',JSON.stringify(afterArrow));

 // 3) Focusing Custom colour input must produce a visible focus outline on its .colour-swatch parent.
 await p.locator('.colour-swatch__input').focus();
 const ring=await p.evaluate(()=>{
  const inp=document.activeElement,sw=inp?.closest('.colour-swatch');
  const cs=sw?getComputedStyle(sw):null;
  return {isInput:inp?.classList?.contains('colour-swatch__input'),style:cs?.outlineStyle,width:parseFloat(cs?.outlineWidth||'0')};
 });
 check('ColourDialog Custom input shows visible focus ring on swatch',ring.isInput&&ring.style!=='none'&&ring.width>=2,JSON.stringify(ring));
 await p.close();
}catch(e){console.log('FAIL colour-dialog exception',String(e.message||e).split('\n')[0]);bad++}
await b.close();
if(bad){console.log(`colour-dialog-check: ${bad} failure(s)`);process.exit(1)}
console.log('PASS colour-dialog: roving tabIndex, arrow keys, and Custom focus ring work');
