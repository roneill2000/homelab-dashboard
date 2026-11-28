// Audit2 B11 (item 11): two dark/desktop polish defects.
//  a) When the Gaming PC GPU readings are stale, the unit labels (W, °C, %, MHz, tok/s) must stay legible:
//     stale dimming may not stack extra opacity on top of on-surface-variant text (16 px: needs >= 4.5:1).
//     The dimmed numbers are 32 px bold (large text: needs >= 3:1).
//  b) The Fleet filter placeholder must fit its field at 1440 px (measured with the field's own font).
// Preview only, stale state forced by age the readings; no actions are triggered.
import { chromium } from 'playwright';
const URL = process.env.DASHBOARD_URL || 'http://127.0.0.1:8799/';
const b = await chromium.launch();
let bad = 0;
const ok = c => { console.log(c ? 'PASS' : 'FAIL'); if (!c) bad++; };

const MEASURE = () => {
  const srgb = c => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const parse = str => {
    const m = str.match(/[\d.]+/g).map(Number);
    if (/^color\(srgb/.test(str)) return { r: m[0] * 255, g: m[1] * 255, b: m[2] * 255, a: m.length > 3 ? m[3] : 1 };
    return { r: m[0], g: m[1], b: m[2], a: m.length > 3 ? m[3] : 1 };
  };
  const lum = c => 0.2126 * srgb(c.r) + 0.7152 * srgb(c.g) + 0.0722 * srgb(c.b);
  // Composite the text colour over the card background at its own alpha (how the browser paints it), then WCAG ratio.
  const ratio = (fg, bg, extra = 1) => {
    const a = (fg.a ?? 1) * extra;
    const mix = k => fg[k] * a + bg[k] * (1 - a);
    const L1 = lum({ r: mix('r'), g: mix('g'), b: mix('b') }), L2 = lum(bg);
    return +(((Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05)).toFixed(2));
  };
  const g = document.querySelector('.pc-gpu .gpu-readings');
  if (!g) return { missing: true };
  const em = g.querySelector('strong em'), strong = em.closest('strong');
  const opacityOf = n => { let o = 1; for (let x = n; x && x !== document.body; x = x.parentElement) o *= +getComputedStyle(x).opacity; return o; };
  let bg = parse(getComputedStyle(document.body).backgroundColor);
  for (let n = em; n && n !== document.body; n = n.parentElement) {
    const c = parse(getComputedStyle(n).backgroundColor);
    if (c.a > 0) { bg = { r: bg.r * (1 - c.a) + c.r * c.a, g: bg.g * (1 - c.a) + c.g * c.a, b: bg.b * (1 - c.a) + c.b * c.a }; break; }
  }
  const units = [...g.querySelectorAll('strong em')].map(e => ratio(parse(getComputedStyle(e).color), bg, opacityOf(e)));
  return {
    stale: g.classList.contains('is-stale'),
    unitRatios: units,
    numberRatio: ratio(parse(getComputedStyle(strong).color), bg, opacityOf(strong)),
  };
};

const page = await b.newPage({ viewport: { width: 1440, height: 900 } });
await page.emulateMedia({ colorScheme: 'dark' });
// Stale the readings the way the panel decides it: live sample and server latest both older than their window.
await page.addInitScript(() => {
  const of = window.fetch;
  window.fetch = async (u, o) => {
    const r = await of(u, o);
    const path = String(new URL(u, location.href).pathname);
    if (!r.ok || (path !== '/api/ai/live' && path !== '/api/storage')) return r;
    let j; try { j = await r.json(); } catch { return r; }
    if (path === '/api/ai/live' && j?.gpu?.latest) j.gpu.latest.observed_at = 1;
    if (path === '/api/storage' && j?.pc_gpu?.latest) j.pc_gpu.latest.observed_at = 1;
    return new Response(JSON.stringify(j), { status: 200, headers: { 'content-type': 'application/json' } });
  };
});
for (const scheme of ['dark', 'light']) {
  await page.emulateMedia({ colorScheme: scheme });
  await page.goto(URL + '#/ai/gpus', { waitUntil: 'networkidle' });
  await page.waitForSelector('.pc-gpu .gpu-readings', { timeout: 20000 });
  await page.waitForTimeout(3000);
  const m = await page.evaluate(MEASURE);
  console.log(`${scheme} units=${JSON.stringify(m.unitRatios)} numbers=${m.numberRatio} stale=${m.stale}`);
  ok(m.stale === true);
  ok(Math.min(...m.unitRatios) >= 4.5);
  ok(m.numberRatio >= 3);
}
// b) Fleet filter placeholder fits at 1440 px
await page.goto(URL + '#/fleet', { waitUntil: 'networkidle' });
await page.waitForSelector('.fleet-controls input', { timeout: 20000 });
await page.waitForTimeout(2000);
const f = await page.evaluate(() => {
  const i = document.querySelector('.fleet-controls input'), cs = getComputedStyle(i);
  const ctx = document.createElement('canvas').getContext('2d');
  ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  return { text: ctx.measureText(i.placeholder).width, avail: i.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight), placeholder: i.placeholder };
});
console.log(`fleet placeholder "${f.placeholder}" text=${f.text.toFixed(1)}px field=${f.avail.toFixed(1)}px`);
ok(f.text <= f.avail);
await b.close();
process.exit(bad ? 1 : 0);
