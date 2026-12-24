import {aiPollInterval} from './ai-poll.mjs';
import {num,fmtMem,fmtDisk,fmtRate,fmtRelative,fmtTokens} from './format.js';
import {catalogRows,modelNames,expectedStopped} from './catalog.mjs';
import {tokens as m3Tokens,SEED as PINE} from '../m3-tokens.mjs';
import {scrimProps,shellProps} from './moment.jsx';
import {LogoMark,withPageTransition,morph,CountUp,Icon,Button,IconButton,Segmented,Chip,BadgeHost,Card,LinearProgress,IndeterminateProgress,LoadingIndicator,tabbables,lockScroll,TextField,Dialog,Snackbar,ListItem,Divider,PageHeader,Section,useWindowClass,Skeleton,MenuSelect,AppearanceMenu} from './m3.jsx';
// Catalog URL for a service id (https://*.lan via Caddy), so page links keep browser cookies/TLS consistent with the tiles.
const serviceUrl=id=>catalog.find(c=>c.id===id)?.url;
const {useState,useEffect,useLayoutEffect,useRef,useMemo}=React;
const valid=v=>v!==null&&v!==undefined&&v!==''&&Number.isFinite(Number(v));
const rate=v=>fmtRate(v)?.replace(' MB/s','')||'—';
const size=v=>fmtDisk(v)||'—';
const bounded=v=>Math.max(0,Math.min(100,Number(v)||0));
const maskWan=ip=>{const m=String(ip||'').split('.');return m.length===4?`${m[0]}.${m[1]}.·.·`:String(ip||'—')};
function useStored(key,initial){const [v,set]=useState(()=>{try{return JSON.parse(localStorage.getItem(key))??initial}catch{return initial}});useEffect(()=>{try{localStorage.setItem(key,JSON.stringify(v))}catch{}},[v]);return [v,set]}
// An 8th entry overrides the address shown on a tile when the row has no web page of its own (url is null there).
const catalog=catalogRows.map(([id,name,desc,url,group,icon,accent,ipOverride])=>({id,name,desc,url,group,icon,accent,color:`var(--md-custom-${accent})`,ip:ipOverride||(url?new URL(url).host:null)}));
function sourceFresh(s){return s?.online===true&&(!('last_success_at' in s)||(valid(s.last_success_at)&&Date.now()/1000-s.last_success_at<45))&&!s.error}
// One honest answer to "is the PC on": the device-level signal wins when it says the PC is up (GPU-exporter only), any fresh engine also counts, so a stale pc flag never hides an reachable PC.
function pcOnlineOf(ai){const fresh=k=>sourceFresh(ai?.[k]);const anyEngine=fresh('desktop')||fresh('kv')||fresh('qwen4')||fresh('flash')||fresh('nemo')||fresh('glimmer');return(ai?.pc?.online===true)||anyEngine}
// Speedtest Tracker returns local time (APP_TIMEZONE America/New_York) as 'YYYY-MM-DD HH:MM:SS', parsed as browser-local. Older than 12 h gets flagged.
function testedLabel(value){if(!value)return '';const t=Date.parse(String(value).replace(' ','T'));if(!Number.isFinite(t))return '';const h=(Date.now()-t)/3600000;const when=h<1?`${Math.max(1,Math.round(h*60))} min ago`:h<48?`${Math.round(h)} h ago`:`${Math.round(h/24)} days ago`;return ` · tested ${when}${h>12?' (old)':''}`}
// Services on the gaming PC: when the PC itself is off or asleep they read 'PC asleep', not down.
const PC_HOSTED=[];
function serviceState(s,d){if(!d||!d.updated_at)return 'unknown';const direct={openwebui:d.ai?.webui,pve:d.pve,unraid:d.unraid,scrutiny:d.scrutiny,syslog:d.syslog,netalertx:d.netalertx,sabnzbd:d.media?.sabnzbd,sonarr:d.media?.sonarr,readarr:d.media?.readarr,prowlarr:d.media?.prowlarr,jellyfin:d.media?.jellyfin};const source=direct[s.id];const value=source?.online??d.services?.[s.id]??null;if(value===null)return null;if(value===false&&expectedStopped.includes(s.id))return 'stopped';if(value===false&&PC_HOSTED.includes(s.id)&&d.ai?.desktop?.online===false)return 'asleep';if(d.updated_at&&Date.now()/1000-d.updated_at>45)return 'stale';if(source?.last_success_at&&Date.now()/1000-source.last_success_at>45)return 'stale';if(!source&&d.services?.last_success_at&&Date.now()/1000-d.services.last_success_at>45)return 'stale';return value}
function SourceBadge({source,onlineLabel}){const stale=source?.last_success_at&&Date.now()/1000-source.last_success_at>45;return <Badge state={stale?'warn':source?.online} label={stale?'Stale':source?.error?'Unavailable':source?.online?onlineLabel:undefined}/>}
function SourceNote({source}){if(!source?.error&&(!source?.last_success_at||Date.now()/1000-source.last_success_at<=45))return null;return <p className="source-note error">{source.error?'Source unavailable. ':''}Last successful read: {source.last_success_at?new Date(source.last_success_at*1000).toLocaleTimeString():'none'}.</p>}
function Badge({state,label}){return <span className={'badge '+(state===true?'good':state===false?'bad':state==='warn'?'warn':'neutral')}><i/>{label||(state===true?'Online':state===false?'Unreachable':state==='warn'?'Check':'Unknown')}</span>}
function Chart({labels={},points:allPoints=[],keys=['read_bps','write_bps'],colors=['var(--md-chart-1)','var(--md-chart-2)'],unit='MB/s',divisor=1e6,height=150,gapSeconds=90,maxValue=null,inDialog=false,legend=false}){
  const [big,setBig]=useState(null);const props={labels,points:allPoints,keys,colors,unit,divisor,gapSeconds,maxValue};
  // Enlarged chart only: zoom the time axis (drag across it, scroll, pinch, or the buttons) and fit the y axis to what's
  // visible. view is [from,to] in seconds; null is the whole loaded range. The small charts keep the honest full scale.
  // Fit the y axis by default when the whole range is under ~15% of the full scale (the common case for small peaks).
  const niceMax=v=>{const e=10**Math.floor(Math.log10(v)),f=v/e;return (f<=1?1:f<=2?2:f<=2.5?2.5:f<=5?5:10)*e};
  const floor0={'MB/s':10,'Mbps':10,'ms':20,'I/O':4,'°C':100,'W':100}[unit]||1;
  const peak0=Math.max(0,...allPoints.flatMap(p=>keys.map(k=>(Number(p[k])||0)/divisor)));
  const fullScale0=valid(maxValue)&&maxValue>0?maxValue:unit==='%'?100:Math.max(floor0,niceMax(Math.max(1,peak0)*1.1));
  const [fit,setFit]=useState(()=>inDialog&&peak0>0&&fullScale0>0&&peak0<0.15*fullScale0),[brush,setBrush]=useState(null);
  const [view,setView]=useState(null);
  const fullStart=allPoints[0]?.ts,fullEnd=allPoints.at(-1)?.ts;
  const points=view?allPoints.filter((p,i,a)=>p.ts>=view[0]&&p.ts<=view[1]||(a[i+1]&&a[i+1].ts>=view[0]&&p.ts<view[0])||(a[i-1]&&a[i-1].ts<=view[1]&&p.ts>view[1])):allPoints;
  const clampView=(a,b)=>{if(!fullStart||!fullEnd)return null;const span=Math.max(60,Math.min(fullEnd-fullStart,b-a));let s0=Math.max(fullStart,Math.min(a,fullEnd-span));const e0=s0+span;return e0-s0>=fullEnd-fullStart-1?null:[s0,e0]};
  const openBig=()=>{const card=chartRef.current?.closest('article,section');const h=card?.querySelector('h3,h2')?.textContent?.trim();setBig(h||'Chart')};
 const [hover,setHover]=useState(null),[chartWidth,setChartWidth]=useState(600);const chartRef=useRef(null);
  // Lines are drawn a frame after the chart mounts, so opening a page full of charts fits in one 120 Hz frame.
  const [drawn,setDrawn]=useState(false);useEffect(()=>{const id=requestAnimationFrame(()=>setDrawn(true));return()=>cancelAnimationFrame(id)},[]);
  // Measure before the first paint: the SVG scales by its aspect ratio, so a frame drawn at the 600px guess is too tall
  // and the enlarged-chart dialog visibly jumps when it shrinks back.
  useLayoutEffect(()=>{const el=chartRef.current;if(!el)return;setChartWidth(Math.max(240,el.clientWidth));const ro=new ResizeObserver(([entry])=>setChartWidth(Math.max(240,entry.contentRect.width)));ro.observe(el);return()=>ro.disconnect()},[]);const clean=points.filter(p=>keys.some(k=>valid(p[k])));// Each unit has a minimum scale so a quiet line stays near the floor instead of being stretched into a spike.
  const floor={'MB/s':10,'Mbps':10,'ms':20,'I/O':4,'°C':100,'W':100}[unit]||1;const peak=Math.max(0,...clean.flatMap(p=>keys.map(k=>(Number(p[k])||0)/divisor)));
  const max=fit?niceMax(Math.max(peak*1.1,1e-3)):valid(maxValue)&&maxValue>0?maxValue:unit==='%'?100:Math.max(floor,niceMax(Math.max(1,peak)*1.1));
 const start=view?view[0]:points[0]?.ts,end=view?view[1]:points.at(-1)?.ts;const W=chartWidth,H=height;const x=p=>42+((p.ts-start)/Math.max(1,end-start))*(W-52);const y=v=>H-25-(Number(v)/divisor/max)*(H-50);
 function segments(key){let out=[],part=[];for(let i=0;i<points.length;i++){const p=points[i];if(!valid(p[key])||(i&&p.ts-points[i-1].ts>gapSeconds)){if(part.length)out.push(part);part=[];}if(valid(p[key]))part.push(p)}if(part.length)out.push(part);return out}
 const trackPointer=ev=>{const r=ev.currentTarget.getBoundingClientRect();setHover(Math.max(0,Math.min(1,((ev.clientX-r.left)/r.width*W-42)/(W-52))))};const inspectKey=ev=>{if(ev.key==='Escape'&&hover!==null){ev.stopPropagation();setHover(null);return}if(!['ArrowLeft','ArrowRight','Home','End'].includes(ev.key)||!points.length)return;ev.preventDefault();const at=points.findIndex(p=>p===selected);const next=ev.key==='Home'?0:ev.key==='End'?points.length-1:Math.max(0,Math.min(points.length-1,(at<0?points.length-1:at)+(ev.key==='ArrowLeft'?-1:1)));setHover((points[next].ts-start)/Math.max(1,end-start))};const targetTs=start+hover*(end-start);const selected=hover===null?null:points.reduce((best,p)=>!best||Math.abs(p.ts-targetTs)<Math.abs(best.ts-targetTs)?p:best,null);
 // Zoom gestures (enlarged chart): pinch and two-finger pan on touch, drag-to-select and wheel with a mouse.
 const tsAt=cx=>{const r=chartRef.current?.querySelector('svg')?.getBoundingClientRect();if(!r)return start;const f=Math.max(0,Math.min(1,((cx-r.left)/r.width*W-42)/(W-52)));return start+f*(end-start)};
 const fracAt=cx=>{const r=chartRef.current?.querySelector('svg')?.getBoundingClientRect();return r?Math.max(0,Math.min(1,((cx-r.left)/r.width*W-42)/(W-52))):.5};
 const zoomAt=(center,factor)=>{if(!start||!end)return;const span=(end-start)*factor,f=(center-start)/Math.max(1,end-start);setView(clampView(center-f*span,center-f*span+span))};
 const touches=useRef(new Map()),pinch=useRef(null),drag=useRef(null);
 useEffect(()=>{if(!inDialog)return;const svg=chartRef.current?.querySelector('svg');if(!svg)return;const on=e=>{e.preventDefault();zoomAt(tsAt(e.clientX),e.deltaY>0?1.25:.8)};svg.addEventListener('wheel',on,{passive:false});return()=>svg.removeEventListener('wheel',on)});
 const zDown=ev=>{if(!inDialog)return;try{ev.currentTarget.setPointerCapture(ev.pointerId)}catch{}touches.current.set(ev.pointerId,ev.clientX);
  if(touches.current.size===2){const [a,b]=[...touches.current.values()];pinch.current={d0:Math.max(20,Math.abs(a-b)),a0:start,b0:end,c0:tsAt((a+b)/2)};drag.current=null;setBrush(null)}
  else if(ev.pointerType==='mouse'&&ev.button===0)drag.current={x0:ev.clientX,t0:tsAt(ev.clientX)}};
 const zMove=ev=>{if(!inDialog)return;if(touches.current.has(ev.pointerId))touches.current.set(ev.pointerId,ev.clientX);
  const pc=pinch.current;if(pc&&touches.current.size===2){const [a,b]=[...touches.current.values()];const span=(pc.b0-pc.a0)*pc.d0/Math.max(20,Math.abs(a-b));const s0=pc.c0-fracAt((a+b)/2)*span;setView(clampView(s0,s0+span));return true}
  if(drag.current&&ev.buttons&&Math.abs(ev.clientX-drag.current.x0)>6){setBrush([drag.current.t0,tsAt(ev.clientX)]);return true}};
 const zUp=ev=>{if(!inDialog)return;touches.current.delete(ev.pointerId);if(touches.current.size<2)pinch.current=null;
  if(drag.current&&brush&&Math.abs(brush[1]-brush[0])>=30)setView(clampView(Math.min(...brush),Math.max(...brush)));drag.current=null;setBrush(null)};
 const clock=t=>new Date(t*1000).toLocaleTimeString([],end-start<900?{hour:'2-digit',minute:'2-digit',second:'2-digit'}:{hour:'2-digit',minute:'2-digit'});
 const coarseInput=typeof matchMedia==='function'&&matchMedia('(pointer: coarse)').matches;
 return <div ref={chartRef} className={'chart'+(inDialog?' chart--dialog':'')} onMouseLeave={()=>{if(!chartRef.current?.contains(document.activeElement))setHover(null)}} onDoubleClick={inDialog?undefined:openBig}>{legend&&!inDialog&&<div className="chart-legend" aria-hidden="true">{keys.map((k,i)=><span key={k}><i style={{background:colors[i]}}/>{labels[k]||k.split('_')[0]}</span>)}</div>}{!inDialog&&clean.length>=2&&<IconButton icon="open_in_full" label="Open larger chart" className="chart__expand" touch onClick={openBig}/>}{big&&<Dialog headline={big} labelId={'chart-dlg-'+(big||'').replace(/\W+/g,'-')} onClose={()=>setBig(null)} actions={<Button variant="text" onClick={()=>setBig(null)}>Close</Button>}><div className="chart-legend-big">{keys.map((k,i)=><span key={k}><i style={{background:colors[i]}}/>{labels[k]||k.split('_')[0]}</span>)}<span className="chart-legend-big__unit">{unit}</span></div><Chart {...props} height={Math.min(520,Math.round(window.innerHeight*.55))} inDialog/></Dialog>}
 {inDialog&&<div className="chart-zoom"><Segmented label="Y axis" value={fit?'fit':'full'} onChange={v=>setFit(v==='fit')} options={[['full','Full scale'],['fit','Fit to data']]}/><span className="chart-zoom__btns"><IconButton icon="zoom_out" label="Zoom out" disabled={!view} onClick={ev=>{const btns=ev.currentTarget.parentElement;const span=(end-start)*2;if(span>=(baseEnd-baseStart)*.98)btns?.querySelector('button[aria-label="Zoom in"]')?.focus();zoomAt((start+end)/2,2)}}/><IconButton icon="zoom_in" label="Zoom in" onClick={()=>zoomAt((start+end)/2,.5)}/><IconButton icon="restart_alt" label="Reset zoom" disabled={!view&&!fit} onClick={ev=>{ev.currentTarget.parentElement?.querySelector('button[aria-label="Zoom in"]')?.focus();setView(null);setFit(false)}}/></span><small className="chart-zoom__hint">{coarseInput?'Pinch to zoom · two fingers to pan':'Drag across to zoom · scroll to zoom in or out'}</small></div>}
 <svg style={inDialog?{touchAction:'none'}:undefined} viewBox={`0 0 ${W} ${H}`} role="img" tabIndex="0" aria-label={`${keys.map(k=>(labels[k]||k.split('_')[0])).join(' and ')} history in ${unit}. Latest: ${keys.map(k=>`${(labels[k]||k.split('_')[0])} ${valid(points.at(-1)?.[k])?num(points.at(-1)[k]/divisor,1):'unavailable'}`).join(', ')}. Tap or use arrow keys to inspect samples.`} onPointerMove={ev=>{if(zMove(ev))return;if(ev.pointerType!=='touch'||ev.buttons)trackPointer(ev)}} onPointerDown={ev=>{zDown(ev);if(ev.pointerType!=='touch')trackPointer(ev)}} onPointerUp={zUp} onPointerCancel={zUp} onClick={trackPointer} onKeyDown={inspectKey} onFocus={()=>setHover(1)} onBlur={()=>setHover(null)}>
 {!inDialog&&<text x="42" y="11" className="chart-label chart-unit">{unit}</text>}{[0,.5,1].map(f=><g key={f}><line x1="42" x2={W-10} y1={H-25-f*(H-50)} y2={H-25-f*(H-50)} className="chart-grid"/><text x="1" y={H-22-f*(H-50)} className="chart-label">{num(f*max,max<100?1:0)}</text></g>)}
 {drawn&&clean.length>=2&&keys.map((key,i)=>segments(key).map((part,j)=><path key={key+j} className="chart-line" d={part.map((p,n)=>`${n?'L':'M'}${x(p)},${y(p[key])}`).join(' ')} style={{stroke:colors[i]}} strokeWidth="2" strokeLinecap="round" fill="none" strokeLinejoin="round" vectorEffect="non-scaling-stroke"/>))}
 {selected&&<line x1={x(selected)} x2={x(selected)} y1="10" y2={H-25} className="chart-cursor"/>}{selected&&keys.map((k,i)=>valid(selected[k])&&<circle key={k} cx={x(selected)} cy={y(selected[k])} r="4.5" className="chart-point" style={{fill:colors[i]}}/>)}
 {brush&&<rect className="chart-brush" x={x({ts:Math.min(...brush)})} y="10" width={Math.abs(x({ts:brush[1]})-x({ts:brush[0]}))} height={H-35}/>}
 {start&&<text x="42" y={H-3} className="chart-label">{clock(start)}</text>}{inDialog&&start&&end&&<text x={42+(W-52)/2} textAnchor="middle" y={H-3} className="chart-label">{clock((start+end)/2)}</text>}{end&&<text x={W-10} textAnchor="end" y={H-3} className="chart-label">{clock(end)}</text>}
 </svg>{clean.length<2&&<div className="chart-empty"><LoadingIndicator small label="Collecting live samples"/>Collecting live samples…</div>}
 {<div className={'chart-tooltip'+(selected?'':' is-empty')} role="status" aria-live="polite">{selected&&<>{new Date(selected.ts*1000).toLocaleTimeString()} · {keys.map((k,i)=><span key={k} className="chart-tooltip__item"><i style={{background:colors[i]}}/>{(labels[k]||k.split('_')[0])} {valid(selected[k])?num(selected[k]/divisor,1):'—'} {unit} </span>)}</>}</div>}
 </div>
}
function Meter({value,label,detail,color,active}){return <div className="meter"><div><span>{label}</span><span className="mono">{detail??`${num(value)}%`}</span></div><LinearProgress value={bounded(value)} color={color} wavy={active} label={label}/></div>}
function CapacityForecast({disk,fresh}){
 const e=disk.exhaustion||{},s=fresh?e.state:'unavailable';
 const duration=t=>t<60?'under 1 minute':t<3600?`${num(Math.ceil(t/60))} minutes`:t<86400?`${num(t/3600,1)} hours`:`${num(t/86400,1)} days`;
 const title=s==='full'?'Cache full':s==='filling'?`~${duration(e.seconds)} to full`:s==='draining'?'Free space increasing':s==='flat'?'No recent space growth':s==='unavailable'?'Fill estimate unavailable':'Collecting fill-rate samples';
 return <div className={'capacity-forecast '+(s==='full'||s==='filling'&&e.seconds<1800?'urgent':'')}><strong>{title}</strong><span>{['filling','draining','flat'].includes(s)?`${s==='filling'?`${rate(e.growth_bps)} MB/s net growth · `:''}last ${num(e.window_seconds/60,1)} min`:s==='full'?'Immediate capacity limit':'Needs at least 2 minutes of continuous capacity readings'}</span>{s==='filling'&&<small>At the recent fill rate; bursts and open files can fill it sooner.</small>}{s==='full'&&<small>Less than 16 MiB available. Writes may fail.</small>}</div>
}
// Page summaries: the current condition first, detail below. Unknown stays "—" with a reason, never zero.
const B=({children})=><strong className="ov-num">{children}</strong>;
function DiskSummary({disks,scrutiny,onPick}){
 const drives=scrutiny?.drives||[],healthKnown=sourceFresh(scrutiny||{})&&drives.length>0,bad=drives.filter(d=>d.healthy===false);
 return <section className="page-summary" aria-labelledby="disk-summary-h"><div className="page-summary__head"><h2 id="disk-summary-h">Drives</h2>
  <Chip compact tone={!healthKnown?'neutral':bad.length?'error':'success'} icon={!healthKnown?'help':bad.length?'error':'check_circle'}>{!healthKnown?'Health not reported':bad.length?`${bad.length} drive ${bad.length===1?'warning':'warnings'}`:`All ${drives.length} drives healthy`}</Chip></div>
  <ul className="disk-rows">{disks.map(d=>{const fresh=d.online&&d.sampled_at&&Date.now()/1000-d.sampled_at<45;return <li key={d.id}><button type="button" className="disk-row m3-state" onClick={ev=>onPick?.(d.id,ev.currentTarget)} aria-label={`${d.name}: show history`}><span className="disk-row__icon"><Icon name="disk" size={22}/></span>
   <div className="disk-row__body"><div className="disk-row__line"><strong>{d.name}</strong><span>{valid(d.used_pct)?<><B>{num(d.used_pct,1)}%</B> used · <B>{size(d.free_bytes)}</B> free</>:d.id==='parity'?(drives.find(x=>x.name===d.device)?.cap?<><B>{drives.find(x=>x.name===d.device).cap}</B> · protects the array</>:'Protects the array'):'Capacity not reported'}</span></div>
   {valid(d.used_pct)&&<LinearProgress value={d.used_pct} label={`${d.name} used`}/>}
   <span className="disk-row__io">{fresh?<><span className="nowrap">Read <B>{rate(d.read_bps)} MB/s</B></span> · <span className="nowrap">Write <B>{rate(d.write_bps)} MB/s</B></span> · <span className="nowrap">Busy <B>{num(d.busy_pct,0)}%</B></span></>:'No live I/O reading'}</span></div><span className="disk-row__go" aria-hidden="true">History<Icon name="arrow_forward" size={18}/></span></button></li>})}</ul></section>;
}
function MediaSummary({data,activity}){
 const m=data.media||{},jf=m.jellyfin,sab=m.sabnzbd,rd=m.readarr,a=activity?.latest||{},aFresh=a.ts&&Date.now()/1000-a.ts<45;
 const tiles=[['play','Streaming',sourceFresh(jf||{})?num(jf.active_streams):'—',sourceFresh(jf||{})?(Number(jf.active_streams)?'Jellyfin, right now':'Nothing playing'):'Jellyfin not reporting'],
  ['download','Usenet',sourceFresh(sab||{})?`${num(parseFloat(sab.speed)*1024/1e6,1)} MB/s`:'—',sourceFresh(sab||{})?`${num(sab.queue)} in the SABnzbd queue`:'SABnzbd not reporting'],
  ['cloud','Debrid',aFresh&&valid(a.rdt_bps)?`${num(a.rdt_bps/1e6,1)} MB/s`:'—',aFresh?'RdtClient and download links':'No live reading'],
  ['layers','Library queue',sourceFresh(rd||{})?num(Number(rd.queue)||0):'—',sourceFresh(rd||{})?'Readarr, waiting':'Not reporting',catalog.find(c=>c.id==='readarr')?.url]];
 return <section className="page-summary" aria-labelledby="media-summary-h"><div className="page-summary__head"><h2 id="media-summary-h">Right now</h2>
  <div className="page-summary__actions"><Button variant="tonal" icon="play" href="https://jellyfin.lan" target="_blank" rel="noreferrer">Jellyfin</Button><Button variant="tonal" icon="download" href={catalog.find(c=>c.id==='sabnzbd')?.url} target="_blank" rel="noreferrer">SABnzbd</Button></div></div>
  <div className="summary-tiles">{tiles.map(([ic,l,v,sub,url])=>{const inner=<><span className="summary-tile__label"><Icon name={ic} size={18}/>{l}{url&&<Icon name="external" size={14} className="summary-tile__go"/>}</span><strong>{v}</strong><small>{sub}</small></>;return url?<a key={l} className="summary-tile summary-tile--link m3-state" href={url} target="_blank" rel="noreferrer">{inner}</a>:<div key={l} className="summary-tile">{inner}</div>})}</div></section>;
}
function StorageCard({disk,drive,compact=false,capacity=false}){
 const d=disk||{};const fresh=d.online&&d.sampled_at&&Date.now()/1000-d.sampled_at<45;const color=d.id==='scratch'?'var(--md-chart-1)':d.id==='cache'?'var(--md-chart-5)':'var(--md-chart-3)';
 return <article className={'m3-card m3-card--outlined panel storage-card '+(compact?'compact':'')} style={{'--card-accent':color}}>
 <header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="disk"/></span><div><h3>{d.name||'Storage'}</h3><p>{d.description||'Waiting for collector'}</p></div></div><Badge state={fresh?true:null} label={fresh?'Live':'Waiting'}/></header>
 {capacity&&d.id!=='parity'?<div className="storage-values"><div><small><span className="legend" style={{background:color}}/>Used</small><strong>{valid(d.used_pct)?num(d.used_pct,1):'—'}<em>%</em></strong></div><div><small>Free</small><strong>{valid(d.free_bytes)?size(d.free_bytes):'—'}</strong></div><span className="device-label">{d.device||'—'}<br/>{d.host||''}</span></div>
 :<div className="storage-values"><div><small><span className="legend read"/>Read</small><strong>{fresh?rate(d.read_bps):'—'}<em>MB/s</em></strong></div><div><small><span className="legend write"/>Write</small><strong>{fresh?rate(d.write_bps):'—'}<em>MB/s</em></strong></div><span className="device-label">{d.device||'—'}<br/>{d.host||''}</span></div>}
 {capacity&&d.id!=='parity'&&<div className="disk-saturation"><span>Now: read <b>{fresh?rate(d.read_bps):'—'} MB/s</b></span><span>write <b>{fresh?rate(d.write_bps):'—'} MB/s</b></span></div>}
 {!compact&&!capacity&&<div className="disk-saturation"><span>Busy <b>{fresh?num(d.busy_pct,1):'—'}%</b></span><span>Latency <b>{fresh?num(d.latency_ms,1):'—'} ms</b></span><span>Queue <b>{fresh?num(d.queue_depth,1):'—'}</b></span></div>}
 {capacity&&d.id==='parity'?<p className="storage-note"><Icon name="info" size={18}/>Parity has no filesystem capacity to chart. It stores no files, only parity data that can rebuild a failed data disk{drive?.cap?`. This ${drive.cap} drive protects the array and must be at least as large as its biggest data disk.`:'.'}</p>:<Chart gapSeconds={Math.max(90,(d.bucket_seconds||10)*2.5)} points={d.history||[]} keys={capacity?['used_pct']:['read_bps','write_bps']} labels={capacity?{used_pct:'Used'}:{read_bps:'Read',write_bps:'Write'}} colors={capacity?[color]:undefined} unit={capacity?'%':'MB/s'} divisor={capacity?1:1e6} height={compact?160:180}/>}
 {valid(d.used_pct)?<><Meter value={d.used_pct} label={`${size(d.used_bytes)} used`} detail={`${num(d.used_pct,1)}%`} color={color}/><footer className="storage-footer"><span>{size(d.free_bytes)} free of {size(d.size_bytes)}</span><span>{fresh&&valid(d.latency_ms)?`${num(d.latency_ms,1)} ms I/O`:'10s samples'}</span></footer></>:<footer className="storage-footer"><span>{d.id==='parity'?(drive?.cap?`${drive.cap} parity drive · ${drive.model}`:'Parity drive · no files, so no used space'):'Capacity not reported'}</span><span>{drive?`${drive.healthy===false?'Health warning':'Healthy'}${valid(drive.temp)?` · ${drive.temp} °C`:''}`:'Physical device I/O'}</span></footer>}
 {d.id==='cache'&&<CapacityForecast disk={d} fresh={fresh}/>}
 </article>
}
// Top CPU processes and active CPU hogs on the host cards (SPEC-cpu-hog-alerts-20261209 follow-up): the fleet
// probe's cpu section (hogs read from homelab-alerts' cpu-hogs.json, tops from a 1-second /proc sample). Only
// shown while the probe answer is fresh; cmdlines arrive redacted and truncated at the source, never raw.
function HostCpu({cpu,observedAt}){
 if(!cpu||!observedAt||Date.now()/1000-observedAt>=300)return null;
 const hogs=cpu.hogs||[],top=cpu.top||[];if(!hogs.length&&!top.length)return null;
 return <div className="host-cpu">{hogs.length>0&&<div className="host-cpu__hogs" role="alert" aria-label="Runaway CPU hog"><ul>{hogs.map(h=><li key={h.pid}><b>CPU hog</b><span className="mono" title={h.cmd||undefined}>{h.scope} pid {h.pid} · {h.pct}% · {h.hours} h{h.cmd?` · ${h.cmd}`:''}</span></li>)}</ul></div>}{top.length>0&&<div className="host-cpu__top"><small>Top CPU</small><ul>{top.map(t=><li key={t.pid}><b className={t.pct>=70?'warn':''}>{t.pct}%</b><span className="mono" title={`${t.scope} pid ${t.pid}`}>{t.cmd}</span></li>)}</ul></div>}</div>;}
function HostCard({name,ip,host,history,icon='server',cpu,cpuObservedAt}){const raw=host||{};const available=sourceFresh(raw);const h=available?raw:{online:raw.online};return <article className="m3-card m3-card--outlined panel host-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name={icon}/></span><div><h3>{name}</h3><p className="mono">{ip} · {h.uptime?`up ${h.uptime}`:'No uptime reading'}</p></div></div><SourceBadge source={raw}/></header><div className="host-stats"><div><small>CPU</small><strong>{num(h.cpu,1)}<em>%</em></strong></div><div><small>Memory</small><strong>{num(h.ram_pct,1)}<em>%</em></strong></div><div><small>Temperature</small><strong>{num(h.cpu_temp)}<em>°C</em></strong></div></div><Meter value={h.ram_pct} label="Memory allocated" detail={`${num(h.ram_used_gb,1)} / ${num(h.ram_total_gb,1)} GiB`} color="var(--md-custom-indigo)"/><div className="host-capacity"><Meter value={ip.endsWith('.3')?h.rootfs_pct:h.cache_pct} label={ip.endsWith('.3')?'Root filesystem':'Cache pool'} detail={ip.endsWith('.3')?`${num(h.rootfs_used_gb,1)} / ${num(h.rootfs_total_gb,1)} GiB`:`${num(h.cache_used_gb,1)} / ${num(h.cache_total_gb,1)} GB`} color="var(--md-custom-blue)"/></div><HostCpu cpu={cpu} observedAt={cpuObservedAt}/><SourceNote source={raw}/><div className="host-footer"><span><i className="tiny-dot"/>{valid(h.guests_running)&&valid(h.guests_total)?`${h.guests_running} of ${h.guests_total} guests running`:`${num(h.containers_running)} containers running`}</span><a href={ip.endsWith('.3')?(serviceUrl('pve')||'https://proxmox.lan'):(serviceUrl('unraid')||'https://nas.lan')} target="_blank" rel="noreferrer">Open host <Icon name="external" size={13}/></a></div></article>}
// Task Manager-style throughput per machine: live up/down, history chart, and data moved in the last hour / 24 h.
function NetworkPanel({network,ranges,compact=false}){
 const hosts=network?.hosts||[];const bytes=b=>b==null?'—':b>=1e12?`${num(b/1e12,2)} TB`:b>=1e9?`${num(b/1e9,1)} GB`:`${num(b/1e6)} MB`;
 const mbps=v=>v==null?'—':v>=1e9?`${num(v/1e9,2)} Gbps`:`${num(v/1e6,v<1e7?1:0)} Mbps`;
 // One host's history at a time: the rows carry every host's live rate and totals, the chart follows the selected row.
 const [pick,setPick]=useState(null);const sel=hosts.find(h=>h.id===pick)||hosts[0];
 const isLive=h=>h.online&&h.sampled_at&&Date.now()/1000-h.sampled_at<30;
 return <section className="net-section"><div className="section-heading"><h2>Host traffic</h2>{!compact&&ranges}</div>
  <div className="net-rows" role="group" aria-label="Choose a host to chart">{hosts.map(h=>{const live=isLive(h),t=h.totals||{};
   return <button type="button" key={h.id} className={'net-row m3-state'+(sel?.id===h.id?' is-selected':'')} aria-pressed={sel?.id===h.id} onClick={ev=>{const el=ev.currentTarget;morph(()=>setPick(h.id),el,'.net-history')}}>
    <span className="net-row__icon"><Icon name={h.id==='unraid'?'layers':'server'} size={22}/></span>
    <span className="net-row__body"><strong>{h.name}</strong><small>{h.link_mbps?`${num(h.link_mbps)} Mbps link`:'Link speed unknown'} · 24 h ↑ {bytes(t['24h']?.tx_bytes)} ↓ {bytes(t['24h']?.rx_bytes)}</small></span>
    <span className="net-row__now">{live?<><span>↑ {mbps(h.tx_bps)}</span><span>↓ {mbps(h.rx_bps)}</span></>:<span>{h.online===false?'Unreachable':'Waiting'}</span>}</span></button>})}</div>
  {sel&&!compact&&<article className="m3-card panel net-card net-history"><header className="panel-header"><div className="panel-title"><div><h3>{sel.name}</h3><p>Send and receive · {sel.link_mbps?`${num(sel.link_mbps)} Mbps link`:'link speed unknown'}</p></div></div><Badge state={isLive(sel)?true:sel.online===false?false:null} label={isLive(sel)?'Live':sel.online===false?'Unreachable':'Waiting'}/></header>
   <Chart points={sel.history||[]} keys={['tx_bps','rx_bps']} labels={{tx_bps:'Send',rx_bps:'Receive'}} colors={['var(--md-chart-2)','var(--md-chart-1)']} unit="Mbps" divisor={1e6} height={180} legend gapSeconds={Math.max(30,(network?.bucket_seconds||5)*3)}/>
   <div className="net-totals">{[['1h','Last hour'],['24h','Last 24 h']].map(([k,l])=>{const t=sel.totals||{};return <div key={k}><small>{l}</small><span>↑ {bytes(t[k]?.tx_bytes)} · ↓ {bytes(t[k]?.rx_bytes)}</span>{t[k]&&t[k].coverage<0.95&&<em>{Math.round(t[k].coverage*100)}% sampled</em>}</div>})}</div></article>}
 </section>}
function OffsiteCard({cb,failed}){
 const now=Date.now()/1000,age=cb?.last_success?now-cb.last_success:null;
 const ago=s=>fmtRelative(s)||'—';
 const staleSources=(cb?.sources||[]).filter(x=>x.last&&now-x.last>x.stale_h*3600);
 const state=!cb?null:cb.last_failed_start?false:(age!==null&&age>36*3600)||staleSources.length?false:cb.last_success?true:null;
 const label=!cb?(failed?'Unavailable':'Checking'):cb.running?'Uploading':cb.last_failed_start?'Last run failed':age!==null&&age>36*3600?'Stale':staleSources.length?`${staleSources.map(x=>x.label).join(', ')} stale`:cb.last_success?'Up to date':'First upload pending';
 const when=ts=>new Date(ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
 const nextDate=cb?.next_run?new Date(String(cb.next_run).replace(/^\w+ /,'')):null;const next=nextDate&&!isNaN(nextDate)?nextDate.toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'—';
 return <article className="m3-card m3-card--outlined panel recovery-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="cloud"/></span><div><h3>Off-site backup</h3><p>{cb?.destination||'Google Drive'}</p></div></div><Badge state={state} label={label}/></header>
  <strong className="recovery-value">{age!==null?ago(age):cb?.running?'In progress':'—'}</strong>
  {cb?.running&&cb.progress?.percent==null&&<div className="offsite-progress"><p className="source-note">Preparing upload: checking which files changed…</p><IndeterminateProgress label="Preparing upload"/></div>}
  {cb?.running&&cb.progress?.percent!=null&&<div className="offsite-progress"><Meter active value={cb.progress.percent} label={`Uploading ${cb.progress.phase==='proxmox'?'Proxmox backups':cb.progress.phase==='photos'?'photos':'backup'} · ${num(cb.progress.percent,1)}%`} detail={`${num(cb.progress.bytes_done/1e9)} of ${num(cb.progress.bytes_total/1e9)} GB${cb.progress.eta_s?` · about ${cb.progress.eta_s>=3600?`${Math.floor(cb.progress.eta_s/3600)} h ${Math.round(cb.progress.eta_s%3600/60)} min`:`${Math.max(1,Math.round(cb.progress.eta_s/60))} min`} left`:''}`} color="var(--md-custom-teal)"/>{cb.progress.source==='estimate'&&<p className="source-note">Estimated from data read so far.</p>}</div>}
  {cb?.sources?<ul className="offsite-sources">{cb.sources.map(x=><li key={x.tag}><span>{x.label}</span><span className={x.last&&now-x.last>x.stale_h*3600?'error':''}>{x.last?when(x.last):'No snapshot yet'}</span></li>)}</ul>:<p>Last successful upload{cb?.last_success?` · ${new Date(cb.last_success*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})}`:''}</p>}
  <p>{cb?.scope||'Photos + newest Proxmox backups'} · Proxmox job next runs {next}, Unraid daily at 4 AM</p>
  {cb?.last_failed_start&&<p className="source-note error">The run that started {cb.last_failed_start} did not finish. Check /var/lib/homelab-cloud-backup/run.log on Proxmox.</p>}
  <footer className="host-footer"><span>Encrypted with restic · 7 daily, 4 weekly, 12 monthly</span></footer></article>}
function SmartDetail({s}){
 if(!s)return null;
 const ago=h=>h<48?`${h} h`:h<24*60?`${Math.round(h/24)} days`:`${Math.round(h/24/30.4)} months`;
 const kind=s.rotational?'extended':'short',t=s[`last_${kind}`],a=s.attrs||{};
 const warn=['reallocated','pending','offline_uncorrectable','reported_uncorrectable'].filter(k=>a[k]>0);
 const test=s.running_remaining_pct!=null?`${kind} self-test running, ${s.running_remaining_pct}% left`:t?`last ${kind} test ${/without error/i.test(t.result)?'passed':String(t.result??'unknown').toLowerCase()} ${ago(t.hours_ago)} ago`:`no ${kind} test recorded`;
 return <p className="drive-smart">{s.role} · {num((s.power_on_hours||0)/8766,1)} years powered on · {test}{warn.length?<span className="error"> · {warn.map(k=>`${a[k]} ${k.replace(/_/g,' ')}`).join(', ')}</span>:null}{a.crc_errors?` · ${a.crc_errors} cable (CRC) error${a.crc_errors>1?'s':''}`:''}</p>}
function RecoveryReadiness({cb,activity,failed}){
 const rt=cb?.restore_test,now=Date.now()/1000;
 const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'—';
 const ago=t=>!t?'':fmtRelative(now-t)||'—';
 const vz=activity?.recovery?.backup?.last_success?.finished_at;
 const rows=[
  {key:'photos',label:'Photos',local:'Originals on the parity-protected array'},
  {key:'proxmox',label:'Proxmox guests',local:vz?`vzdump ${ago(vz)}`:'vzdump · unknown',localTs:vz},
  {key:'unraid',label:'Unraid appdata, flash + Private',local:'Appdata on the array; flash and Private back up off-site'},
  {key:'configs',label:'Router + host configs',local:cb?.configs_local?`Saved ${ago(cb.configs_local)}`:'Not saved yet',localTs:cb?.configs_local}];
 const src=k=>(cb?.sources||[]).find(x=>x.tag===k),chk=k=>(rt?.checks||[]).find(x=>x.key===k);
 const overall=!rt?null:rt.ok===true;
 const label=!rt?'No restore test yet':rt.ok===true?`Restore test passed ${ago(rt.finished_at)}`:rt.ok===false?'Restore test failed':'Restore test incomplete';
 const nextDate=cb?.restore_next?new Date(String(cb.restore_next).replace(/^\w+ /,'')):null;const next=nextDate&&!isNaN(nextDate)?nextDate.toLocaleDateString([],{month:'short',day:'numeric'}):null;
 const head=<div className="section-heading"><div><h2>Recovery readiness</h2><p>Newest copy of each, and whether a test restore came back intact.</p></div></div>;
 // No backup data yet (loading or failed): say so, never 'No restore test yet' or 'No snapshot yet'.
 if(!cb)return <section>{head}<article className="m3-card m3-card--outlined panel"><p className="source-note" style={{margin:0}}>{failed?'Backup status is unavailable right now. Retrying every minute.':'Checking backup status…'}</p></article></section>;
 return <section>{head}
 <article className="m3-card m3-card--outlined panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="shield"/></span><div><h3>{label}</h3><p>{rt?`Checked ${when(rt.finished_at)}`:'Runs monthly'}{next?` · next ${next}`:''} · samples pulled from Google Drive and compared with the originals</p></div></div><Badge state={overall} label={!rt?'Not tested':rt.ok===true?'Restorable':rt.ok===false?'Check':'Partial'}/></header>
 <div className="readiness-table" role="table" aria-label="Recovery readiness by source"><div className="readiness-row readiness-head" role="row"><span role="columnheader">Source</span><span role="columnheader">Local copy</span><span role="columnheader">Off-site copy</span><span role="columnheader">Restore test</span></div>
 {rows.map(r=>{const o=src(r.key),c=chk(r.key),stale=o?.last&&now-o.last>o.stale_h*3600;return <div className="readiness-row" role="row" key={r.key}><strong role="cell">{r.label}</strong><span role="cell">{r.local}</span><span role="cell" className={stale?'error':''}>{o?.last?`${when(o.last)}${stale?' · stale':''}`:'No snapshot yet'}</span><span role="cell" className={c?.ok===false?'error':''} title={c?.detail||''}>{!c?'—':c.ok===true?`Passed · ${c.files} file${c.files===1?'':'s'}`:c.ok===false?'Failed':'Could not run'}{c?.detail?<small>{c.detail}</small>:null}</span></div>})}</div>
 <p className="source-note">Full application restore drills: Memos and Open WebUI were restored and checked on Oct 20, 2026 (manual). The monthly test proves files come back intact, not that every app starts.</p>
 <p className="source-note">Not backed up off-site, by choice: the media library (movies, shows, books, audiobooks). Off-site: photos, the newest Proxmox vzdumps, Unraid appdata, flash + Private, and router + host configs.</p></article></section>}
// Agents & pi-queue card (SPEC 2026-11-19 Part 3): read-only fleet status from /api/agents (a Proxmox probe
// through the homelab-update bridge: pi-queue jobs on the agents LXC, agent systemd units, change-log entries).
// Jobs show name + model + status only - never the prompt text.
let lastAgents=null; // module-level cache (audit #2 B4): the last good queue payload survives remounts, like lastEvents
function AgentsQueue(){
 const [data,setData]=useState(lastAgents),[err,setErr]=useState(false),inflight=useRef(false);
 useEffect(()=>{let alive=true;async function get(){if(inflight.current)return;inflight.current=true;try{const r=await fetch('/api/agents',{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error();const d=await r.json();lastAgents=d;if(alive){setData(d);setErr(false)}}catch{if(alive)setErr(true)}finally{inflight.current=false}}get();const iv=setInterval(()=>{if(!document.hidden)get()},60000);const vis=()=>{if(!document.hidden)get()};document.addEventListener('visibilitychange',vis);return()=>{alive=false;clearInterval(iv);document.removeEventListener('visibilitychange',vis)}},[]);
 const q=data?.queue||{},units=data?.units||[],changes=data?.recent_changes||[];
 const running=q.running||[],pending=q.pending||[],done=q.done||[],failed=q.failed||[];
 const when=ts=>valid(ts)?new Date(ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'';
 if(!data&&!err)return <article className="m3-card m3-card--outlined panel agents-card agents-card--loading" aria-label="Agents and queue"><p className="muted" style={{margin:0}}>Collecting agent queue status…</p></article>;
 return <article className={'m3-card m3-card--outlined panel agents-card'+(data?.available===false?' agents-card--unavail':'')} aria-label="Agents and queue">
  <header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="smart_toy"/></span><div><h3>Agents & queue</h3><p>pi-queue jobs, agent units and the agent change log</p></div></div>
  <Badge state={data?.available===false?null:running.length?true:null} label={data?.available===false?'Unavailable':running.length?'Job running':'Idle'}/></header>
  {data?.available===false?<p className="source-note" style={{margin:0}}>Agent queue status is unavailable. The probe is read-only; the card fills in once the Proxmox-side <code>agents</code> command is deployed.</p>
  :<>
   <div className="agents-queue">
    <p className="ai-queue__label">pi-queue{q.paused?' · paused':''}{q.service==='active'?' · runner active':q.service==='inactive'?' · runner idle':''}</p>
    {running.map(j=><div className="agents-job" key={'r'+j.id}><span className="agents-job__dot is-run" role="img" aria-label="Running"/><div><strong>{j.name}</strong><p className="mono">{j.model} · since {when(j.started_at)||'unknown'}</p></div></div>)}
    {pending.length>0&&<><p className="ai-queue__label">Waiting ({pending.length})</p>
     {pending.map(j=><div className="agents-job" key={'p'+j.id}><span className="agents-job__dot" role="img" aria-label="Queued"/><div><strong>{j.name}</strong><p className="mono">{j.model}</p></div></div>)}</>}
    {done.length>0&&<p className="source-note">Recently done: {done.slice(0,5).map(j=>j.name).join(', ')}</p>}
    {failed.length>0&&<p className="source-note error">Recently failed: {failed.slice(0,5).map(j=>j.name).join(', ')}</p>}
    {!running.length&&!pending.length&&!done.length&&!failed.length&&<p className="muted">Queue is empty.</p>}
   </div>
   <div className="agents-units"><p className="ai-queue__label">Agent units</p>
    <div className="agents-units__list">{units.map(u=><span key={u.unit} className="agents-unit"><i className={'tiny-dot'+(u.active==='active'&&u.sub!=='dead'?'':' unknown')}/>{u.unit.replace(/\.service$/,'').replace(/\.timer$/,' (timer)')}</span>)}{!units.length&&<span className="muted">None found.</span>}</div></div>
   {changes.length>0&&<div className="agents-changes"><p className="ai-queue__label">Recent agent changes</p>
    <ul style={{margin:0,padding:0,listStyle:'none'}}>{changes.map((c,i)=><li key={i}><span className="mono">{c.ts}</span> <strong>{c.what}</strong>{c.where?` · ${c.where}`:''}</li>)}</ul></div>}
  </>}
 </article>
}
let lastEvents=null; // module-level cache (Spec C, Part D): the last good event list survives a failed refresh
function Timeline(){
 const [data,setData]=useState(lastEvents),[err,setErr]=useState(false),[filter,setFilter]=useState('all'),[more,setMore]=useState(false);
 useEffect(()=>{let alive=true,inflight=false;async function get(){if(inflight)return;inflight=true;try{const r=await fetch('/api/events',{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error();const d=await r.json();lastEvents=d;if(alive){setData(d);setErr(false)}}catch{if(alive)setErr(true)}finally{inflight=false}}get();const iv=setInterval(()=>{if(!document.hidden)get()},300000);return()=>{alive=false;clearInterval(iv)}},[]);
 const groups={all:null,updates:['update'],backups:['backup'],repairs:['repair','disk'],alerts:['alert'],changes:['deploy','change','power']};
 const icons={update:'refresh',deploy:'layers',backup:'cloud',repair:'shield',alert:'bell',power:'moon',change:'server',disk:'disk'};
 const list=(data?.events||[]).filter(e=>!groups[filter]||groups[filter].includes(e.kind));
 const merged=[],open={};for(const e of list){const m=open[e.title];if(m&&m.first-e.ts<3600){m.count++;m.first=e.ts}else{const n={...e,count:1,first:e.ts};open[e.title]=n;merged.push(n)}}  // same event within an hour merges even with others in between
 const shown=more?merged:merged.slice(0,25);const byDay=[];for(const e of shown){const d=new Date(e.ts*1000).toLocaleDateString([],{weekday:'long',month:'short',day:'numeric'});if(!byDay.length||byDay[byDay.length-1].day!==d)byDay.push({day:d,items:[]});byDay[byDay.length-1].items.push(e)}
 const time=t=>new Date(t*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
 return <section><div className="section-heading"><div><h2>What changed</h2><p>Updates, deploys, backups, repairs, alerts and power events from the last {data?.days||7} days. Shows what happened, not why; something near a problem may be unrelated.</p></div><div className="chip-row timeline-filter" role="group" aria-label="Filter changes">{Object.keys(groups).map(k=>{const on=filter===k;return <button type="button" key={k} className={'m3-chip m3-state'+(on?' has-icon':'')} aria-pressed={on} onClick={()=>setFilter(k)}>{on&&<Icon name="check" size={18}/>}{k[0].toUpperCase()+k.slice(1)}</button>})}</div></div>
 <article className="m3-card m3-card--outlined panel timeline-panel">{!data&&!err&&<p className="muted">Collecting events from Proxmox, Unraid and Homepage…</p>}{err&&!data&&<p className="source-note error">Timeline unavailable. The collector runs on Proxmox; try again in a minute.</p>}
 {data&&!merged.length&&<p className="muted">Nothing in this category in the last {data.days} days.</p>}
 {byDay.map(g=><div key={g.day} className="timeline-day"><h3>{g.day}</h3><ul>{g.items.map((e,i)=><li key={e.ts+e.title+i} className={e.ok===false?'bad':''}><span className="timeline-time mono">{time(e.ts)}</span><span className="timeline-icon"><Icon name={icons[e.kind]||'activity'} size={15}/></span><div><strong>{e.title}{e.count>1?` ×${e.count}`:''}</strong>{e.count>1&&<small>{time(e.first)}–{time(e.ts)}</small>}{e.detail&&<p>{e.detail}</p>}</div><span className="timeline-source">{e.source}</span></li>)}</ul></div>)}
 {merged.length>25&&<button className="m3-btn m3-btn--text m3-state text-button" onClick={()=>setMore(!more)}>{more?'Show fewer':`Show all ${merged.length}`}</button>}</article></section>}
function PiCard({pi,observedAt,failed,cpu}){
 const fresh=pi?.online&&observedAt&&Date.now()/1000-observedAt<300,h=fresh?pi:{};
 const up=h.uptime_s?(h.uptime_s>=86400?`${Math.floor(h.uptime_s/86400)}d ${Math.floor(h.uptime_s%86400/3600)}h`:`${Math.floor(h.uptime_s/3600)}h`):null;
 const kuma=(h.containers||[]).find(c=>c.name==='uptime-kuma'),sync=(h.containers||[]).find(c=>c.name==='nebula-sync'),smoke=(h.containers||[]).find(c=>c.name==='smokeping');
 const state=c=>!c?'—':c.state==='running'?'Running':c.state;
 return <article className="m3-card m3-card--outlined panel host-card pi-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="server"/></span><div><h3>Orange Pi Zero 2W</h3><p className="mono">192.168.0.10 · {up?`up ${up}`:'No uptime reading'}</p></div></div><Badge state={pi?fresh?true:pi.online===false?false:null:null} label={!pi?(failed?'Unavailable':'Checking'):fresh?'Online':pi.online===false?'Unreachable':'Stale'}/></header>
  <div className="host-stats"><div><small>CPU</small><strong>{num(h.cpu,1)}<em>%</em></strong></div><div><small>Memory</small><strong>{num(h.ram_pct,1)}<em>%</em></strong></div><div><small>Temperature</small><strong>{num(h.temp_c)}<em> °C</em></strong></div></div>
  <Meter value={h.ram_pct} label="Memory used" detail={`${fmtMem(h.ram_used_mb)??'—'} / ${fmtMem(h.ram_total_mb)??'—'}`} color="var(--md-custom-indigo)"/>
  <div className="host-capacity"><Meter value={h.disk_pct} label="SD card" detail={`${num(h.disk_pct)}% used`} color="var(--md-custom-blue)"/></div>
  <details className="host-more"><summary>Services and system</summary><ul className="pi-roles"><li><span>Pi-hole replica (DNS)</span><b className={h.pihole==='active'?'ok':'warn'}>{h.pihole==='active'?'Answering':h.pihole||'—'}</b></li><li><span>Uptime Kuma (alerts)</span><b className={kuma?.state==='running'?'ok':'warn'}>{state(kuma)}</b></li><li><span>nebula-sync (copies Pi-hole settings from .11)</span><b className={sync?.state==='running'?'ok':'warn'}>{state(sync)}</b></li><li><span>SmokePing (latency graphs)</span><b className={smoke?.state==='running'?'ok':'warn'}>{state(smoke)}</b></li>{h.failed_units?.length>0&&<li><span>Failed services</span><b className="warn">{h.failed_units.join(', ')}</b></li>}</ul>
  <p className="source-note mono">{h.os||'—'} · kernel {h.kernel||'—'}</p></details><HostCpu cpu={cpu} observedAt={observedAt}/>
  <div className="host-footer"><span><i className="tiny-dot"/>Failover DNS, WireGuard, Caddy HA & alerts</span><span className="speed-links"><a href={serviceUrl('pihole10')||'https://pihole2.lan/admin'} target="_blank" rel="noreferrer">Pi-hole <Icon name="external" size={13}/></a><a href="http://192.168.0.10:3001" target="_blank" rel="noreferrer">Uptime Kuma <Icon name="external" size={13}/></a><a href="https://smoke.lan" target="_blank" rel="noreferrer">SmokePing <Icon name="external" size={13}/></a><a href="https://lifeboat.lan" target="_blank" rel="noreferrer">Lifeboat <Icon name="external" size={13}/></a></span></div></article>}
// Every temperature the homelab can read, in one 24 h history (SPEC-c200-temps-20261203): the C200's own
// sensors plus the hosts and drives that were already monitored, so a warm drive and a warm CPU can be
// compared on one axis. Samples come from answers the dashboard already produces (no extra SSH, and no disk
// is woken to ask how warm it is), so a gap means a host that did not answer or a disk in standby.
const TEMP_GROUPS = {
 drives: [['c200_sda', 'C200 sda'], ['c200_sdb', 'C200 sdb'], ['unraid_sdb', 'Unraid parity (sdb)'], ['unraid_sdc', 'Unraid disk1 (sdc)'], ['unraid_sdd', 'Unraid cache (sdd)']],
 hosts: [['proxmox_cpu', 'Proxmox CPU'], ['unraid_cpu', 'Unraid CPU'], ['orangepi', 'Orange Pi'], ['c200_soc', 'C200 SoC'], ['c200_board', 'C200 Board']]
};
const TEMP_COLORS = ['var(--md-chart-1)', 'var(--md-chart-2)', 'var(--md-chart-3)', 'var(--md-chart-4)', 'var(--md-chart-5)'];
export function Temperatures({temps, range}) {
 const [group, setGroup] = useState('drives');
 const points = temps?.history || [], latest = temps?.latest || {}, keys = TEMP_GROUPS[group];
 const hours = Math.max(1, Math.round((range || 3600) / 3600));
 const reported = Object.values(latest).filter(v => v?.fresh && valid(v.temp_c)).length;
 return <section className="temps-section"><div className="section-heading"><h2>Temperatures</h2><Segmented compact label="Sensors shown" value={group} onChange={setGroup} options={[['drives', 'Drives'], ['hosts', 'Hosts']]} /></div>
  <article className="m3-card m3-card--outlined panel"><Chart points={points} keys={keys.map(([id]) => id)} labels={Object.fromEntries(keys)} colors={TEMP_COLORS} unit="°C" divisor={1} height={180} legend gapSeconds={Math.max(60, 4 * (temps?.bucket_seconds || 60))} />
   <p className="source-note">{reported ? `${reported} of ${Object.keys(latest).length} sensors answered the last sample.` : 'No temperature sample yet; the collector takes one about every minute.'} Same {hours} h range as the charts above; a gap means the host did not answer or the disk was spun down.</p></article></section>}

// CTERA C200 NAS: the Proxmox fleet probe reads its hwmon sensors (drivetemp per disk, nct7802 board, Marvell
// thermal for the SoC) about every ten minutes without spinning the disks up, so these are the box's own numbers.
export function C200Card({c200, observedAt, failed}) {
 const fresh = c200?.online && observedAt && Date.now() / 1000 - observedAt < 300, h = fresh ? c200 : {};
 const up = h.uptime_s ? (h.uptime_s >= 86400 ? `${Math.floor(h.uptime_s / 86400)}d ${Math.floor(h.uptime_s % 86400 / 3600)}h` : `${Math.floor(h.uptime_s / 3600)}h`) : null;
 return <article className="m3-card m3-card--outlined panel host-card c200-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="disk" /></span><div><h3>CTERA C200</h3><p className="mono">192.168.0.5 · {up ? `up ${up}` : 'No uptime reading'}</p></div></div><Badge state={c200 ? fresh ? true : c200.online === false ? false : null : null} label={!c200 ? (failed ? 'Unavailable' : 'No reading') : fresh ? 'Online' : c200.online === false ? 'Unreachable' : 'Stale'} /></header>
  <div className="host-stats"><div><small>sda</small><strong>{num(h.sda_temp_c)}<em> °C</em></strong></div><div><small>sdb</small><strong>{num(h.sdb_temp_c)}<em> °C</em></strong></div><div><small>Board</small><strong>{num(h.board_temp_c)}<em> °C</em></strong></div><div><small>SoC</small><strong>{num(h.soc_temp_c)}<em> °C</em></strong></div></div>
  <div className="host-capacity"><Meter value={h.disk_pct} label="/mnt/data (Btrfs RAID1)" detail={`${num(h.disk_pct)}% used`} color="var(--md-custom-blue)" /></div>
  <details className="host-more"><summary>Sensors and system</summary><ul className="pi-roles"><li><span>Memory used</span><b>{valid(h.ram_pct) ? `${num(h.ram_pct, 1)}%` : '—'}</b></li><li><span>Load (1 / 5 / 15 min)</span><b>{(h.load || []).length === 3 ? h.load.map(v => num(v, 2)).join(' / ') : '—'}</b></li></ul>
   <p className="source-note mono">OpenWrt · drivetemp, nct7802 and Marvell thermal sensors · SMART is not read from here</p></details>
  <div className="host-footer"><span><i className="tiny-dot" />Two-bay NAS · /mnt/data mirrors sda and sdb</span></div></article>}

// The C200's two drives inside the Storage > Drive health list, where Scrutiny cannot see them.
export function C200DriveRows({c200, observedAt}) {
 if (!c200) return null;
 const fresh = c200.online === true && observedAt && Date.now() / 1000 - observedAt < 300;
 return <> {[['sda', 'sda_temp_c', 'Hitachi 3 TB'], ['sdb', 'sdb_temp_c', 'HGST 3 TB']].map(([name, field, model]) => {const d=(c200.drives||{})[name]||{}, badge=fresh?({'healthy':[true,'Healthy'],warning:['warn','Warning'],failing:[false,'Failing']}[d.verdict]||[null,'Unknown']):[null,'Unknown']; return <div className="drive-row" key={`c200-${name}`}><Icon name="disk" /><div><strong>{model} (C200)</strong><p>{name} · Btrfs RAID1 mirror · CTERA C200{d.hours!=null?` · ${num(d.hours)} power-on hours`:''}</p><p className="muted">Temperature from the box's own drivetemp sensor; SMART is read hourly over SSH (never waking a spun-down disk). Scrutiny does not see this disk.</p></div><span className="mono">{num(fresh ? c200[field] : null)}°C</span><Badge state={badge[0]} label={badge[1]} /></div>})}</>;
}
// Search Router (SearXNG + Tier-0 cache, LXC 102): the dashboard probes the router's own /stats JSON
// (SPEC 2026-12-08) and stores a whitelisted snapshot in telemetry.search_router; the card renders it
// and proxies management actions (cache clear, breaker reset, test search) through /api/action.
const SR_BUDGETS={exa:2500,tavily:1000,brave:1000},SR_METERED=['exa','tavily','brave','serper'];
function srReset(until){const t=Date.parse(until||'');if(!Number.isFinite(t))return null;const s=Math.round((t-Date.now())/1000);
 if(s<=0)return 'resetting now';const h=Math.floor(s/3600),m=Math.round(s%3600/60);return h>=1?`resets in ${h} h${m?` ${m} min`:''}`:`resets in ${m} min`}
function SearchRouterCard({sr,notify}){
 const [busy,setBusy]=useState(''),[test,setTest]=useState({q:'',loading:false,result:null,error:''});
 const fresh=sourceFresh(sr||{}),month=fresh?sr.month||{}:{},providers=fresh?sr.providers_configured||[]:[],breakers=fresh?sr.tripped_breakers||[]:[],recent=fresh?sr.recent||[]:[];
 const capped={};(fresh?sr.capped||[]:[]).forEach(c=>{if(c&&c.provider)capped[c.provider]=c});
 const stats=p=>{const hit=p._cache_hit||0,miss=p._cache_miss||0,total=hit+miss;
  return{rate:total?Math.round(hit/total*100):null,hit,miss,tier0:p.tier0||0,metered:SR_METERED.reduce((n,k)=>n+(p[k]||0),0)}};
 const rows=[['Today',stats(fresh?sr.today||{}:{})],['Month',stats(month)]];
 const status=breakers.length?['warn','Breaker tripped']:fresh?[true,'Online']:[false,'Offline'];
 const act=async(key,path,body,message)=>{setBusy(key);try{const d=await postAction(path,body);notify(d.ok?message(d):d.error||'Search router did not accept that.')}catch{notify('Search router did not respond.')}finally{setBusy('')}};
 const runTest=async ev=>{ev.preventDefault();const q=test.q.trim();if(!q)return;setTest({q,loading:true,result:null,error:''});
  try{const d=await postAction('/api/action/search-test',{query:q});setTest(d.ok?{q,loading:false,result:d,error:''}:{q,loading:false,result:null,error:d.error||'Search failed.'})}
  catch{setTest({q,loading:false,result:null,error:'Search router did not respond.'})}};
 return <article className="m3-card m3-card--outlined panel sr-card" aria-labelledby="sr-title">
  <header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="bolt"/></span><div><h3 id="sr-title">Search Router</h3><p className="mono">192.168.0.13:8888 · SearXNG + Tier-0 cache</p></div></div>
   <div className="sr-head"><Badge state={status[0]} label={status[1]}/>
    <div className="sr-links"><a href="https://search.lan" target="_blank" rel="noreferrer">search.lan <Icon name="external" size={14}/></a><a href="http://192.168.0.13:8888/stats" target="_blank" rel="noreferrer">raw /stats <Icon name="external" size={14}/></a></div></div></header>
  {!fresh?<p className="sr-note"><Icon name="info" size={16}/>Stats are unavailable right now. The dashboard retries every few seconds.</p>:<>
   <div className="sr-stats">{rows.map(([label,s])=><div className="sr-stats__row" key={label}><span className="sr-stats__label">{label}</span>
    <div><small>Cache hit rate</small><strong>{s.rate===null?'—':`${s.rate}%`}</strong><em>{num(s.hit)} hit · {num(s.miss)} miss</em></div>
    <div><small>Free Tier-0</small><strong>{num(s.tier0)}</strong><em>searches</em></div>
    <div><small>Metered API</small><strong>{num(s.metered)}</strong><em>calls this period</em></div></div>)}</div>
   {providers.length>0&&<div className="sr-providers" aria-label="Provider monthly usage">{providers.map(p=>{const used=month[p]||0,hit=capped[p];return <div className="sr-provider" key={p}>
    {hit?<div className="sr-provider__plain"><span>{p}</span><span className="sr-chip is-capped"><Icon name="bolt" size={14}/>cap hit{hit.reason?` · ${hit.reason}`:''}{used>0?` · ${num(used)} this month`:''}</span></div>
     :SR_BUDGETS[p]?<Meter value={used/SR_BUDGETS[p]*100} label={p} detail={`${num(used)} / ${num(SR_BUDGETS[p])} this month`} color={used>=SR_BUDGETS[p]?'var(--md-sys-color-error)':used>=SR_BUDGETS[p]*0.8?'var(--md-custom-amber)':undefined}/>
      :<div className="sr-provider__plain"><span>{p}</span><span className="mono">{num(used)} this month · no fixed cap</span></div>}
   </div>})}</div>}
   <form className="sr-test" onSubmit={runTest}><label className="sr-test__field"><Icon name="search" size={16}/><input aria-label="Test search query" placeholder="Test a search…" maxLength={200} value={test.q} onChange={ev=>setTest(t=>({...t,q:ev.target.value}))}/></label>
    <button className="m3-btn m3-btn--filled m3-state" type="submit" disabled={test.loading||!test.q.trim()}>{test.loading?'Searching…':'Test'}</button>
    <button className="m3-btn m3-btn--tonal m3-state" type="button" disabled={busy==='clear'} onClick={()=>act('clear','/api/action/search-cache-clear',{},d=>`Cache cleared: ${num(d.result?.cleared??0)} entries dropped.`)}><Icon name="refresh" size={18}/>{busy==='clear'?'Clearing…':`Clear cache${sr.cache_entries!=null?` (${num(sr.cache_entries)})`:''}`}</button></form>
   {test.error&&<p className="sr-test__error" role="alert"><Icon name="info" size={16}/>{test.error}</p>}
   {test.result&&<div className="sr-test__result"><div className="sr-badges">
    <span className={'sr-chip '+(test.result.cache==='HIT'?'is-hit':'is-miss')}>{test.result.cache==='HIT'?'cache hit':test.result.cache==='MISS'?'cache miss':test.result.cache||'no cache state'}</span>
    <span className="sr-chip mono">{test.result.tier||'—'}</span><span className="sr-chip">{num(test.result.latency_ms)} ms</span></div>
    {test.result.results.length>0?<ul>{test.result.results.map((r,i)=><li key={i}><a href={r.url} target="_blank" rel="noreferrer">{r.title||r.url}</a></li>)}</ul>:<p className="sr-note">No results came back.</p>}</div>}
   {breakers.length>0?breakers.map((b,i)=><div className="sr-breaker" role="status" key={`${b.provider}-${i}`}><Icon name="bolt" size={18}/>
    <div><strong>{b.provider||'Provider'} breaker tripped</strong><p>{b.reason}{srReset(b.until)?` · ${srReset(b.until)}`:''}</p></div>
    <button className="m3-btn m3-btn--text m3-state" type="button" disabled={busy==='reset'} onClick={()=>act('reset','/api/action/search-breaker-reset',{provider:b.provider},()=>`${b.provider||'Provider'} breaker reset.`)}>{busy==='reset'?'Resetting…':'Reset'}</button></div>)
    :Object.keys(capped).length===0&&<p className="sr-note"><i className="tiny-dot"/>All providers ready</p>}
   {recent.length>0&&<details className="m3-disclosure sr-recent"><summary><Icon name="history" size={18}/><span>Recent queries</span><span className="count">{recent.length}</span><Icon name="down" size={18} className="m3-disclosure__chevron"/></summary>
    <ul className="sr-recent__list">{recent.map((r,i)=><li key={i}><time className="mono">{new Date(r.ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}</time>
     <span className="sr-recent__q">{r.query}</span><span className={'sr-chip '+(r.cache==='hit'?'is-hit':'is-miss')}>{r.cache==='hit'?'hit':'miss'}</span>
     <span className="sr-chip mono">{r.tier}</span><span className="mono">{num(r.results)}</span></li>)}</ul></details>}</>}
 </article>
}
function ServiceCard({service:s,data,favorite,onFavorite,row}){const state=serviceState(s,data);const stateLabel=state===null?'Unmonitored':state==='unknown'?'No reading':state==='stale'?'Stale':state==='asleep'?'PC asleep':state==='stopped'?'Stopped':state?'Online':'Unreachable';let detail=s.ip;if(s.id==='readarr'&&sourceFresh(data.media?.readarr))detail=`${num(data.media.readarr.books)} books · ${num(data.media.readarr.queue)} queued`;if(s.id==='sonarr'&&sourceFresh(data.media?.sonarr))detail=`${num(data.media.sonarr.series)} series · ${num(data.media.sonarr.queue)} queued`;if(s.id==='jellyfin'&&sourceFresh(data.media?.jellyfin))detail=`${num(data.media.jellyfin.active_streams)} active streams`;if(s.id==='sabnzbd'&&sourceFresh(data.media?.sabnzbd))detail=`${num(parseFloat(data.media.sabnzbd.speed)*1024/1e6,1)} MB/s · ${num(data.media.sabnzbd.queue)} queued`;return <article className={'service-card'+(row?' service-card--row':'')} data-id={s.id} data-group={s.group} style={{'--service-color':s.color}}>{React.createElement(s.url?'a':'div',s.url?{className:'service-link',href:s.url,target:'_blank',rel:'noreferrer'}:{className:'service-link'},<><span className="service-icon"><Icon name={s.icon} size={23}/><i className={'service-dot '+(state===true?'online':state===false?'offline':'unknown')+(state==='stale'?' stale':'')} role="img" aria-label={stateLabel} title={stateLabel}/></span><div><h3>{s.name}{state!==true&&<span className={'service-state service-state--'+(state===false?'offline':state==='stale'?'stale':'unmonitored')} aria-hidden="true"><Icon name={state===false?'link_off':state==='stale'?'sync_problem':state==='asleep'?'moon':state==='stopped'?'pause':'help'} size={14}/>{stateLabel}</span>}</h3><p>{s.desc}</p><span className={'service-address'+(detail!==s.ip?' is-live':'')}>{detail}</span></div>{s.url&&(<Icon name="external" size={15} className="launch-arrow"/>)}</>)}<button className={'pin-button '+(favorite?'pinned':'')} aria-label={`${favorite?'Unpin':'Pin'} ${s.name}`} aria-pressed={favorite} onClick={ev=>onFavorite(s.id,ev)} title={`${favorite?'Unpin':'Pin'} ${s.name}`}><Icon name="star" size={15}/></button></article>}
const activityLabels={sab_bps:'SABnzbd',rdt_bps:'Debrid',read_bps:'Scratch read',write_bps:'Scratch write',busy_pct:'Scratch busy',pressure_pct:'Host I/O pressure',await_ms:'I/O latency',queue_depth:'Queue depth'};
function ActivityPanel({activity,ranges}){
 const [metric,setMetric]=useState('throughput');const a=activity||{},r=a.latest||{},fresh=r.ts&&Date.now()/1000-r.ts<45;
 const modes={throughput:{keys:['sab_bps','rdt_bps','read_bps','write_bps'],colors:['var(--md-chart-4)','var(--md-chart-5)','var(--md-chart-1)','var(--md-chart-2)'],unit:'MB/s',divisor:1e6},busy:{keys:['busy_pct','pressure_pct'],colors:['var(--md-chart-1)','var(--md-chart-4)'],unit:'%',divisor:1},latency:{keys:['await_ms'],colors:['var(--md-chart-3)'],unit:'ms',divisor:1},queue:{keys:['queue_depth'],colors:['var(--md-chart-5)'],unit:'I/O',divisor:1}};const spec=modes[metric];
 return <section className="activity-section"><div className="section-heading"><h2>Downloads & scratch disk</h2>{ranges}</div><article className="m3-card m3-card--outlined panel activity-panel"><header className="activity-toolbar"><Segmented label="Activity metric" value={metric} onChange={setMetric} options={[['throughput','Rates'],['busy','Busy / pressure'],['latency','Latency'],['queue','Queue']]}/><Badge state={fresh?true:null} label={fresh?'Live':'Unavailable'}/></header><div className="activity-readings">{[['sab_bps','SABnzbd','MB/s',1e6],['rdt_bps','Debrid','MB/s',1e6],['busy_pct','Scratch busy','%',1],['await_ms','I/O latency','ms',1],['queue_depth','Queue depth','I/O',1],['pressure_pct','Host I/O pressure','%',1]].map(([key,label,unit,divisor])=><div key={key}><small>{label}</small><strong>{fresh&&valid(r[key])?num(r[key]/divisor,1):'—'}<em>{unit}</em></strong></div>)}</div><div className="activity-legend">{spec.keys.map((key,i)=><span key={key}><i style={{background:spec.colors[i]}}/>{activityLabels[key]}</span>)}</div><Chart points={a.history||[]} {...spec} labels={activityLabels} height={220} gapSeconds={Math.max(90,(a.bucket_seconds||10)*2.5)}/><details className="storage-explainer"><summary>Metric details</summary><p>~10s samples · 24h server history. Downloads are application rates; scratch is physical disk I/O. Host I/O pressure is the share of time at least one Proxmox task waited for I/O, averaged over 10 seconds. Latency is average completion time; queue depth is average outstanding I/O. Idle latency is unavailable. Gaps mean unavailable readings. Matching activity alone does not prove a bottleneck.</p><p>{a.history_since?`History starts ${new Date(a.history_since*1000).toLocaleString()}.`:'Waiting for samples.'}</p></details></article></section>
}
const gpuLabels={compute_pct:'Compute',render_pct:'Render',video_pct:'Video',copy_pct:'Copy',enhance_pct:'Video enhance',vram_used_mib:'VRAM used',temperature_c:'Temperature'};
const gpuColors=['var(--md-chart-1)','var(--md-chart-3)','var(--md-chart-5)','var(--md-chart-4)','var(--md-chart-2)'];
// Web search from the service search view: the homelab SearXNG behind Caddy (LXC 102 :8888, 8 Nov 2026).
const webSearchUrl=q=>`https://search.lan/search?q=${encodeURIComponent(q.trim())}`;
// Flash Smart (:8090) replaced IQ3 Flash (qwen3.8-flash-basalt) on 30 Nov 2026; the broker answers any Flash
// name with the one id it loads, and history keeps the old id. FLASH_IDS also keeps Flash out of the
// llama-server offline fallback list, which is built from modelProfiles (spec flash-smart-dashboard C2).
const FLASH_SMART='qwen3.8-flash-smart-basalt',FLASH_IQ3='qwen3.8-flash-basalt',FLASH_IDS=[FLASH_SMART,FLASH_IQ3];
const modelProfiles={
 'gemma-4-26b-a4b':{role:'Chat · reads images · 131k',speed:215}, // 2 Dec 2026: NInfer-all, QAT Q4_0 + MTP2, 131k rk8v4, experts in host RAM: short/prose ~200-225, code ~260, 40k log 214 tok/s (llama.cpp 49k was 210-222 short); /mnt/share/ai/gemma-bakeoff-20261202
 'qwen3.8-flash-smart-basalt':{role:'Smart · slower, most accurate Flash, 128k',speed:36}, // 30 Nov 2026: UD-IQ4_XS on Basalt 0.5.7 (:8090), 131,072 ctx, MTP2: ~51 tok/s short, ~35 tok/s at 12k, ~370 tok/s prompt read.
 'qwen4-35b-a3b':{role:'Qwen4 · Basalt, 524k + vision',speed:300}, // 20 Dec 2026: 524,288 ctx int8 KV, vision dynamic, ~300 tok/s
 'qwen4-35b-a3b-uncensored':{role:'Qwen4 Uncensored · abliterated, 524k',speed:300}, // 20 Dec 2026: SC117 abliterated NVFP4, same speed as stock // 5 Dec 2026: NVFP4 on Basalt (:8095, task Basalt-Qwen4), 262,144 ctx fp16 KV: decode ~269 tok/s, 93k prompt read in 14 s; the 4 Dec mainline llama.cpp b12977 build (:8094) is retired, kept stopped; /mnt/share/ai/basalt-qwen4-20261205
 'nemochonk-nano-95b':{role:'NemoChonk 95B · Basalt 3-tier, 256k',speed:55}, // 18 Dec 2026: MXFP4 on custom 3-tier NVMe/RAM2/VRAM Basalt (:8096, task Basalt-NemoChonk), 262,144 ctx fp8 KV (was 131,072 until 18 Dec 10:30):
  'muse-glimmer-1.5-30b':{role:'Muse Glimmer 30B · EXL3 4.0bpw, 256k',speed:77}, // 19 Dec 2026: EXL3 4.0bpw (:8098, task EXL3-MuseGlimmer), 262,144 ctx Q8 sysmem KV, ngram 8, ~77 tok/s short, ~3980 tok/s prefill ~53 tok/s short, ~61 follow-up, ~547 tok/s 13k prefill; /mnt/share/ai/nemochonk-nano-20261218
};
function inlineMd(text,key){
 // Bold may hold code or a link (a model writes **Unraid (`sda`)**); links only for http(s) addresses.
 const out=[];const re=/\*\*(.+?)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;let last=0,m,i=0;
 while((m=re.exec(text))){if(m.index>last)out.push(text.slice(last,m.index));const k=key+'-'+i++;out.push(m[1]!==undefined?<strong key={k}>{inlineMd(m[1],k)}</strong>:m[2]!==undefined?<code key={k}>{m[2]}</code>:<a key={k} href={m[4]} target="_blank" rel="noreferrer noopener">{m[3]}</a>);last=re.lastIndex}
 if(last<text.length)out.push(text.slice(last));return out}
function SafeMarkdown({text}){
 const blocks=[];let list=null,fence=null,table=null;
 const flush=()=>{if(list){blocks.push(list);list=null}if(table){blocks.push(table);table=null}};
 String(text).split('\n').forEach((raw,n)=>{const line=raw.trimEnd();
  if(/^\s*```/.test(line)){if(fence){blocks.push(fence);fence=null}else{flush();fence={kind:'pre',lines:[]}}return}
  if(fence){fence.lines.push(raw);return}
  if(/^\s*\|.*\|\s*$/.test(line)){if(list){blocks.push(list);list=null}const cells=line.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
   if(!table)table={kind:'table',rows:[],head:null};if(cells.every(c=>/^:?-{2,}:?$/.test(c))){if(table.rows.length===1&&!table.head)table.head=table.rows.pop()}else table.rows.push(cells);return}
  const bullet=line.match(/^\s*[-*•]\s+(.*)$/),num=line.match(/^\s*\d+[.)]\s+(.*)$/),head=line.match(/^\s*#{1,6}\s+(.*)$/);
  if(bullet||num){const kind=bullet?'ul':'ol';if(!list||list.kind!==kind){flush();list={kind,items:[]}}list.items.push((bullet||num)[1]);return}
  flush();
  if(!line.trim()){blocks.push({kind:'gap'});return}
  if(head){blocks.push({kind:'h',text:head[1].replace(/\*\*/g,'')});return}
  const prev=blocks[blocks.length-1];if(prev&&prev.kind==='p')prev.lines.push(line);else blocks.push({kind:'p',lines:[line]});
 });if(fence)blocks.push(fence);flush();
 return <>{blocks.filter(b=>b.kind!=='gap').map((b,i)=>b.kind==='h'?<h4 key={i}>{b.text}</h4>
  :b.kind==='pre'?<pre key={i} className="md-pre"><code>{b.lines.join('\n')}</code></pre>
  :b.kind==='table'?<TableScroll key={i}><table className="md-table">{b.head&&<thead><tr>{b.head.map((c,k)=><th key={k}>{inlineMd(c,i+'h'+k)}</th>)}</tr></thead>}<tbody>{b.rows.map((r,k)=><tr key={k}>{r.map((c,j)=><td key={j}>{inlineMd(c,i+'-'+k+'-'+j)}</td>)}</tr>)}</tbody></table></TableScroll>
  :b.kind==='p'?<p key={i}>{b.lines.map((l,k)=><React.Fragment key={k}>{k>0&&<>{'\n'}<br/></>}{inlineMd(l,i+'-'+k)}</React.Fragment>)}</p>
  :React.createElement(b.kind,{key:i},b.items.map((it,k)=><li key={k}>{inlineMd(it,i+'-'+k)}</li>)))}</>}
async function postAction(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Dashboard-Action':'1'},body:JSON.stringify(body||{})});let d={};try{d=await r.json()}catch{}return {ok:r.ok&&d.ok!==false,...d}}
// One power control for the gaming PC: shows its state and Wake (one tap) or Sleep (confirm; second confirm if the GPU is busy).
function PcPowerControl({pc,ask,notify,compact=false}){
 const online=sourceFresh(pc),known=online||pc?.online===false;
 const [sending,setSending]=useState(false);
 // Launcher shortcut "Wake PC" calls this through window.__homelabShortcut (it goes through the page, so the
 // same-origin action guard still applies). Ref, not a dependency: the clock re-renders App every second.
 const wakeRef=useRef();wakeRef.current=()=>{if(online){notify('The Gaming PC is already on.');return}wake()};
 useEffect(()=>{const f=()=>wakeRef.current();window.__homelabWake=f;return()=>{if(window.__homelabWake===f)window.__homelabWake=null}},[]);
 async function wake(){setSending(true);try{const d=await postAction('/api/action/wake-pc');notify(d.ok?(d.already?(d.cancelled_sleep?'The PC is on. Its sleep countdown was cancelled.':'The PC is already on.'):'Wake signal sent. From sleep, the models are back in about 30 s.'):'The wake signal could not be sent.')}catch{notify('The wake signal could not be sent.')}finally{setSending(false)}}
 function sleep(force){return async()=>{try{const d=await postAction('/api/action/sleep-pc',{force});
  if(d.ok){ask(null);notify(d.already?(d.action==='already asleep'?'The PC is already asleep.':'The PC is already going to sleep.'):'The PC shows a 60-second warning, then sleeps.')}
  else if(d.busy)ask({type:'pc',icon:'moon',title:`The GPU is busy (${d.gpu}%)`,text:'A game or model may be running. Put the PC to sleep anyway?',confirmLabel:'Sleep anyway',run:sleep(true)});
  else{ask(null);notify(d.error||'The PC did not accept the request.')}}catch{ask(null);notify('Could not reach the gaming PC.')}}}
 const askSleep=()=>ask({type:'pc',icon:'moon',title:'Put the gaming PC to sleep?',text:'It shows a 60-second warning on screen first. Wake PC brings it back.',confirmLabel:'Sleep PC',run:sleep(false)});
 return <div className={'pc-power'+(compact?' compact':'')} role="group" aria-label="Gaming PC power">
  <span className={'pc-dot '+(online?'on':known?'off':'unknown')}/><span className="pc-label"><strong>Gaming PC</strong><small>{online?'Online':known?'Offline or asleep':'Checking…'}</small></span>
  {online?<button className="m3-btn m3-btn--tonal m3-state secondary-button" onClick={askSleep}><Icon name="moon" size={16}/>Sleep PC</button>
   :<button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={sending||!known} onClick={wake}><Icon name="power_settings_new" size={16}/>{sending?'Sending…':'Wake PC'}</button>}</div>}
function LocalAI({ai,gpu,live:liveFeed,queue,liveErr,queueErr,power,ask,notify,refreshQueue}){
 // Gaming-mode pause + GPU-lease release (SPEC 2026-11-19 Parts 2 & 1): both act through the dashboard's action
 // guard and always open a confirm dialog first. The pause state rides the /api/ai/queue poll (manual_paused /
 // manual_pause_since / game_paused from the broker's lease snapshot), so it needs no extra route.
 const paused=queue?.manual_paused===true,pauseSince=queue?.manual_pause_since,gamePaused=queue?.game_paused===true,job=queue?.job;
 const [pausing,setPausing]=useState(false),[releasing,setReleasing]=useState(false),[unloading,setUnloading]=useState(false);
 const qErr=d=>typeof d?.error==='string'?d.error:d?.error?.message||null;
 const qWho=x=>{const people=[queue?.holder,...(queue?.queue||[])].filter(Boolean);const n=queueClients[x?.client]||x?.client||'a session';return people.filter(y=>y.client===x?.client).length>1&&x?.session?`${n} · …${String(x.session).slice(-4)}`:n};
 const who=qWho;
 async function runPause(v){window.dispatchEvent(new Event('homelab-ai-action'));setPausing(true);try{const d=await postAction('/api/action/ai-pause',{paused:v});ask(null);if(d.ok)notify(v?'AI paused: models unloaded, requests held until you resume.':'Local AI is running again.');else notify(qErr(d)||'The pause state could not be set.');refreshQueue?.()}catch{ask(null);notify('The pause state could not be set.');}finally{setPausing(false)}}
 function togglePause(){const v=!paused;ask({type:'ai-pause',icon:v?'pause':'play_arrow',title:v?'Unload models & pause AI?':'Resume Local AI?',text:v?'Unloads any model in RTX 5070 Ti VRAM and holds incoming pi, Pocket and Open WebUI requests until you resume. Useful before launching a game.':'Allows pi, Pocket and Open WebUI requests to load models on the gaming PC again.',confirmLabel:v?'Pause AI · Free VRAM':'Resume AI',run:()=>runPause(v)})}
 async function runUnload(){window.dispatchEvent(new Event('homelab-ai-action'));setUnloading(true);try{const d=await postAction('/api/action/ai-unload',{});ask(null);if(d.ok){const u=d.unloaded||{};const vals=Object.values(u);const failed=Object.entries(u).filter(([,v])=>v==='failed').map(([k])=>k);notify(failed.length?`Unload finished with errors (${failed.join(', ')}).`:vals.length&&vals.every(v=>v==='unreachable')?'Gaming PC engines unreachable (PC asleep or off).':'All AI engines unloaded — RAM & VRAM free.');}else notify(qErr(d)||'The engines could not be unloaded.');refreshQueue?.()}catch{ask(null);notify('The engines could not be unloaded.');}finally{setUnloading(false)}}
 function confirmUnload(){ask({type:'ai-unload',icon:'bolt',title:'Unload all AI models?',text:'Frees RTX 5070 Ti VRAM and system RAM across all 5 engines without pausing Local AI. Incoming requests can still load a model later.',confirmLabel:'Unload all',run:runUnload})}
 async function runRelease(force,h){window.dispatchEvent(new Event('homelab-ai-action'));setReleasing(true);try{const d=await postAction('/api/action/ai-queue-release',force?{session:h.session,force:true}:{});ask(null);if(d.ok&&d.released===false)notify(d.reason?'The lease could not be released: '+d.reason+'.':'The lease could not be released.');else if(d.ok)notify('GPU lease released.');else notify(qErr(d)||'The lease could not be released.');refreshQueue?.()}catch{ask(null);notify('The lease could not be released.');}finally{setReleasing(false)}}
 function askRelease(h){const force=h.state==='working';ask({type:force?'ai-queue-force':'ai-queue',icon:force?'warning':'bolt',title:force?'Force-release active GPU lease?':'Release GPU lease?',text:force?`${qWho(h)} is working right now. Releasing it lets another session interrupt it and swap the GPU mid-turn.`:`${qWho(h)} is not mid-turn, so the lease can go now: the next waiting session can start, and the released session keeps running normally on its next turn.`,confirmLabel:force?'Force release':'Release lease',run:()=>runRelease(force,h)})}
 const web=ai?.webui||{},pc=ai?.desktop||{},live=sourceFresh(pc),webLive=sourceFresh(web);
 // KV-streaming llama-server (:8092, 18 Nov 2026) serves the 27B; Basalt (:8093, 25 Nov 2026, a /health API) serves Inkling 2 Mini.
 const kvs=ai?.kv||{},kvLive=sourceFresh(kvs),kvItems=(kvs.models||[]).map(m=>({...m,engine:'kvllama'}));
 // Qwen4-35B-A3B on Basalt (:8095, task Basalt-Qwen4, 5 Dec 2026): one model, the same /health shape as Inkling.
 const q4s=ai?.qwen4||{},q4Live=sourceFresh(q4s),q4Items=ai?.qwen4?[{id:q4s.model||'qwen4-35b-a3b',engine:'q4basalt',state:q4Live?(q4s.loaded?'loaded':'unloaded'):'unknown',context_tokens:q4s.context_tokens??null}]:[];
 // Flash Smart (:8090, 30 Nov 2026): Basalt's second server, one model, the same /health shape. A
 // missing source gives no row; a stale one keeps its row and the Unavailable badge (spec C1).
 const flas=ai?.flash||{},flLive=sourceFresh(flas),flItems=ai?.flash?[{id:flas.model||FLASH_SMART,engine:'basalt',state:flLive?(flas.loaded?'loaded':'unloaded'):'unknown',context_tokens:flas.context_tokens??null}]:[];
 const nemos=ai?.nemo||{},nemoLive=sourceFresh(nemos),nemoItems=ai?.nemo?[{id:nemos.model||'nemochonk-nano-95b',engine:'nemobasalt',state:nemoLive?(nemos.loaded?'loaded':'unloaded'):'unknown',context_tokens:nemos.context_tokens??null}]:[];
  const glims=ai?.glimmer||{},glimLive=sourceFresh(glims),glimItems=ai?.glimmer?[{id:glims.model||'muse-glimmer-1.5-30b',engine:'glimmerexl3',state:glimLive?(glims.loaded?'loaded':'unloaded'):'unknown',context_tokens:glims.context_tokens??null}]:[];
 const llamaItems=(pc.models||(live?[]:Object.keys(modelProfiles).filter(id=>!FLASH_IDS.includes(id)).map(id=>({id,state:'unknown',context_tokens:null})))).filter(m=>!kvItems.some(k=>k.id===m.id)&&!q4Items.some(k=>k.id===m.id)&&!flItems.some(k=>k.id===m.id)&&!nemoItems.some(k=>k.id===m.id)&&!glimItems.some(k=>k.id===m.id));
 const items=[...llamaItems,...kvItems,...q4Items,...flItems,...nemoItems,...glimItems];
 const fresh=m=>m.engine==='kvllama'?kvLive:m.engine==='q4basalt'?q4Live:m.engine==='basalt'?flLive:m.engine==='nemobasalt'?nemoLive:m.engine==='glimmerexl3'?glimLive:live,canChat=m=>fresh(m)&&webLive&&m.state!=='failed';
 // "PC unavailable" must not be driven by llama-server alone: the KV router and the Basalt servers are separate
 // servers on the same PC that can be up while llama-server is down (game-watch, the llm-router stopped).
 // Reachable = any engine answers fresh.
 const anyEngine=live||kvLive||q4Live||flLive||nemoLive||glimLive;
 const pcOnline=pcOnlineOf(ai);
 const pcOffSignal=ai?.pc===undefined?(pc.online===false):(ai.pc?.online===false);
 const pcStatus=pcOffSignal?'Gaming PC unavailable':'llama-server offline';
 const labels={loaded:'Loaded',unloaded:'Loads on demand',loading:'Loading',unloading:'Unloading',sleeping:'Idle · unloaded',failed:'Failed',unknown:'Unknown'};
 const loaded=items.filter(m=>fresh(m)&&m.state==='loaded'),others=items.filter(m=>!(fresh(m)&&m.state==='loaded'));
 const chat=id=>`${serviceUrl('openwebui')||'https://ai.lan'}/?model=${encodeURIComponent(id)}`;
 const speed=m=>{const profile=modelProfiles[m.id];const g=liveFeed&&'is_active' in liveFeed?liveFeed:pc;/* the 2 s live feed beats the 10 s storage snapshot (7 Nov) */const isLiveGen=g?.is_active&&g?.active_model===m.id&&valid(g?.active_speed);return isLiveGen?`${Number(g.active_speed).toFixed(1)} tok/s ${g?.is_recent?'recent':'live'}`:valid(profile?.speed)?`${profile.speed.toFixed(1)} tok/s recorded`:null};
 const facts=m=>[speed(m),valid(m.context_tokens)?`${num(m.context_tokens)} tokens context${!fresh(m)?' · last seen':''}`:null].filter(Boolean).join(' · ');
 // Flash sizes its RAM expert tier once, at load time (spec dashboard-flash-ram-tier, 16 Dec 2026): a load made while a
 // game or browser held the RAM keeps that small tier until the engine reloads, and decode drops from ~50 to ~30 tok/s.
 // The collector caches the tier (from the engine's log) and the PC's free RAM (from its exporter); both stay null when
 // the PC is asleep, so the card says nothing rather than guessing.
 const ram=ai?.ram||{},ramLow=ram.flash_ram_low===true,RAM_LOW_HINT='Loaded with low PC RAM — unload/reload after freeing RAM for full speed';
 const ramPill=m=>{if(m.engine!=='basalt'||!flLive)return null;
  const tier=valid(ram.flash_ram_tier_gib)?Number(ram.flash_ram_tier_gib):null,free=valid(ram.pc_ram_free_gib)?Number(ram.pc_ram_free_gib):null;
  if(flas.loaded)return valid(tier)?<span className={'ai-ram'+(ramLow?' ai-ram--low':'')} title={ramLow?RAM_LOW_HINT:'The RAM expert tier Basalt sized when Flash loaded; it stays fixed until the engine reloads.'}>{ramLow&&<Icon name="warning" size={14}/>}{`RAM tier ${num(tier,1)} GiB`}{ramLow?' · low':''}</span>:null;
  return valid(free)?<span className="ai-ram" title="Free system RAM on the gaming PC now. Flash sizes its RAM tier from this when it loads.">{`PC ${num(free,1)} GiB free`}</span>:null};
 const modelRow=m=><article className="m3-card panel ai-model ai-model--row" key={m.id}><div className="ai-model-title"><div><h3>{PC_MODEL_NAMES[m.id]||m.id}</h3><p className="ai-role">{[modelProfiles[m.id]?.role,facts(m)].filter(Boolean).join(' · ')}</p></div>{ramPill(m)}<Badge state={fresh(m)&&m.state==='failed'?false:null} label={fresh(m)?(labels[m.state]||'Unknown'):'Unavailable'}/></div>
  {canChat(m)?<a className="m3-btn m3-btn--text m3-state text-button" href={chat(m.id)} target="_blank" rel="noreferrer" onClick={()=>window.dispatchEvent(new Event('homelab-ai-action'))}>Open chat <Icon name="external" size={16}/></a>:<button className="m3-btn m3-btn--text m3-state text-button" disabled>{fresh(m)?'Web UI unavailable':'PC unavailable'}</button>}</article>;
 return <section className="local-ai-section">
  <div className="ai-tasks">
   <article className="ai-task ai-task--chat" aria-labelledby="ai-chat-heading">
    <div className="ai-task__head"><span className="ai-task__icon"><Icon name="forum" size={24}/></span><div><h2 id="ai-chat-heading">Chat with a model</h2><p>Desktop models on the Gaming PC, in Open WebUI</p></div></div>
    {loaded.map(m=><div className="ai-model is-featured" key={m.id}><div className="ai-model-title"><div><span className="ai-featured__badge">Loaded now</span><h3>{PC_MODEL_NAMES[m.id]||m.id}</h3>{modelProfiles[m.id]&&<p className="ai-role">{modelProfiles[m.id].role}</p>}<p className="ai-facts">{facts(m)}</p>{ramPill(m)}{m.engine==='basalt'&&flLive&&ramLow&&<p className="ai-ram__hint">{RAM_LOW_HINT}</p>}</div></div>
     {canChat(m)?<a className="m3-btn m3-btn--filled m3-state" href={chat(m.id)} target="_blank" rel="noreferrer" onClick={()=>window.dispatchEvent(new Event('homelab-ai-action'))}>Open chat <Icon name="external" size={18}/></a>:<button className="m3-btn m3-btn--filled m3-state" disabled>Web UI unavailable</button>}</div>)}
    {live&&!loaded.length&&<p className="ai-task__note">No model is loaded. Choosing one in Open WebUI loads it (about 30 s).</p>}
    {/* Spec A item 1: drop the llama-server offline note when another engine is serving (the card still shows the loaded/other models from those engines). */}
    {!live&&!anyEngine&&<p className="ai-task__note ai-offline" role="status"><strong>{pcStatus}.</strong> It may be off, asleep, or its model server stopped. Wake it to chat; status checks resume automatically.</p>}{liveErr&&<p className="source-note warning" role="status">Live readings (tokens/s) are unavailable: the dashboard could not reach the engine poll.</p>}
    {pcOnline&&others.length>0&&<details className="ai-others"><summary>Other models <span className="count">{others.length}</span><Icon name="down" size={20} className="ai-others__chevron"/></summary><div className="ai-model-list">{others.map(modelRow)}</div><p className="source-note">One desktop model loads at a time. Opening a chat with another model switches to it.</p></details>}
    {(paused||gamePaused)&&<div className={'ai-pause-banner'+(paused?' is-manual':'')} role="status">{paused?<><Icon name="pause" size={22}/><div><strong>Paused for gaming from the dashboard.</strong><p>Models are unloaded from the RTX 5070 Ti and incoming pi, Pocket and Open WebUI requests are held.{valid(pauseSince)?` Paused ${new Date(pauseSince*1000).toLocaleTimeString()}.`:''} Resume when you're done.</p></div></>:<><Icon name="sports_esports" size={22}/><div><strong>A game is running on the Gaming PC.</strong><p>game-watch paused the model server, so the GPU is free for the game. It comes back when the game closes.</p></div></>}</div>}
    {/* One compact GPU bar (design review 2026-11-27): who holds the card, who waits, what you can do about it. */}
    {queue&&<div className={'ai-queue-bar m3-state'+(queue.holder?' has-holder':'')} role="status">
     <Icon name="bolt" size={18}/>
     <span className="ai-queue-bar__who">{job?`GPU job ${job.id} · ${dur(queue.holder?.hold_s)} of ${dur(job.timeout_s)}`:queue.holder?who(queue.holder):'The GPU is free'}</span>
     <span className="ai-queue-bar__state">{job?'job running':queue.holder?(queue.holder.state==='working'?'working':queue.holder.state==='waiting'?'waiting on you':`idle ${dur(queue.holder.idle_s)}`):queue.enabled?(queue.queue?.length?`${queue.queue.length} waiting`:'No one waiting'):'Queue off: requests run as they arrive'}</span>
     {queue.enabled&&queue.queue?.length>0&&<span className="ai-queue-bar__wait">{queue.queue.length} waiting</span>}
     {queue.holder&&!job&&<button className="m3-btn m3-btn--text m3-state text-button" disabled={releasing} onClick={()=>askRelease(queue.holder)}>{queue.holder.state==='working'?'Force release':'Release lease'}</button>}
    </div>}
    <div className="ai-task__actions">{power}<button className={'m3-btn m3-btn--tonal m3-state secondary-button ai-pause-toggle'+(paused?' is-paused':'')} onClick={togglePause} disabled={pausing||unloading||!queue||(!pcOnline&&!paused)} title={paused?'Resume Local AI':!pcOnline?'The gaming PC is asleep or off':'Free the GPU for gaming'}>{paused?'Resume AI':'Pause AI · Free VRAM'}</button><button className="m3-btn m3-btn--tonal m3-state secondary-button ai-unload-all" onClick={confirmUnload} disabled={unloading||pausing||!pcOnline} title={!pcOnline?'The gaming PC is asleep or off':'Free VRAM and system RAM without pausing AI'}>{unloading?'Unloading…':'Unload all'}</button><span className="ai-task__links"><a className="m3-btn m3-btn--text m3-state text-button ai-launch" href={serviceUrl('openwebui')||'https://ai.lan'} target="_blank" rel="noreferrer">Open WebUI <Icon name="external" size={16}/></a></span></div>
    <SourceNote source={web}/>
   </article>
   <AskQwen gpu={gpu} ai={ai} task/>
  </div>
  {!pcOnline&&items.length>0&&<details className="ai-history"><summary><Icon name="schedule" size={20}/>Recorded benchmarks · {items.length} {items.length===1?'model':'models'} <span className="ai-history__hint">from the last time the PC was online</span><Icon name="down" size={20} className="ai-history__chevron"/></summary><div className="ai-model-list">{items.map(modelRow)}</div></details>}
  {!items.length&&<div className="m3-card panel ai-empty">{live?'No models reported.':'Waiting for model status.'}</div>}
  {!queue&&queueErr&&<p className="source-note warning" role="status">GPU session queue: the probe could not be reached. It retries on its own.</p>}
  <details className="m3-disclosure"><summary><Icon name="info" size={20}/><span>Connection details</span><Icon name="down" size={20} className="m3-disclosure__chevron"/></summary><div className="m3-disclosure__body"><p>Model status: 192.168.0.12:8080 · llama.cpp · {live?'Online':'Unavailable'}; 192.168.0.12:8092 · llama.cpp KV streaming (27B) · {kvLive?'Online':'Unavailable'}; 192.168.0.12:8095 · Basalt (Qwen4 35B) · {q4Live?'Online':'Unavailable'}; 192.168.0.12:8090 · Basalt (Flash Smart) · {flLive?'Online':'Unavailable'}; 192.168.0.12:8096 · Basalt (NemoChonk 95B) · {nemoLive?'Online':'Unavailable'}; 192.168.0.12:8098 · EXL3 (Muse Glimmer 30B) · {glimLive?'Online':'Unavailable'}. Chats go through the GPU broker (192.168.0.2), which gives the GPU to whichever engine is asked for. {pc.last_success_at?`Last read ${new Date(pc.last_success_at*1000).toLocaleTimeString()}.`:''} Context values show server settings. Live speeds are a rolling 5-second average during generation; recorded speeds are earlier benchmarks. Quick ask runs Nemotron Bolt E4B on the Unraid A310 (loads in ~10 s), separately from the Gaming PC.</p><SourceNote source={pc}/></div></details>
 </section>
}

// Gaming PC GPU (RTX 5070 Ti): server history from the storage collector (always recorded, 10 s samples, 24 h retention);
// the 2 s ping to /api/ai/live only feeds the big live readings at the top.
const pcGpuColors=['var(--md-chart-1)'],pcGpuMetrics={power:['power_w','Power','W'],cpu:['cpu_w','CPU power','W'],temperature:['temperature_c','Temperature','°C'],load:['utilization_pct','GPU load','%'],vram:['vram_used_mib','VRAM','GiB']};
// NVML clocks event reasons (nvml.h nvmlClocksEventReason*): the driver's bitmask for what is holding the clocks down.
// 0 means nothing is limiting them. A bit this table does not know is shown as hex, so a rare reason is never hidden.
const gpuClockReasons=[[0x1,'idle'],[0x2,'application clock setting'],[0x4,'power limit'],[0x8,'hardware slowdown'],[0x20,'thermal (software)'],[0x40,'thermal (hardware)'],[0x80,'power brake'],[0x100,'display clock'],[0x400,'reliability policy']];
const clockReasonText=v=>{if(!valid(v))return null;const n=Math.trunc(Number(v));if(n<0||n>0xffffffff)return null;
 const words=gpuClockReasons.filter(([bit])=>n&bit).map(([,word])=>word);if(!words.length)return n===0?'none (full speed)':`0x${n.toString(16)}`;
 const known=gpuClockReasons.reduce((mask,[bit])=>mask|bit,0),other=n&~known;
 return words.join(' · ')+(other?` · 0x${other.toString(16)}`:'')};
// Request history (30 Oct 2026): one row per generation request through the GPU broker, speeds from the engines' own timings.
const engineName={llama:'NInfer · Gemma',kvllama:'llama-server · KV streaming',q4basalt:'Basalt · Qwen4',inkbasalt:'Basalt · Inkling',basalt:'Flash Smart',nemobasalt:'Basalt · NemoChonk',glimmerexl3:'EXL3 · Muse Glimmer'},swapName={'unload-q4basalt':'Unloaded Qwen4','load-q4basalt':'Loaded Qwen4','unload-inkbasalt':'Unloaded Inkling','load-inkbasalt':'Loaded Inkling','unload-basalt':'Unloaded Flash Smart','load-basalt':'Loaded Flash Smart','unload-nemobasalt':'Unloaded NemoChonk','load-nemobasalt':'Loaded NemoChonk','unload-glimmerexl3':'Unloaded Muse Glimmer','load-glimmerexl3':'Loaded Muse Glimmer','unload-kvllama':'Unloaded 27B','unload-llama+unload-kvllama':'Unloaded Gemma + 27B','unload-llama':'Unloaded Gemma','game':'Refused: game running',failed:'Switch failed',loop:'Stopped by loop guard'};
// Sideways-scrolling table (18 Nov 2026): fades an edge only while there is more to scroll that way. Measured, so it
// works on any card colour (the old CSS cover gradients assumed one background and showed as bands on the others).
function TableScroll({children}){
 const ref=useRef(null),[edge,setEdge]=useState('');
 useEffect(()=>{const el=ref.current;if(!el)return;
  const upd=()=>{const max=el.scrollWidth-el.clientWidth;setEdge((max>1&&el.scrollLeft>1?' fade-l':'')+(max>1&&el.scrollLeft<max-1?' fade-r':''))};
  upd();el.addEventListener('scroll',upd,{passive:true});const ro=typeof ResizeObserver==='function'?new ResizeObserver(upd):null;
  if(ro){ro.observe(el);if(el.firstElementChild)ro.observe(el.firstElementChild)}
  return()=>{el.removeEventListener('scroll',upd);ro&&ro.disconnect()}},[]);
 return <div ref={ref} className={'table-scroll'+edge}>{children}</div>}
const secs=v=>valid(v)?(v<10?`${num(v,1)} s`:`${num(v)} s`):'—';
// GPU queue card: friendly client names (broker CLIENTS), human durations.
const queueClients={'192.168.0.21':'pi (agents)','192.168.0.16':'Open WebUI','192.168.0.4':'Ask AI · Unraid','192.168.0.3':'Proxmox','192.168.0.2':'Dashboard','127.0.0.1':'Dashboard'};
const webuiUrl=serviceUrl('openwebui')||'https://ai.lan';
const dur=v=>!valid(v)?'—':v<90?`${Math.round(v)} s`:v<3600?`${Math.round(v/60)} min`:`${Math.floor(v/3600)} h${Math.round(v%3600/60)?` ${Math.round(v%3600/60)} min`:''}`;
// Request history (redesigned 18 Nov 2026, Ryan): one card per engine for the week, then recent requests grouped into
// sessions (same model, no gap over 10 min; built by ai_history.sessions_of), each a disclosure with its requests.
// Combined swaps the table does not name ('unload-kvllama+load-basalt') read part by part.
const swapLabel=w=>swapName[w]||String(w).split('+').map(p=>swapName[p]||p.replace(/^(un)?load-/,(x,u)=>u?'Unloaded ':'Loaded ').replace(/Loaded (\S+)$/,(x,e)=>'Loaded '+(ENGINE_INFO[e]?.[0]||e)).replace(/Unloaded (\S+)$/,(x,e)=>'Unloaded '+(ENGINE_INFO[e]?.[0]||e))).join(' · ');
const ENGINE_INFO={kvllama:['27B models','Qwen3.8 27B · Heretic · KV streaming'],q4basalt:['Qwen4 35B','Basalt · NVFP4 · 262k · ~270 tok/s · since 5 Dec'],basalt:['Flash Smart','UD-IQ4_XS · MTP2 · 131k · since 30 Nov'],nemobasalt:['NemoChonk 95B','Basalt 3-tier · MXFP4 · 256k · ~55 tok/s · since 18 Dec'],glimmerexl3:['Muse Glimmer 30B','EXL3 4.0bpw · Q8 sysmem · 256k · ~77 tok/s · since 19 Dec'],llama:['Gemma 4 26B','NInfer · QAT Q4_0 · MTP2 · 131k · since 2 Dec']};
Object.assign(ENGINE_INFO,{strata:['Qwen3.8 Flash (Strata)','retired 27 Nov'],coder:['Qwen3.8 Coder (Strata)','retired 27 Nov'],inkllama:['Inkling 2 Mini (NInfer)','retired 25 Nov'],inkbasalt:['Inkling 2 Mini (Basalt)','retired 18 Dec']});  // history keeps 90 days of retired engines
const ENGINE_ORDER=['kvllama','q4basalt','llama','basalt','nemobasalt','glimmerexl3'];
const clock=(ts,sec)=>new Date(ts*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit',...(sec?{second:'2-digit'}:{})});
const kTok=n=>fmtTokens(n)||'—';
function sessionTime(g){const d=new Date(g.start*1000),today=new Date().toDateString()===d.toDateString();
 const day=today?'':d.toLocaleDateString([],{weekday:'short'})+' ';
 return g.end-g.start<60?`${day}${clock(g.start)}`:`${day}${clock(g.start)}–${clock(g.end)}`}
function requestLine(r,minPrompt){
 if(!r.ok)return r.swap==='loop'?'Stopped: it repeated one tool step':r.status&&r.status!==200?`Failed (error ${r.status})`:'Failed (no answer)';
 const read=valid(r.prompt_n)?(r.prompt_n>=minPrompt&&valid(r.prompt_tps)?`${num(r.prompt_n)} tok read at ${num(r.prompt_tps)}/s`:`${num(r.prompt_n)} new tok`):null;
 const wrote=valid(r.gen_n)?`${num(r.gen_n)} tok${valid(r.gen_tps)?` at ${num(r.gen_tps)}/s`:''}`:null;
 return [read,wrote].filter(Boolean).join(' → ')||'—'}
function AiHistoryPanel({history:h}){
 const [shown,setShown]=useState(8);
 const engines=ENGINE_ORDER.filter(e=>h?.engines?.[e]).concat(Object.keys(h?.engines||{}).filter(e=>!ENGINE_ORDER.includes(e))).map(e=>[e,h.engines[e]]);
 const sessions=h?.sessions||[],minPrompt=h?.min_prompt||500;
 return <section className="ai-history"><div className="section-heading"><div><h2>Request history</h2><p>Every request through the GPU broker (Open WebUI, pi, Ask), with the engines' own speeds.</p></div></div>
  {!engines.length&&!sessions.length?<p className="m3-empty-note"><Icon name="monitoring" size={20}/>No requests recorded yet. They appear here as soon as something uses a local model.</p>:<>
  <h3 className="ai-history__sub">Last 7 days</h3>
  <div className="ai-eng-grid">{engines.map(([e,x])=>{const [title,sub]=ENGINE_INFO[e]||[engineName[e]||e,''];
   return <article className="m3-card panel ai-eng" key={e}><header><h4>{title}</h4>{sub&&<span>{sub}</span>}</header>
    <div className="ai-eng__stats"><div><strong>{valid(x.gen_tps)?num(x.gen_tps):'—'}</strong><span>tok/s writing</span></div><div><strong>{valid(x.prompt_tps)?num(x.prompt_tps):'—'}</strong><span>tok/s reading</span></div></div>
    <p className="ai-eng__meta">{num(x.requests)} {x.requests===1?'request':'requests'}{x.failed?<> · <span className="error">{x.failed} failed</span></>:null}{valid(x.draft_pct)?` · ${num(x.draft_pct)}% drafts accepted`:''}{x.swaps?` · ${x.swaps} ${x.swaps===1?'swap':'swaps'} (${secs(x.swap_s)})`:''}{(x.models||[]).includes(FLASH_IQ3)?' · includes Flash IQ3 before 30 Nov':''}</p></article>})}</div>
  {sessions.length>0&&<><h3 className="ai-history__sub">Recent sessions</h3>
  <p className="ai-history__hint">Requests to the same model with no gap over 10 minutes. Prompt counts only new tokens, since a follow-up reuses the cached conversation, so read speed shows for reads of {num(minPrompt)}+ tokens.</p>
  <div className="ai-sess-list">{sessions.slice(0,shown).map(g=>{const name=PC_MODEL_NAMES[g.model]||g.model||engineName[g.engine]||g.engine;
   return <details className={'ai-sess'+(g.failed?' has-failed':'')} key={g.start+'-'+g.model}><summary>
    <span className="ai-sess__time">{sessionTime(g)}</span><span className="ai-sess__model">{name}</span>
    <span className="ai-sess__facts">{num(g.requests)} {g.requests===1?'request':'requests'}{valid(g.gen_tps)?` · ${num(g.gen_tps)} tok/s`:''}{g.prompt_max>=minPrompt?` · longest read ${kTok(g.prompt_max)} tok`:''}{g.swaps?` · ${g.swaps} ${g.swaps===1?'swap':'swaps'}`:''}</span>
    <span className="ai-sess__flag">{g.failed?<span className="ai-sess__bad">{g.failed} failed</span>:null}</span><Icon name="down" size={20} className="ai-sess__chevron"/></summary>
    <ol className="ai-sess__items">{(g.items||[]).map((r,i)=><li key={r.ts+'-'+i} className={r.ok?'':'is-failed'}><span className="ai-sess__t">{clock(r.ts,true)}</span><span className="ai-sess__what">{requestLine(r,minPrompt)}{r.swap&&r.swap!=='loop'?<small>{swapLabel(r.swap)}{valid(r.swap_s)?` · ${secs(r.swap_s)}`:''}</small>:null}</span><span className="ai-sess__wall">{secs(r.wall_s)}</span></li>)}</ol>
    {g.requests>(g.items||[]).length&&<p className="ai-sess__more">Newest {(g.items||[]).length} of {num(g.requests)} requests shown.</p>}
   </details>})}</div>
  {sessions.length>shown&&<button className="m3-btn m3-btn--text m3-state text-button ai-sess__older" onClick={()=>setShown(n=>n+8)}>Show older sessions</button>}</>}
  </>}</section>}

// Usage telemetry (SPEC 2026-12-10): each Basalt engine's own cumulative counters (its /metrics `totals` block),
// collected gently by backend/ai_telemetry.py at most every 5 minutes and only while the gaming PC is awake.
// This card reads the dashboard's stored snapshots only, so it never asks an engine, the broker or the PC for
// anything; a sleeping PC leaves the last snapshot in place, labelled with its age. Quiet while an engine has
// served nothing, and quiet entirely while no engine has.
const TELEMETRY_ORDER=['q4basalt','basalt','nemobasalt'];
function AiTelemetryCard({t}){
 const [range,setRange]=useState('all');
 const rows=TELEMETRY_ORDER.map(e=>[e,t?.[e]]).filter(([,x])=>x&&x.requests>0);
 if(!rows.length)return null;
 const ago=ts=>{const s=Math.max(0,Date.now()/1000-ts);return s<120?'just now':s<7200?`${Math.round(s/60)} min ago`:s<172800?`${Math.round(s/3600)} h ago`:`${Math.round(s/86400)} d ago`};
 return <section className="ai-telemetry"><div className="section-heading"><div><h2>Usage telemetry</h2><p>Real-world speed and prompt-cache efficiency, counted by the Basalt engines themselves.</p></div>
  <div className="ai-tel__toggle" role="group" aria-label="Time range">{[['all','All time'],['day','Last 24 h']].map(([v,l])=><button type="button" key={v} className={'m3-chip m3-state'+(range===v?' has-icon':'')} aria-pressed={range===v} onClick={()=>setRange(v)}>{range===v&&<Icon name="check" size={18}/>}{l}</button>)}</div></div>
  <div className="ai-eng-grid">{rows.map(([e,x])=>{const d=range==='day'?(x.day||null):x;const [title,sub]=ENGINE_INFO[e]||[engineName[e]||e,''];
   return <article className="m3-card panel ai-eng" key={e}><header><h4>{title}</h4><span>{sub}</span></header>
    {d?<div className="ai-eng__stats"><div><strong>{valid(d.decode_tps)?num(d.decode_tps,1):'—'}</strong><span>tok/s decoding</span></div><div><strong>{valid(d.hit_pct)?`${num(d.hit_pct,1)}%`:null}</strong><span>cache hit</span></div><div><strong>{kTok(d.prompt)}</strong><span>toks served</span></div></div>:null}
    <p className="ai-eng__meta">{d?<>{num(d.requests)} {d.requests===1?'request':'requests'} · {valid(d.prefill_tps)?`${num(d.prefill_tps)} tok/s reading`:'reading not timed'}</>:<>No measurement in the last 24 h.</>}{x.stale?<> · <span className="error">PC asleep or engine quiet, as of {ago(x.at)}</span></>:<> · as of {ago(x.at)}</>}</p></article>})}</div>
  <p className="ai-history__hint">Counted from each engine's own totals since its last start; "Last 24 h" is what the dashboard's snapshots measured in that window. Cache hit = reused ÷ served prompt tokens.</p>
 </section>}

// Engine monitor (21 Nov 2026): the panel at the top of Local AI, copied from Basalt's own monitor page (Basalt
// 0.5.0, MIT, Jesus Gulfo - /mnt/share/homelab/design/basalt-monitor-20261120/). Its card layout, spacing, type scale
// and the orange live numbers are Basalt's; the colours are our M3 tokens. Every number comes from one GET
// /api/ai/monitor, built by the dashboard server at most every 2 s and only while this page is open
// (backend/ai_monitor.py): the panel asks the engines and the gaming PC for nothing itself, so it cannot load a
// model, wake the PC or touch the GPU queue. Read-only: no load, unload or chat buttons here.
// Basalt's spark() (basalt-app.js, Basalt 0.5.0, MIT, Jesus Gulfo): a 100x100 viewBox trace with a filled area
// under the line, no axes, the oldest sample at the left edge and the newest at the right. A sample the engine did
// not report leaves a hole: the line is drawn in pieces between the samples that exist, never drawn across the gap.
// Basalt scales from zero (its spark(a, max)); we scale to the series' own range, otherwise a 52-55 °C temperature
// trace is a flat line at the top of the box.
function Spark({values,color='var(--md-custom-orange)',max=null}){
 const v=(values||[]).map(x=>valid(x)?Number(x):null),n=v.length,nums=v.filter(x=>x!==null);
 if(nums.length<2)return <p className="emon-spark emon-spark--empty">No samples yet</p>;
 const hi=max!==null&&Number(max)>0?Number(max):Math.max(...nums),lo=Math.min(...nums),rng=(hi-lo)||1;
 const X=i=>(i*100/Math.max(1,n-1)).toFixed(2),Y=x=>(98-96*((x-lo)/rng)).toFixed(2);
 const pts=v.map((x,i)=>x===null?null:`${X(i)},${Y(x)}`).filter(Boolean);
 // One polyline per run of samples that exist: a missing reading leaves a hole, the line is never drawn across it.
 const segs=[];let run=[];
 for(let i=0;i<n;i++){if(v[i]===null){if(run.length>1)segs.push(run.join(' '));run=[];continue}run.push(`${X(i)},${Y(v[i])}`)}
 if(run.length>1)segs.push(run.join(' '));
 return <span className="emon-spark" title={`${num(nums.length)} samples`}><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
  <polygon className="emon-spark-fill" points={`0,100 ${pts.join(' ')} 100,100`} fill={color}/>
  {segs.map((s,i)=><polyline key={i} className="emon-spark-line" points={s} style={{stroke:color}}/>)}</svg></span>}
// Durations the way Basalt writes them: whole milliseconds below a second, two decimals up to ten, then minutes.
const durMs=ms=>{if(!valid(ms))return null;const v=Number(ms)/1000;if(v<1)return `${num(v*1000,0)} ms`;if(v<10)return `${num(v,2)} s`;if(v<90)return `${num(v,1)} s`;if(v<900)return `${num(v/60,1)} min`;return `${num(v/60,0)} min`};
const emonClockReason=v=>{const x=clockReasonText(valid(v)?Number(v):null);return x&&x!=='none'?x:null};
const emonTierColor=label=>({'VRAM':'var(--md-custom-purple)','Peer':'var(--md-chart-2)','CPU':'var(--md-chart-1)','RAM':'var(--md-chart-1)','SSD':'var(--md-custom-amber)'}[label]||'var(--md-chart-1)');
// The tier split. An MoE model reports fractions of the lookups (Basalt's drawSide); a dense model reports bytes per
// tier (its drawWeights), so the bar shows each tier's share of the weights and the legend prints GiB, never a percent.
function EmTiers({tiers,spill,bytes}){
 const total=bytes?tiers.reduce((s,[,x])=>s+(Number(x)||0),0):1;
 const width=x=>bytes?(total>0?100*(Number(x)||0)/total:0):100*(Number(x)||0);
 const text=x=>x===null||x===undefined?'-':(bytes?`${num(Number(x)/1073741824,1)} GiB`:`${num(100*x,1)}%`);
 return <div className={"emon-tiers"+(spill?' is-warn':'')}>
  <div className="emon-tierbar" aria-hidden="true">{tiers.map(([label,x],i)=><i key={label} style={{width:`${Math.max(0,Math.min(100,width(x)))}%`,background:emonTierColor(label)}}/>)}</div>
  <div className={"emon-tierleg"+(spill?' is-warn':'')}>{tiers.map(([label,x])=><div key={label} style={{'--c':emonTierColor(label)}}><span>{label}</span><b>{text(x)}</b></div>)}</div></div>}
// The Hardware line, in Basalt's order: PCIe link, SM and memory clocks, performance state, clock reason. Moved here
// from the Gaming PC card (20 Nov rule kept): a link below the board's maximum warns only while the GPU works.
function EmHardware({gpu}){
 const g=gpu||{},v=k=>valid(g[k])?Number(g[k]):null,gen=v('pcie_gen');
 const out=[];
 if(gen!==null){
  const width=v('pcie_width'),maxGen=v('pcie_gen_max'),maxWidth=v('pcie_width_max');
  const below=(maxGen!==null&&gen<maxGen)||(maxWidth!==null&&width!==null&&width<maxWidth);
  const busy=(v('pstate')!==null&&v('pstate')<=2)||(v('utilization_pct')!==null&&v('utilization_pct')>=10);
  const maxText=`max ${maxGen!==null?maxGen.toFixed(1):gen.toFixed(1)} x${maxWidth!==null?num(maxWidth):num(width)}`;
  out.push(<span key="pcie">PCIe {gen.toFixed(1)}{width!==null?` x${num(width)}`:''}{below?(busy?<em className="gpu-hw__warn"> ({maxText})</em>:<span> (power saving, {maxText})</span>):null}</span>);
 }
 const clocks=[[v('sm_clock_mhz'),'SM'],[v('mem_clock_mhz'),'Memory']].filter(([x])=>x!==null).map(([x,l])=>`${l} ${num(x)} MHz`);
 if(clocks.length)out.push(<span key="clocks">{clocks.join(' · ')}</span>);
 if(v('pstate')!==null&&v('pstate')<=15)out.push(<span key="pstate">P{v('pstate')}</span>);
 const reason=emonClockReason(v('clock_reasons'));
 if(reason)out.push(<span key="reason">Clock reason: {reason}</span>);
 // The same markup the Gaming PC card used before (gpu-hw), so the Hardware line looks the same in both places.
 return out.length?<div className="gpu-hw emon-hw">{out}</div>:null;}
const rowValue=(v,kind,dp)=>v===null?null:kind==='pct'?`${num(v,dp)}%`:kind==='dur'?durMs(v*1000):kind==='bytes'?`${num(v/1073741824,1)} GiB`:`${num(v,dp)}`;
function EmRow({label,value,unit}){
 return <div className="emon-row"><dt className="emon-k">{label}</dt><dd className="emon-v">{value===null?'-':value}{unit&&<span>{unit}</span>}</dd></div>}
const mibText=(used,total)=>valid(used)?(Number(used)>=1024||(valid(total)&&Number(total)>=1024)?`${num(Number(used)/1024,1)} / ${num(Number(total)/1024,1)} GiB`:`${num(used,0)} MiB${valid(total)?` / ${num(total,0)} MiB`:''}`):null;
const emonPct=v=>valid(v)?Math.max(0,Math.min(100,Number(v))):null;
// Experts card (Basalt's drawSide and drawWeights): where the last request's routed experts came from, or for a
// dense model where its weights sit. Fractions for experts, bytes for weights.
function EmGpuCard({gpu}){
 if(!gpu)return null;
 const g=gpu,v=k=>valid(g[k])?Number(g[k]):null,name=(g.name||'').replace(/^NVIDIA (GeForce )?/,'')||'GPU';
 const hist=g.hist||{},used=v('vram_used_mib'),total=v('vram_total_mib');
 const rows=[['Load',v('utilization_pct'),'%',0,hist.load],['Power',v('power_w'),'W',1,hist.power],['Temp',v('temperature_c'),'°C',0,hist.temp]];
 // No readings at all (the gaming PC is asleep, its exporter is down): say so instead of drawing empty rows.
 if(g.error&&used===null&&!rows.some(([,x])=>x!==null))return <article className="m3-card m3-card--outlined panel emon-card emon-card--gpu"><header className="emon-hd"><b>GPUs</b></header><p className="emon-note">{g.error}</p></article>;
 // A reading is missing or stale: keep the rest, like Basalt does, and say what is wrong.
 return <article className="m3-card m3-card--outlined panel emon-card emon-card--gpu">
  <header className="emon-hd"><b>{name}</b><span>{valid(g.power_limit_w)?`${num(g.power_limit_w)} W limit`:'GPU'}</span></header>
  {g.error&&<p className="emon-note">{g.error}</p>}
  <dl className="emon-rows">
   <div className="emon-mem"><Meter label="VRAM" value={used!==null&&total>0?100*used/total:null} detail={mibText(used,total)} color="var(--md-custom-purple)"/></div>
   {rows.map(([label,x,unit,dp,series])=><div key={label} className="emon-met">
    {EmRow({label,value:rowValue(x,dp===1?'num':'num',dp)===null?null:`${num(x,dp)}${unit==='%'?'':' '}${unit}`,unit:null})}
    <Spark values={series||[]} color={label==='Temp'?'var(--md-custom-orange)':'var(--md-chart-1)'} max={label==='Load'?100:label==='Power'?v('power_limit_w'):null}/></div>)}
  </dl>
  <EmHardware gpu={g}/>
 </article>}
// The gaming PC beside the GPU: CPU load, disk reads, RAM and the driver, from the PC's own exporter
// (pc/gpu_metrics.py). Basalt shows the same card on its sidebar (its "System" card).
// Basalt reports the CPU as a raw OS string (e.g. Windows' "Intel64 Family 6 Model 198 Stepping 2, GenuineIntel"):
// show a friendly name instead. Unknown strings pass through unchanged.
const friendlyCpuName=s=>({'Intel64 Family 6 Model 198 Stepping 2, GenuineIntel':'Intel Core Ultra 7 265KF'})[s]||s;
function EmSystemCard({sys}){
 if(!sys)return null;
 const v=k=>valid(sys[k])?Number(sys[k]):null,cpu=v('cpu_pct'),disk=v('disk_read_mb'),ramU=v('ram_used_mib'),ramT=v('ram_total_mib'),cpuName=typeof sys.cpu_name==='string'?friendlyCpuName(sys.cpu_name):null;
 if(!cpu&&!disk&&!ramU&&!sys.driver&&!sys.cuda)return null;
 return <article className="m3-card m3-card--outlined panel emon-card emon-card--system">
  <header className="emon-hd"><b>System</b><span>{valid(sys.cores)?`${num(sys.cores)} cores`:''}</span></header>
  <dl className="emon-rows">
   {EmRow({label:'CPU',value:cpu===null?null:`${num(cpu,0)}%`})}
   {EmRow({label:'Disk read',value:disk===null?null:num(disk,1),unit:'MB/s'})}
   {ramU!==null&&<Meter label="RAM" value={ramT>0?100*ramU/ramT:null} detail={mibText(ramU,ramT)} color="var(--md-chart-1)"/>}
  </dl>
  {(sys.driver||sys.cuda)&&<p className="emon-foot">{[sys.driver&&`Driver ${sys.driver}`,sys.cuda&&`CUDA ${sys.cuda}`].filter(Boolean).join(' · ')}</p>}
  {cpuName&&<p className="emon-foot">{cpuName}</p>}
 </article>}
const spillText=s=>valid(s?.experts)?`${num(s.experts)} experts on SSD${valid(s.bytes)?` (${num(s.bytes/1073741824,1)} GiB)`:''}`:null;
// Basalt's Experts card: the tier split of the last request's routed lookups (its drawSide), or for a dense model
// where its weights sit (its drawWeights). Fractions for an MoE model, bytes for a dense one, never both.
function EmExpertsCard({ex}){
 if(!ex||!(ex.tiers||[]).length)return null;
 const weights=ex.kind==='weights'||ex.unit==='bytes', spill=ex.spill||null, warn=typeof ex.warn==='string'?ex.warn:null;
 return <article className={"m3-card m3-card--outlined panel emon-card emon-card--experts"+(spill||warn?' is-warn':'')}>
  <header className="emon-hd"><b>{weights?'Weights':'Experts'}</b><span>{ex.note||''}</span></header>
  <EmTiers tiers={ex.tiers} spill={spill||warn} bytes={weights}/>
  {spill&&spillText(spill)&&<p className="emon-note">{spillText(spill)}</p>}
  {warn&&<p className="emon-note">{warn}</p>}
  {ex.totals&&<EmExpertTotals t={ex.totals}/>}
 </article>}
// Basalt's Speed hero: the two live rates, each with its trace, and the last request's numbers underneath.
function EmSpeedCard({sp,busy}){
 if(!sp)return null;
 const hero=[['Decode',sp.decode,sp.decode_hist,'var(--md-sys-color-primary)','var(--md-sys-color-primary)'],['Prefill',sp.prefill,sp.prefill_hist,'var(--md-chart-2)','var(--md-chart-2)']];   // orange is kept for warnings (21 Nov 2026)
 return <article className="m3-card m3-card--outlined panel emon-card emon-card--speed">
  <div className="emon-hero">{hero.map(([label,x,series,c1,c2])=><div key={label}>
   <small>{label}</small><strong className={busy&&valid(x)?'is-live':''} style={busy&&valid(x)?{color:c1}:undefined}>{num(x,1)}<em>tok/s</em></strong>
   <Spark values={series||[]} color={c1}/></div>)}</div>
  <p className="emon-hfoot"><span>{sp.prefill_note||'Last request'}</span>
   {valid(sp.prompt)&&<span>Prompt {num(sp.prompt)} tok{valid(sp.prompt_ms)?` · ${durMs(sp.prompt_ms)}`:''}</span>}
   {valid(sp.hit_pct)&&<span>Cache hit {num(sp.hit_pct)}%</span>}
   {valid(sp.best_decode?.tps)&&<span>Best decode {num(sp.best_decode.tps,1)} tok/s</span>}
   {sp.window&&<span>{sp.window}</span>}</p>
  {sp.ttft&&<EmTtft t={sp.ttft}/>}
  {sp.chip&&<p className="emon-note">{sp.chip}</p>}
 </article>}
const hitPct=r=>valid(r.hit)?Math.round(Number(r.hit)*100):(valid(r.reused)&&valid(r.prompt)&&Number(r.prompt)>0?Math.round(100*Number(r.reused)/Number(r.prompt)):null);
// Basalt's own number shapes (its kt, kc, STEPS and nice, MIT, Jesus Gulfo), so the panel reads like the engine's
// page: 81.0K tokens, 1.2M, and a chart top rounded up to the next round step.
const emonKt=n=>n>=100000?`${Math.round(n/1000)}k`:n>=1000?`${(n/1000).toFixed(1)}k`:String(n);
const emonKc=n=>!valid(n)?'-':n>=1048576?`${n/1048576>=10?Math.round(n/1048576):+(n/1048576).toFixed(1)}M`:emonKt(n).replace('k','K');
const EMON_STEPS=[10,20,50,100,120,150,160,200,250,300,400,500,600,800,1000,1200,1500,2000,3000,4000,5000,8000,10000,16000,20000,32000,50000];
const emonLim=n=>n>=10000?emonKt(n):num(n);   // Basalt's lim: 8,192, 41.2k, 262k
const emonApi=a=>({openai:'OpenAI',anthropic:'Anthropic'})[a]||a||'';
const emonEndpoint=p=>String(p||'-').replace('/v1/','').replace('chat/completions','chat');   // Basalt shortens the path
const emonWait=s=>`${Math.floor(Math.max(0,s)/60)}:${String(Math.floor(Math.max(0,s)%60)).padStart(2,'0')}`;   // Basalt's m:ss
const emonNice=v=>EMON_STEPS.find(s=>s>=v*1.15)||Math.ceil(v*1.15/10000)*10000;
// Basalt's Context history: one column per recent request, oldest first, stacked from the tokens it read (the part
// not already in the cache) and the tokens it wrote, scaled to a round top.
function EmCtxHistory({requests}){
 const h=(requests||[]).slice(0,24).reverse().map(r=>({p:Math.max(0,(valid(r.prompt)?Number(r.prompt):0)-(valid(r.reused)?Math.min(Number(r.reused),Number(r.prompt)):0)),g:valid(r.out)?Number(r.out):0}));
 if(!h.length)return null;
 const W=480,H=100,step=W/h.length,bw=step*.68,top=emonNice(Math.max(1,...h.map(r=>r.p+r.g))/1.15);
 const bars=h.flatMap((r,i)=>{const x=(i*step+(step-bw)/2).toFixed(1);let y=H;return ['p','g'].map(k=>{const hh=r[k]/top*H;y-=hh;return <rect key={k} x={x} y={y.toFixed(1)} width={bw.toFixed(1)} height={hh.toFixed(1)} className={`emon-ctx-${k}`}/>})});
 return <div className="emon-ctx-hist">
  <div className="emon-ctx-hh"><b>Tokens per request</b><span>{h.length===1?'Last request':`Last ${h.length} requests`}</span></div>
  <div className="emon-ctx-chart">
   <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="Tokens per request">
    <line x1="0" x2={W} y1={H} y2={H} className="emon-ctx-base"/><line x1="0" x2={W} y1={H/2} y2={H/2} className="emon-ctx-mid"/>{bars}</svg>
   <span className="emon-ctx-tk" style={{top:0}}>{emonKc(top)}</span><span className="emon-ctx-tk" style={{top:'50%'}}>{emonKc(top/2)}</span><span className="emon-ctx-tk" style={{top:'100%'}}>0</span>
   <div className="emon-ctx-xl"><span>Oldest</span><span>Latest</span></div>
  </div>
 </div>}
// Context, Requests and Queue in one card with Basalt's own tabs (its drawMain): Slots when the engine runs more
// than one slot, Context when a window is in use, then Requests and the engine's own Engine queue tab.
function EmMainCard({m}){
 const [tab,setTab]=useState('ctx'),ctx=m.context,requests=m.requests||[],queue=m.queue,totals=m.totals,slots=m.slots||[];
 const multi=slots.length>1;
 // Basalt lists the request still running above the finished ones, from the slot that is working.
 const live=!multi&&slots[0]&&slots[0].is_processing===true?{t:null,out:slots[0].generated,tps:slots[0].tok_s}:null;
 const rows=requests;
 const tabs=(slots.length>1?[['slots','Slots']]:[]).concat(ctx&&valid(ctx.max)?[['ctx','Context']]:[]).concat([['req','Requests'],['queue','Engine queue']]);
 const cur=tabs.some(t=>t[0]===tab)?tab:tabs[0][0];
 return <article className="m3-card m3-card--outlined panel emon-card emon-card--main">
  <div className="emon-tabs"><Segmented compact label="Engine monitor detail" value={cur} onChange={setTab} options={tabs}/></div>
  <div className="emon-pane">
   {cur==='slots'&&<TableScroll><table className="emon-tbl"><thead><tr><th>Slot</th><th>State</th><th className="r">tok/s</th><th className="r">Written</th><th className="r">Window used</th><th className="r" title="Drafts accepted over offered, from the slot's last finished request">Accept</th></tr></thead>
    <tbody>{slots.map((s,i)=>{const run=s.is_processing===true,pre=s.state==='prefill',
     acc=Number(s.drafts_offered)>20?Math.round(100*Number(s.drafts_accepted||0)/Number(s.drafts_offered)):null,
     hit=valid(s.reused)&&Number(s.prompt_tokens)>0?Math.round(100*Number(s.reused)/Number(s.prompt_tokens)):null;
     return <tr key={s.id??i} className={run?'':'is-idle'} title={pre?'Reading the prompt':undefined}>
      <td>Slot {num((s.id??i)+1)}<small>{run?emonApi(s.api):'Idle'}{valid(s.ttft_s)?` · TTFT ${num(s.ttft_s,1)} s`:''}{hit!==null?` · Hit ${num(hit)}%`:''}</small></td>
      <td>{!run?'Idle':pre?'Reading the prompt':(s.state||emonApi(s.api)||'—')}</td>
      <td className="r">{!run?'-':pre?(valid(s.prefill_done)&&Number(s.prompt_tokens)>0?`${num(Math.min(100,Math.round(100*Number(s.prefill_done)/Number(s.prompt_tokens))))}%`:'…'):num(s.tok_s,1)}</td>
      <td className="r">{run?`${num(s.generated)}${valid(s.max_tokens)?`/${emonLim(s.max_tokens)}`:''}`:'-'}</td>
      <td className="r">{emonKt(s.ctx_used||0)}/{emonKt(s.n_ctx||0)}</td>
      <td className="r">{acc===null?'-':`${num(acc)}%`}</td></tr>})}</tbody></table></TableScroll>}
   {cur==='ctx'&&<>{ctx&&valid(ctx.max)?<div className="emon-ctx"><div className="emon-ctx-head"><strong>{emonKc(ctx.used)}</strong><small>/ {emonKc(ctx.max)} · {valid(ctx.pct)?`${num(ctx.pct)}%`:'-'}</small></div>
    <div className="emon-ctx-bar" role="meter" aria-label="Context window used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={valid(ctx.pct)?Math.round(ctx.pct):undefined}><i style={{width:`${Math.max(0,Math.min(100,valid(ctx.pct)?ctx.pct:0))}%`}}/></div>
    <div className="emon-ctx-scale"><span>0</span><span>{emonKc(ctx.max/2)}</span><span>{emonKc(ctx.max)}</span></div>
    <EmCtxHistory requests={requests}/></div>:<p className="emon-empty">No context reading.</p>}
    {totals&&<EmTotalsCard totals={totals} mode="context"/>}</>}
   {cur==='req'&&<>{(rows.length||live)?<TableScroll><table className="emon-tbl"><thead><tr><th>Time</th><th>ID</th>{multi?<th>Slot</th>:null}<th>Endpoint</th><th className="r">Output</th><th className="r">Rate</th><th className="r">Duration</th></tr></thead>
     <tbody>{live&&<tr key="live" className="is-live"><td>{live.t===null?'now':valid(live.t)?clock(live.t,true):'—'}</td><td>Running</td>{multi?<td>-</td>:null}<td>-</td><td className="r">{num(live.out)}</td><td className="r">{num(live.tps,1)}</td><td className="r">-</td></tr>}
      {rows.map((r,i)=><tr key={r.id||((r.time||0)+'-'+i)}>
       <td>{valid(r.time)?clock(r.time,true):'—'}</td>
       {/* A request that did not simply stop is marked on its id, with the reason (Basalt marks it err or warn). */}
       <td className={r.finish&&r.finish!=='stop'?'is-bad':''}>{r.id||r.client||'-'}{r.finish&&r.finish!=='stop'?` · ${r.finish}`:''}</td>
       {multi?<td>{valid(r.slot)?`s${Number(r.slot)+1}`:'-'}</td>:null}
       <td>{emonEndpoint(r.path||r.client)}</td>
       <td className="r">{num(r.out)}</td><td className="r">{num(r.tps,1)}</td><td className="r">{durMs(r.dur!==null&&r.dur<1000?r.dur*1000:r.dur)}</td></tr>)}</tbody></table></TableScroll>:<p className="emon-empty">No requests yet.</p>}
    {totals&&<EmTotalsCard totals={totals} mode="requests"/>}{m.speed?.ttft&&<EmTtft t={m.speed.ttft}/>}</>}
   {cur==='queue'&&<>{!queue||!(queue.rows||[]).length&&!queue.holder?<p className="emon-empty">{queue?.note?`${queue.note} · nothing waiting.`:'Nothing is waiting for the GPU.'}</p>:
     <><p className="emon-totals">{num(Math.max(queue.count||0,(queue.rows||[]).length))} {Math.max(queue.count||0,(queue.rows||[]).length)===1?'prompt':'prompts'} waiting · {num((queue.rows||[]).reduce((t,r)=>t+(valid(r.prompt_tokens)?Number(r.prompt_tokens):0),0))} tok to read{queue.note?` · ${queue.note}`:''}</p>
      {queue.holder&&<p className="emon-totals">GPU held by {queue.holder.api}{queue.holder.state?` (${queue.holder.state})`:''}{valid(queue.holder.held_s)?` for ${durMs(queue.holder.held_s*1000)}`:''}</p>}
      <TableScroll><table className="emon-tbl"><thead><tr><th>API</th><th className="r">Prompt tok</th><th className="r">Waiting</th></tr></thead>
       <tbody>{(queue.rows||[]).map((q,i)=><tr key={(q.api||'client')+'-'+i}><td>{emonApi(q.api)||'—'}</td><td className="r">{num(q.prompt_tokens)}</td><td className="r">{emonWait(q.waited_s||0)}</td></tr>)}</tbody></table></TableScroll></>}</>}
  </div>
 </article>}
// What the engine has counted since it started, from its own metrics page: how many experts the model has, how many
// fit where, how many it has routed, and how many of those were already in VRAM. Only an engine that reports the
// counters gets this table, and a total is never added across two models.
function EmExpertTotals({t}){
 const tiers=Object.entries(t.counts||{}).filter(([label])=>label!=='experts'&&valid(t.counts[label]));
 const rate=x=>valid(x)?` (${num(x,0)}/s over ${num(t.rates_over,0)} s)`:'';
 return <>
  {tiers.length>0&&<TableScroll><table className="emon-tbl"><thead><tr><th>Tier</th><th className="r">Experts</th><th className="r">Share</th></tr></thead>
   <tbody>{tiers.map(([label,x])=><tr key={label}><td>{label}</td><td className="r">{num(x)}</td><td className="r">{num(100*(valid(t.fractions?.[label])?t.fractions[label]:0),1)}%</td></tr>)}</tbody></table></TableScroll>}
  <p className="emon-totals">{valid(t.total)?`${num(t.total)} experts`:'Expert counters'}{valid(t.capacity)?` · ${num(t.capacity)} fit in VRAM`:''}{valid(t.resident)?` · ${num(t.resident)} resident`:''}</p>
  {valid(t.routed)&&<p className="emon-totals">{num(t.routed)} {t.routed===1?'expert':'experts'} routed{rate(t.rates?.routed)} · {num(t.hit)} {t.hit===1?'hit':'hits'} already in VRAM{rate(t.rates?.hit)}{valid(t.hit_rate)?` · ${num(100*t.hit_rate,1)}% served from VRAM`:''}</p>}
  {t.error&&<p className="emon-note">{t.error}</p>}
 </>}
// Time to first byte, from the engine's own histogram: how long a request waits before the first token arrives.
function EmTtft({t}){
 return <p className="emon-totals">Time to first byte: median {durMs((t.median||0)*1000)} · p95 {durMs((t.p95||0)*1000)}{(t.models||[]).length?` · ${t.models.join(', ')}`:''}{valid(t.mean)?` · mean ${durMs((t.mean||0)*1000)}`:''} · {num(t.requests)} {t.requests===1?'request':'requests'} measured</p>}
// The session totals Basalt prints under its request table. `mode` picks the line Basalt uses for that tab.
function EmTotalsCard({totals,mode}){
 if(!totals)return null;
 const n=num(totals.requests),one=Number(totals.requests)===1?'request':'requests';
 return <p className="emon-totals">{n} {one} served · {num(totals.written)} tokens written · {num(totals.prompt)} prompt tokens read in {durMs(totals.prompt_ms)}
  {mode==='requests'&&valid(totals.reused)?` · cache reused ${num(totals.reused)} (${num(100*totals.reused/totals.prompt,1)}%)`:''}
  {valid(totals.decode_ms)?` · decode ${durMs(totals.decode_ms)}`:''}
  {valid(totals.since)?` · since ${clock(totals.since)}`:''}</p>}
// Basalt's own log window: the lines the engine wrote since it started, newest last. The dashboard keeps the last
// 60; a restart starts the window again and says so (SPEC Part B.3).
function EmLogsCard({m}){
 const logs=m.logs||[];
 // Only Basalt publishes a log window (GET /api/logs?after=n). llama-server publishes none, so the card says which
 // engine it is rather than looking broken; with no engine at all there is nothing to log.
 const key=typeof m.engine==='string'?m.engine:null;
 const none=!key?'No engine running.':(key==='basalt'?'No log line since the engine started.':'This engine publishes no log.');
 return <article className="m3-card m3-card--outlined panel emon-card emon-card--logs">
  <header className="emon-hd"><b>Log</b><span>{logs.length?`${num(logs.length)} ${logs.length===1?'line':'lines'} this session`:'idle'}</span></header>
  <div className="emon-logs">
   {m.logs_reset&&<p className="emon-totals">Engine restarted {clock(m.logs_reset)} - the log window started again.</p>}
   {logs.slice(-60).map((l,i)=><div key={(l.t||0)+'-'+i} className={l.lvl==='warn'?'is-warn':(l.lvl==='error'||l.lvl==='err')?'is-error':''}>
    <i>{valid(l.t)?clock(l.t,true):''}</i>{l.src?` ${l.src}:`:''} {l.msg||''}</div>)}
   {!logs.length&&!m.logs_reset&&<p className="emon-empty">{none}</p>}
  </div>
 </article>}
const emonBadge=state=>({offline:false,idle:null,unloaded:'warn',loading:'warn',generating:true,reading:true}[state]??null);
const emonLabel=m=>({generating:'Generating',reading:'Reading prompt',loading:'Loading',unloaded:'No engine loaded',idle:'Idle',offline:'Asleep'}[m.state]||m.label||'Unknown');
// The panel itself. One payload from GET /api/ai/monitor; every card hides when its data is absent, so an older
// exporter, an engine with no monitor page, or an asleep gaming PC still renders a clean panel.
// The last panel payload, kept across tab switches: the panel used to start empty on every visit to Live/GPUs and pop in
// above the cards once the first reply came back (Ryan's phone recording, 21 Nov 2026). A reading younger than
// EMON_KEEP_MS is shown at once and replaced by the next 2 s poll; an older one is dropped (it would show a stale state).
const EMON_KEEP_MS=60000,emonCache={data:null,at:0};
const EMON_LOADING={loading:true};
function EngineMonitorPanel({m}){
 // Phones get the speeds only until asked: the whole panel stacked is ~2,200 px and buried the Ask box (21 Nov 2026).
 const [more,setMore]=useStored('emon-more',false);
 if(!m)return null;
 if(m.loading)return <section className="emon emon--loading" aria-busy="true"><div className="section-heading"><div><h2>Engine monitor</h2><p>Reading the engine and the Gaming PC…</p></div></div></section>;
 if(m.error&&!m.gpu&&!m.speed)return <section className="emon"><div className="section-heading"><div><h2>Engine monitor</h2><p>Readings from the engine and the Gaming PC, refreshed by the dashboard server.</p></div><Badge state={null} label="No data"/></div>
  <p className="emon-empty">No data yet: {m.error}. The panel updates by itself within a few seconds.</p></section>;
 return <section className={'emon'+(more?'':' emon--compact')}><div className="section-heading"><div><h2>Engine monitor</h2>
   <p>{[m.model,m.host&&`on ${m.host}`,m.version&&`engine ${m.version}`].filter(Boolean).join(' · ')||'No model loaded on the GPU'}</p></div>
  <Badge state={emonBadge(m.state)} label={emonLabel(m)}/></div>
  <div className={'emon-grid'+((!m.gpu&&!m.system)?' emon-grid--no-side':'')}>{(!m.gpu&&!m.system)?null:<div className="emon-side"><EmGpuCard gpu={m.gpu}/><EmSystemCard sys={m.system}/><EmExpertsCard ex={m.experts}/></div>}
   <EmSpeedCard sp={m.speed} busy={m.state==='generating'||m.state==='reading'}/>
   <EmMainCard m={m}/>
   <EmLogsCard m={m}/>
  </div>
  <button type="button" className="emon-more" aria-expanded={more} onClick={()=>setMore(!more)}>{more?'Show less':'Show engine detail'}</button>
  {m.error&&<p className="emon-note">{m.error}</p>}
 </section>}
function PcGpuPanel({live,history:h,ranges}){
 const [metric,setMetric]=useState('power');const liveG=live?.gpu?.latest||null,serverG=h?.latest||null;
 const liveAge=liveG&&valid(liveG.observed_at)?Date.now()/1000-liveG.observed_at:null,sAge=serverG&&valid(serverG.observed_at)?Date.now()/1000-serverG.observed_at:null;
 // Readings use the 2 s live latest; without it the fresh (≤30 s) server latest. The chart is always the server history.
 const gFresh=liveG&&liveAge!==null&&liveAge>=-5&&liveAge<=10,serverFresh=serverG&&sAge!==null&&sAge>=-5&&sAge<=30;
 const g=gFresh?liveG:serverFresh?serverG:(liveG||serverG);const fresh=gFresh||serverFresh;
 const v=k=>g&&valid(g[k])?g[k]:null;const name=(g?.name||'').replace(/^NVIDIA (GeForce )?/,'')||'Gaming PC GPU';
 const speed=live?.is_active&&valid(live.active_speed)?live.active_speed:null;const [key,label,unit0]=pcGpuMetrics[metric];const isVram=key==='vram_used_mib',unit=isVram?'GiB':unit0;
 // A reading counts only with a valid timestamp: the collector can hold an empty object ({}), and
 // new Date(undefined*1000) prints "Last reading Invalid Date" (15 Nov audit).
 const status=fresh?'Live':valid(g?.observed_at)?`Last reading ${new Date(g.observed_at*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'})}`:'Unavailable';
 const tiles=[['power_w','Power','W',1],['temperature_c','Temperature','°C',0],['utilization_pct','GPU load','%',0],['fan_pct','Fan','%',0],['clock_mhz','Clock','MHz',0]];
 // The Hardware detail (PCIe link, SM/memory clocks, P-state, clock reason) moved to the Engine monitor's GPUs card
 // on 21 Nov 2026, so it is shown once per page instead of twice.
 // Server history for the selected range; while watching, the 2 s live samples extend the newest edge (live points
 // carry the same columns) so the 15 m chart moves between 10 s collector ticks.
 const serverPts=h?.history||[],livePts=live?.gpu?.history||[],lastTs=serverPts.length?serverPts[serverPts.length-1].ts||0:0;
 const points=serverPts.length>1?serverPts.concat(livePts.filter(p=>(p.ts||0)>lastTs)):livePts.length>1?livePts:[];
 return <section className="gpu-section pc-gpu"><div className="section-heading"><h2>Gaming PC GPU</h2>{ranges}</div><article className="m3-card m3-card--outlined panel gpu-panel">
  <header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="activity"/></span><div><h3>{name}</h3><p>{valid(v('power_limit_w'))?`${num(v('power_limit_w'))} W limit · `:''}readings recorded every 10 s, 24 h history</p></div></div><Badge state={fresh?true:null} label={status}/></header>
  {g?<><div className={'gpu-readings'+(fresh?'':' is-stale')}>{tiles.map(([k,l,u,dp])=><div key={k}><small>{l}</small><strong>{num(v(k),dp)}<em> {u}</em></strong></div>)}<div><small>Generation</small><strong>{speed!==null?num(speed,1):'—'}<em>tok/s</em></strong></div></div>
  <div className="gpu-memory"><Meter label="VRAM" value={valid(v('vram_used_mib'))&&v('vram_total_mib')>0?100*v('vram_used_mib')/v('vram_total_mib'):null} detail={`${fmtMem(valid(v('vram_used_mib'))?v('vram_used_mib'):null)??'—'} / ${fmtMem(valid(v('vram_total_mib'))?v('vram_total_mib'):null)??'—'}`} color="var(--md-custom-purple)"/><p className="vram-hint" title="The PC exporter reads NVML directly; its VRAM runs ~300 MiB above nvidia-smi, which excludes reserved memory.">NVML reading from the PC exporter · ~300 MiB above nvidia-smi (reserved memory)</p></div>
  <div className="gpu-toolbar"><Segmented label="Gaming PC GPU metric" value={metric} onChange={setMetric} options={Object.entries(pcGpuMetrics).map(([k,[,l]])=>[k,l])}/></div>
  {points.length>1?<Chart points={points} keys={[key]} colors={pcGpuColors} labels={{[key]:label}} unit={unit} divisor={isVram?1024:1} height={200} maxValue={key==='power_w'?v('power_limit_w'):isVram?(valid(v('vram_total_mib'))?v('vram_total_mib')/1024:null):null} gapSeconds={Math.max(30,(h?.bucket_seconds||10)*2.5)}/>:<p className="m3-empty-note"><Icon name="monitoring" size={20}/>No GPU history yet. Readings are recorded every 10 seconds while the gaming PC is awake.</p>}
  <details className="storage-explainer"><summary>Metric details</summary><p>~10 s samples, recorded all the time · 24 h history · gaps = PC asleep or unreachable. Short bursts between samples can be missed.</p><p>{h?.history_since?`History starts ${new Date(h.history_since*1000).toLocaleString()}.`:'Waiting for samples.'}</p></details></>
  :<p className="source-note">{live?.gpu?.error||!h?'No reading from the Gaming PC. It may be off or asleep, or the GPU metrics task isn’t installed (pc/Install-GpuMetrics.ps1).':'Waiting for the first reading…'}</p>}
 </article></section>}
// Energy & cost (30 Oct 2026): watts from host energy counters plus labelled estimates; kWh and cost from hourly totals.
const money=v=>valid(v)?`$${Number(v).toFixed(Number(v)<10?2:0)}`:'—';
function EnergyPanel({energy}){
 const [daySel,setDaySel]=useState(null);
 const e=energy||{};
 const fresh=valid(e?.observed_at)&&Date.now()/1000-e.observed_at<=60,devs=fresh?e.devices||[]:[];
 const cost=!!e?.rate_per_kwh,days=e?.days||[],peak=Math.max(0,...days.map(d=>d.kwh||0));
 // Always 30 day slots (oldest first), so the first days of history are thin bars, not one full-width block.
 const byDate=Object.fromEntries(days.map(d=>[d.date,d])),slots=Array.from({length:30},(_,i)=>{const t=new Date();t.setDate(t.getDate()-29+i);const k=`${t.getFullYear()}-${String(t.getMonth()+1).padStart(2,'0')}-${String(t.getDate()).padStart(2,'0')}`;return byDate[k]||{date:k,kwh:null}});
 const est=fresh&&valid(e.total_w)&&valid(e.measured_w)?e.total_w-e.measured_w:null;
 const tiles=[['Now',fresh?num(e.total_w):'—','W',fresh&&valid(e.measured_w)?`${num(e.measured_w)} W measured`:'No current reading'],
  ['Per day at this rate',cost?money(e.per_day_at_now?.cost):num(e.per_day_at_now?.kwh,1),cost?'':'kWh',cost?`${num(e.per_day_at_now?.kwh,1)} kWh`:'No electricity rate set'],
  ['Today so far',cost?money(e?.today?.cost):num(e?.today?.kwh,2),cost?'':'kWh',cost?`${num(e?.today?.kwh,2)} kWh`:'Since midnight'],
  ['This month',cost?money(e?.month?.cost):num(e?.month?.kwh,1),cost?'':'kWh',valid(e?.month?.projected_kwh)?`On track for ${cost?money(e.month.projected_cost):num(e.month.projected_kwh)+' kWh'}`:'Projection after 6 hours of readings']];
 return <section className="energy-section"><div className="section-heading"><div><h2>Energy & cost</h2><p>Estimated draw at the wall for the always-on gear and the Gaming PC.{cost?` Priced at ${(e.rate_per_kwh*100).toFixed(1)}¢/kWh${e.rate_label?` (${e.rate_label})`:''}.`:''}</p></div></div>
  <article className="m3-card m3-card--outlined panel energy-panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="bolt"/></span><div><h3>Homelab power</h3><p>{fresh?`Updated ${new Date(e.observed_at*1000).toLocaleTimeString()}`:'Waiting for the first reading'}</p></div></div><Badge state={!fresh?null:e.complete?true:'warn'} label={!fresh?'No reading':e.complete?'Live':'Partial'}/></header>
   <div className="gpu-readings energy-readings">{tiles.map(([label,value,unit,sub])=><div key={label}><small>{label}</small><strong>{value}{unit&&<em> {unit}</em>}</strong><small>{sub}</small></div>)}</div>
   <ul className="m3-list energy-devices" aria-label="Power by device">{devs.map(d=><ListItem key={d.id} icon={d.id==='pc'?'sports_esports':d.id==='router'?'wifi':d.id==='orangepi'?'dns':'hard_drive'} headline={d.name} supporting={valid(d.watts)?`${d.detail}${d.measured_w>0?` · ${num(d.measured_w,1)} W measured`:' · estimate'}`:`${d.detail} · no current reading`} trailing={<span className="mono">{valid(d.watts)?`${num(d.watts)} W`:'—'}</span>} className={d.state==='unknown'?'is-unknown':''}/>)}</ul>
   {(e?.hours||[]).length>1?<><h4 className="energy-sub">Last 48 hours</h4><Chart points={e.hours} keys={['total_w']} colors={['var(--md-chart-1)']} labels={{total_w:'Average power'}} unit="W" divisor={1} height={160} gapSeconds={7200}/></>:<p className="m3-empty-note"><Icon name="monitoring" size={20}/>The hourly chart fills in as readings arrive.</p>}
   {days.length>0&&<><h4 className="energy-sub">Daily use, last 30 days</h4><div className="energy-days" role="list" aria-label="Daily energy use">{slots.map(d=>{const sel=daySel===d.date;const lbl=valid(d.kwh)?`${d.date}: ${num(d.kwh,2)} kWh${cost?` · ${money(d.cost)}`:''}`:`${d.date}: no data`;return <button type="button" key={d.date} role="listitem" className={valid(d.kwh)?'energy-day':'energy-day is-empty'} aria-label={lbl} aria-pressed={sel} onClick={()=>setDaySel(sel?null:d.date)} onFocus={()=>setDaySel(d.date)} onBlur={()=>setDaySel(null)} style={{height:`${valid(d.kwh)&&peak>0?Math.max(4,100*d.kwh/peak):4}%`}}/>})}</div><p className="energy-readout" role="status" aria-live="polite">{daySel?(()=>{const d=slots.find(x=>x.date===daySel);return d?(valid(d.kwh)?`${d.date} · ${num(d.kwh,2)} kWh${cost?` · ${money(d.cost)}`:''}`:`${d.date} · no data`):''})():'Hover or tap a bar for the details'}</p><div className="energy-days__axis" aria-hidden="true"><span>{slots[0]?.date?new Date(slots[0].date+'T12:00').toLocaleDateString([],{month:'short',day:'numeric'}):''}</span><span>Peak {num(peak,1)} kWh</span><span>Today</span></div></>}
   {(e?.devices_30d||[]).length>0&&<p className="source-note">Last 30 days: {e.devices_30d.map(d=>`${(devs.find(x=>x.id===d.id)||{}).name||d.id} ${num(d.kwh,1)} kWh${cost?` (${money(d.cost)})`:''}`).join(' · ')}</p>}
   <details className="storage-explainer"><summary>How this is worked out</summary><p>Measured: the CPU energy counters on Proxmox and Unraid (RAPL, including Unraid's RAM), the Arc A310's own counter, and the Gaming PC's GPU board power and CPU package (Windows RAPL, the same counters the PC itself reports). Estimated: motherboards, fans and SSDs, hard drives (by spin state), the rest of the Gaming PC when it is awake (board, RAM, fans, SSDs), its standby draw, the router and the Orange Pi, plus power-supply losses. Nothing here is a wall meter, so treat totals as ±20%.{valid(est)?` Right now about ${num(est)} W of the ${num(e.total_w)} W is estimated.`:''}</p>{devs.filter(d=>d.parts?.length).map(d=><p key={d.id}><strong>{d.name}:</strong> {d.parts.map(p=>`${p.label} ${num(p.w,1)} W${p.measured?'':' (est.)'}`).join(' · ')}</p>)}<p>Hourly totals are kept for 400 days. Gaps longer than 30 seconds are left out, not filled in. {e?.history_since?`Records start ${new Date(e.history_since*1000).toLocaleString()}.`:''}</p></details>
  </article></section>}
function GpuPanel({gpu,ranges}){
 const [metric,setMetric]=useState('engines');const g=gpu?.latest||{},fresh=g.online&&valid(g.observed_at)&&Date.now()/1000-g.observed_at>=0&&Date.now()/1000-g.observed_at<=30;
 const keys=metric==='engines'?['compute_pct','render_pct','video_pct','copy_pct','enhance_pct']:metric==='memory'?['vram_used_mib']:['temperature_c'];
 const value=k=>fresh?g[k]:null;const partial=fresh&&['compute_pct','render_pct','video_pct','vram_used_mib','temperature_c'].some(k=>!valid(g[k]));
 return <section className="gpu-section"><div className="section-heading"><h2>Intel Arc A310</h2></div><article className="m3-card m3-card--outlined panel gpu-panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="activity"/></span><div><h3>Unraid GPU</h3><p>4 GB · PCI 03:00.0</p></div></div><Badge state={fresh&&!partial?true:fresh?'warn':null} label={!fresh?'Unavailable':partial?'Partial readings':'Live'}/></header>{!fresh&&g.error&&<p className="source-note warning" role="status">The Unraid GPU probe could not be reached: {g.error}</p>}<div className="gpu-readings">{[['compute_pct','Compute','%'],['render_pct','Render','%'],['video_pct','Video','%'],['temperature_c','Temperature','°C'],['frequency_mhz','Clock','MHz'],['fan_rpm','Fan','RPM']].map(([k,label,unit])=><div key={k}><small>{label}</small><strong>{num(value(k),k.endsWith('_pct')?1:0)}<em> {unit}</em></strong></div>)}</div><div className="gpu-memory"><Meter label="VRAM" value={valid(value('vram_used_mib'))&&valid(value('vram_total_mib'))&&value('vram_total_mib')>0?100*value('vram_used_mib')/value('vram_total_mib'):null} detail={`${fmtMem(value('vram_used_mib'))??'—'} / ${fmtMem(value('vram_total_mib'))??'—'}`} color="var(--md-custom-purple)"/></div><details className="gpu-history"><summary><Icon name="monitoring" size={20}/>History and engines<Icon name="down" size={20} className="gpu-history__chevron"/></summary><div className="gpu-toolbar"><Segmented label="GPU metric" value={metric} onChange={setMetric} options={[['engines','Engines'],['memory','VRAM'],['temperature','Temperature']]}/>{ranges}<span className="source-note">{fresh?`Updated ${new Date(g.observed_at*1000).toLocaleTimeString()}`:g.error?g.error:'No fresh GPU reading'}</span></div><div className="activity-legend">{keys.map((k,i)=><span key={k}><i style={{background:gpuColors[i]}}/>{gpuLabels[k]}</span>)}</div>{(gpu?.history||[]).length?<Chart points={gpu?.history||[]} keys={keys} colors={gpuColors} labels={gpuLabels} unit={metric==='engines'?'%':metric==='memory'?'MiB':'°C'} divisor={1} height={230} maxValue={metric==='engines'?100:metric==='memory'?g.vram_total_mib:null} gapSeconds={Math.max(30,(gpu?.bucket_seconds||10)*2.5)}/>:<p className="m3-empty-note"><Icon name="monitoring" size={20}/>No GPU history yet. Readings appear here once the Unraid probe reports the A310.</p>}<details className="storage-explainer"><summary>Metric details</summary><p>One-second engine samples about every 10 seconds. Short bursts between samples can be missed. Engine classes are separate and are not added into a single utilization number. Qwen activity appeared in Render during validation. VRAM is device-wide usable local memory, including other applications. Zero clock can mean idle. Missing readings stay unknown.</p><p>24-hour history · longer ranges averaged. {gpu?.history_since?`History starts ${new Date(gpu.history_since*1000).toLocaleString()}.`:'Waiting for samples.'}</p></details></details></article></section>
}

const evidenceNames={hosts:'Hosts & containers',storage:'Disks & history',services:'Services & addresses',recovery:'Backups & parity',health:'Drive health',downloads:'Downloads',network:'Network & DNS',ai:'Models & GPU',logs:'Historical warning logs',live_service_checks:'Live service checks'};
function QwenEvidence({evidence}){
 if(!evidence?.sources)return null;
 const labels=items=>(items||[]).map(k=>evidenceNames[k]||k).join(', ');
 return <details className="qwen-evidence"><summary>Show evidence</summary><p className="source-note">Exact observations supplied to the model. Freshness is measured at capture time; general knowledge is not sourced here.</p>{valid(evidence.observed_at)&&<p className="source-note">Captured {new Date(evidence.observed_at*1000).toLocaleString()}</p>}{Object.entries(evidence.sources).map(([key,value])=><details className="evidence-source" key={key}><summary>{evidenceNames[key]||key}</summary><pre>{JSON.stringify(value,null,2)}</pre></details>)}{evidence.recorded_configuration&&<details className="evidence-source"><summary>Recorded configuration · {evidence.recorded_configuration.as_of}</summary><pre>{JSON.stringify(evidence.recorded_configuration,null,2)}</pre></details>}{evidence.budget_omissions?.length>0&&<p className="source-note warning">Trimmed to fit: {evidence.budget_omissions.join(', ')}</p>}{evidence.not_selected?.length>0&&<p className="source-note">Not selected for this question: {labels(evidence.not_selected)}</p>}</details>
}
const PC_MODEL_NAMES=modelNames;
const ASK_HINTS={'qwen4-35b-a3b':'coding, long documents, 524k','qwen4-35b-a3b-uncensored':'uncensored, same speed','gemma-4-26b-a4b':'all-round, reads images, 131k'};
// Ask box menu (Ryan, 20 Dec 2026): the Qwen4 pair; other models still answer if asked by id.
const ASK_PC_MODELS=['qwen4-35b-a3b','qwen4-35b-a3b-uncensored'],ASK_TARGETS=['a310','auto',...ASK_PC_MODELS.map(id=>'pc:'+id)];
const askLabel=id=>(PC_MODEL_NAMES[id]||id)+(ASK_HINTS[id]?' · '+ASK_HINTS[id]:'');
const targetLabel=t=>t==='a310'||t==='a310-12b'?'Nemotron Bolt E4B · Unraid':t==='auto'?'Auto · PC or Unraid':`${PC_MODEL_NAMES[t.slice(3)||'qwen4-35b-a3b']||t.slice(3)} · Gaming PC`;
// Chat history lives in this browser tab only (sessionStorage), so it survives a reload or a page switch and is gone
// when the tab or the Android WebView closes. Nothing is stored on a server. sessionStorage can throw (private mode,
// odd WebView builds), so every read and write is wrapped: without it the box works as before, with history in memory
// only. Only question and answer text is kept; the model's own thinking is never stored or sent back.
const ASK_HISTORY_KEY='ask-history-v1',ASK_HISTORY_MAX=20,ASK_HISTORY_CAP=10000;
let askHistoryMemory=[],askStoreBroken=false;
function askHistory(){
 if(!askStoreBroken){try{const raw=sessionStorage.getItem(ASK_HISTORY_KEY),list=raw?JSON.parse(raw):[];
  if(Array.isArray(list))return list.filter(t=>t&&typeof t.q==='string'&&typeof t.a==='string')}catch{askStoreBroken=true}}
 return askHistoryMemory.slice()}
function saveAskHistory(list){
 const keep=list.slice(-ASK_HISTORY_MAX);
 if(!askStoreBroken){try{sessionStorage.setItem(ASK_HISTORY_KEY,JSON.stringify(keep));return}catch{askStoreBroken=true}}
 askHistoryMemory=keep}
function askHistoryToSend(){
 // Newest turns are kept while the chat is short enough; the oldest turn is dropped first (spec item 4).
 // 10,000 characters of history plus a 3,000-character question stays inside the proxy's 32 KiB body cap.
 const turns=askHistory(),out=[];let used=0;
 for(let i=turns.length-1;i>=0;i--){const {q,a}=turns[i];const size=q.length+a.length;
  if(used+size>ASK_HISTORY_CAP)break;used+=size;out.unshift({q,a})}
 return out}
function AskQwen({gpu,ai,slim=false,task=false}){
 const [homelab,setHomelab]=useState(()=>{try{return localStorage.getItem('qwenHomelab')==='1'}catch{return false}});
 const [prompt,setPrompt]=useState(''),[target,setTarget]=useState(()=>{try{const saved=localStorage.getItem('qwenTarget');return ASK_TARGETS.includes(saved)?saved:'a310'}catch{return 'a310'}}),[job,setJob]=useState(null),[posting,setPosting]=useState(false),[error,setError]=useState(''),[expanded,setExpanded]=useState(true),[focused,setFocused]=useState(false),[history,setHistory]=useState(askHistory());
 const jobRef=useRef(null),version=useRef(0),mounted=useRef(true),requestRef=useRef(null),collapsedRef=useRef(false);
 const active=posting||['queued','loading','generating','busy'].includes(job?.status);
 // "· off" means the PC is truly unreachable: llama down alone is not enough, because Basalt and the KV router run on the
 // same PC and can be up while llama-server is stopped (15 Nov audit).
 const pcOff=!pcOnlineOf(ai);
 // A finished answer joins this tab's chat, once: a reload or another poll of the same job must not store a copy.
 const appendTurn=result=>{
  if(result?.status!=='complete'||typeof result.answer!=='string'||!result.answer)return;
  const q=typeof result.prompt==='string'?result.prompt:'';if(!q)return;
  const list=askHistory(),last=list[list.length-1];
  if(last&&last.q===q&&last.a===result.answer)return;
  saveAskHistory([...list,{q,a:result.answer,model:typeof result.model==='string'?result.model:'',at:Math.floor(Date.now()/1000)}]);
  setHistory(askHistory())};
 const accept=result=>{if(!['idle','queued','loading','generating','complete','failed','busy'].includes(result?.status))throw Error('Invalid model status');jobRef.current=result;setJob(result);if(result?.status==='complete')appendTurn(result)};
 useEffect(()=>{
  mounted.current=true;let timer,controller,checkId=0;
  const busyNow=()=>['queued','loading','generating','busy'].includes(jobRef.current?.status);
  async function check(){
   // Hidden tab and nothing in flight: skip this poll (it resumes when the tab is shown again).
   if(document.hidden&&!busyNow()){timer=setTimeout(check,15000);return}
   const current=version.current,readId=++checkId;controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),12000);
   try{const response=await fetch('/api/qwen',{cache:'no-store',signal:controller.signal});if(!response.ok)throw Error();const result=await response.json();if(mounted.current&&current===version.current&&readId===checkId){accept(result);setError('')}}
   catch{if(mounted.current&&current===version.current&&readId===checkId)setError('Model status unavailable. Checking again shortly.')}
   finally{clearTimeout(timeout);
    // Collapsed Ask AI (Spec C, Part D): one fetch on mount, then quiet until the card is expanded or a job is active.
    if(mounted.current&&readId===checkId&&(busyNow()||!collapsedRef.current))timer=setTimeout(check,busyNow()?3000:15000)}
  }
  requestRef.current=()=>{clearTimeout(timer);controller?.abort();check()};check();
  const vis=()=>{if(!document.hidden&&(!collapsedRef.current||busyNow()))requestRef.current()};document.addEventListener('visibilitychange',vis);
  return()=>{mounted.current=false;clearTimeout(timer);controller?.abort();document.removeEventListener('visibilitychange',vis)};
 },[]);
 async function submit(event){
  event.preventDefault();const text=prompt.trim();if(!text||text.length>3000||active)return;
  version.current++;setPosting(true);setError('');setExpanded(true);
  window.dispatchEvent(new Event('homelab-ai-action'));
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),15000);
  try{const response=await fetch('/api/qwen',{method:'POST',headers:{'Content-Type':'application/json','X-Qwen-Request':'1'},body:JSON.stringify({prompt:text,target,homelab,history:askHistoryToSend()}),signal:controller.signal});const result=await response.json();if(!mounted.current)return;
   if(response.status===409){accept({...result,status:'busy',error:result.error||'The local model is in use. Waiting for it to become available.'});requestRef.current?.();}
   else if(!response.ok){setError(result.error||'The question could not be accepted.');}
   else{accept(result);requestRef.current?.();
    // Android app (v1.9): follow this question and notify when its answer is ready while you're in another app.
    if(result?.id&&['queued','loading','generating'].includes(result.status)){try{window.AndroidBridge?.watchAnswer?.(String(result.id))}catch{}}}
  }catch{if(mounted.current){setError('Could not confirm the request. Check model status before trying again.');requestRef.current?.()}}
  finally{clearTimeout(timeout);if(mounted.current)setPosting(false)}
 }
 // The answer on screen now is the newest stored turn: show it once, not again above the input.
 const shownTurns=(()=>{const list=history,i=list.length-1;
  return job?.status==='complete'&&i>=0&&list[i].q===job.prompt&&list[i].a===job.answer?list.slice(0,i):list})();
 const perf=job?.performance||{};
 const collapsed=slim&&!focused&&!prompt&&!active&&job?.status!=='complete';
 collapsedRef.current=collapsed;
 // Expanding the collapsed card resumes the /api/qwen loop (one mount fetch happened already, Spec C Part D).
 useEffect(()=>{if(!collapsed)requestRef.current?.()},[collapsed]);
  // On touch, the first tap only expands the box; a second tap brings up the keyboard.
 const coarse=useMemo(()=>window.matchMedia('(pointer: coarse)').matches,[]),[typing,setTyping]=useState(false),tapCollapsed=useRef(false);
 const noKbd=coarse&&slim&&!typing;
 useEffect(()=>{if(collapsed)setTyping(false)},[collapsed]);
  const sectionRef=useRef(null),lastCollapsed=useRef(collapsed),anim=useRef(null);
  // Text shared from another Android app (window.__homelabAsk): fill the box, show it, focus it; you pick the model and send.
  useEffect(()=>{if(!task)return;const take=()=>{const p=window.__homelabPendingAsk;if(!p)return;window.__homelabPendingAsk=null;if(p.text)setPrompt(p.text);setExpanded(true);
   setTimeout(()=>{sectionRef.current?.scrollIntoView({block:'center',behavior:'smooth'});document.getElementById('qwen-prompt')?.focus({preventScroll:true})},350)};
   take();window.addEventListener('homelab-ask',take);return()=>window.removeEventListener('homelab-ask',take)},[task]);
 useLayoutEffect(()=>{const el=sectionRef.current;if(!el)return;
  const flip=lastCollapsed.current!==collapsed;
  // 27 Nov audit, O2: expand/collapse animates transform + opacity only (never height/margin), max 300 ms.
  if(flip&&!window.matchMedia('(prefers-reduced-motion: reduce)').matches&&el.animate){
   anim.current?.cancel();
   const a=el.animate([{opacity:.55,transform:'translateY(-6px) scale(.99)'},{opacity:1,transform:'none'}],{duration:260,easing:'cubic-bezier(0.2,0,0,1)'});
   anim.current=a;a.onfinish=a.oncancel=()=>{if(anim.current===a)anim.current=null};
   if(!collapsed)el.querySelectorAll('.qwen-heading,label[for=qwen-prompt],.qwen-help,.qwen-status,.qwen-gpu').forEach((c,i)=>c.animate([{opacity:0,transform:'translateY(-8px)'},{opacity:1,transform:'none'}],{duration:240,delay:i*30,easing:'cubic-bezier(0.2,0,0,1)',fill:'backwards'}));
  }
  lastCollapsed.current=collapsed});
  const labels={idle:'Ready',queued:'Queued',loading:'Loading model',generating:'Writing answer',complete:'Answer ready',failed:'Request failed',busy:'Model in use'};
 return <section ref={sectionRef} className={'qwen-section'+(collapsed?' qwen-collapsed':'')+(slim?' qwen-slim':'')+(task?' ai-task ai-task--ask':'')} aria-labelledby="qwen-heading"><div className="qwen-heading">{task&&<span className="ai-task__icon"><Icon name="psychology" size={24}/></span>}<h2 id="qwen-heading">{task?'Quick ask':'Ask AI'}</h2><span className="qwen-model">{job?.model&&['queued','loading','generating'].includes(job.status)?job.model:targetLabel(target)}</span></div><div className="m3-card m3-card--outlined panel qwen-panel">{history.length>0&&<div className="qwen-history"><div className="qwen-history-bar"><button className="m3-btn m3-btn--text m3-state text-button qwen-new-chat" type="button" disabled={active} onClick={()=>{haptic('tap');saveAskHistory([]);setHistory([])}}>New chat</button><p className="source-note">Switching the model keeps this chat.</p></div>{shownTurns.map((t,i)=><div className="qwen-turn" key={i}><p className="qwen-history-question"><strong>Question</strong>{t.q}</p><div className="qwen-history-answer"><SafeMarkdown text={t.a}/></div><p className="source-note">{t.model||'Model not named'}</p></div>)}</div>}<form onSubmit={submit} onFocus={()=>setFocused(true)} onBlur={ev=>{if(!ev.currentTarget.contains(ev.relatedTarget))setFocused(false)}}><label htmlFor="qwen-prompt">Your question</label><div className="qwen-input-row"><textarea id="qwen-prompt" readOnly={noKbd} onPointerDown={()=>{tapCollapsed.current=collapsed}} onClick={e=>{if(noKbd&&!tapCollapsed.current){const t=e.currentTarget;setTyping(true);t.readOnly=false;t.blur();t.focus()}}} onKeyDown={ev=>{if(ev.key==='Enter'&&(ev.metaKey||ev.ctrlKey)){ev.preventDefault();submit(ev)}}} rows={collapsed?1:2} maxLength="3000" value={prompt} onChange={event=>setPrompt(event.target.value)} placeholder={homelab?'How busy is the scratch disk right now?':(slim&&collapsed?'Ask AI a question…':'Ask anything, or enable homelab data below…')} aria-describedby="qwen-help qwen-count"/><MenuSelect className="m3-select--qwen qwen-target" aria-label="Which model answers" value={target} disabled={active} onChange={v=>{haptic('tap');setTarget(v);try{localStorage.setItem('qwenTarget',v)}catch{}}}
  options={[{value:'a310',label:'Nemotron Bolt E4B · small, always on',group:'Unraid (A310)'},
   ...ASK_PC_MODELS.map(id=>({value:'pc:'+id,label:askLabel(id),disabled:ai?.desktop?.online===false,group:`Gaming PC${pcOff?' · off':''}`})),
   {value:'auto',label:"Auto · PC if it's on, else Unraid"}]}/><button className="m3-btn m3-btn--filled m3-state primary-button" disabled={!prompt.trim()||!job} aria-disabled={active===true} onClick={ev=>{if(active)ev.preventDefault()}} type="submit"><span>{posting?'Submitting…':active?'Please wait':'Ask'}</span><Icon name="arrow" size={18}/></button></div><div className="qwen-help"><div className="qwen-help__top"><button type="button" className={'m3-chip m3-state'+(homelab?' has-icon':'')} aria-pressed={homelab} disabled={active} onClick={()=>{haptic('tap');const v=!homelab;setHomelab(v);try{localStorage.setItem('qwenHomelab',v?'1':'0')}catch{}}}>{homelab&&<Icon name="check" size={18}/>}Include homelab data</button><span id="qwen-count">{prompt.length}/3000</span></div><p id="qwen-help">{homelab?'Adds current host, disk, service, network and log readings, with instructions to stick to them.':'Asks the model directly, with no system prompt or homelab data.'} Chat history stays in this tab; no actions.</p></div></form><div className="qwen-status" role="status" aria-live="polite"><span className={active?'qwen-progress':''}>{posting?'Submitting question':job?labels[job.status]:'Checking model status'}</span>{['queued','loading','generating','busy'].includes(job?.status)&&<p>{job?.model?.includes('gaming PC')?'Answering on the Gaming PC. Switching its loaded model can add 10–30 seconds.':'The A310 model loads in about 12 seconds and stops after the answer.'}</p>}</div>{job?.fallback&&<p className="source-note">{job.fallback}</p>}{job?.model?.includes('gaming PC')&&['loading','generating','complete'].includes(job.status)&&<div className="qwen-gpu">Answered on the Gaming PC (RTX 5070 Ti)</div>}{active&&valid(job?.started_at)&&<p className="source-note">Elapsed {num(Math.max(0,Date.now()/1000-job.started_at))}s{valid(job?.load_seconds)?` · Model loaded in ${num(job.load_seconds,1)}s`:''}</p>}{job?.status==='complete'&&<><div className="qwen-performance"><span><strong>{num(perf.tokens_per_second,1)}</strong> tokens/s</span><span><strong>{num(perf.input_tokens)}</strong> input tokens</span><span><strong>{num(perf.output_tokens)}</strong> output tokens</span>{valid(job.load_seconds)&&<span>Load <strong>{num(job.load_seconds,1)}s</strong></span>}<span>Model <strong>{job.model||'—'}</strong></span><span>Generation <strong>{num(perf.generation_seconds,1)}s</strong></span><span>Total <strong>{num(job.total_seconds,1)}s</strong></span></div><p className="source-note">Output tokens and generation speed include internal reasoning. Speed appears after completion.</p></>}{error&&<p className="source-note error" role="alert">{error}</p>}{job?.status==='busy'&&job.error&&<p className="source-note">{job.error}</p>}{job?.status==='failed'&&<p className="source-note error">{job.error||'The model could not finish this question. You can try again.'}</p>}{job?.status==='complete'&&<div className="qwen-result"><button className="m3-btn m3-btn--text m3-state text-button" type="button" aria-expanded={expanded} aria-controls="qwen-answer" onClick={()=>setExpanded(value=>!value)}>{expanded?'Hide answer':'Read answer'}<Icon name={expanded?'up':'down'} size={16}/></button>{expanded&&<div id="qwen-answer">{job.prompt&&<p className="qwen-question"><strong>Question</strong>{job.prompt}</p>}<div className="qwen-answer"><SafeMarkdown text={job.answer||'No answer was returned.'}/></div>{valid(job.context_at)&&<p className="source-note">Readings captured {new Date(job.context_at*1000).toLocaleString()}</p>}{job.context_note&&<p className="source-note">{job.context_note}</p>}<p className="source-note">Model interpretation · verify before making changes.</p><QwenEvidence evidence={job.evidence}/></div>}</div>}</div></section>
}
// "This is fine" (item 5): Ryan's judgement about a log pattern, saved by the dashboard under the action guard and
// read back by the nightly runner, so the model is told what he already decided. It never hides a finding, never
// changes a verdict, and never touches a service: the only thing it writes is one small file on the dashboard.
const FINE_LIMIT=200;
let fineCache=null,fineLoaded=false,finePromise=null,fineWaiters=new Set();
async function loadFineMarks(force=false){
 if(finePromise&&!force)return finePromise;
 const run=(async()=>{try{const r=await fetch('/api/nightly-fine',{cache:'no-store',headers:{Accept:'application/json'}});
  if(!r.ok)throw new Error(`HTTP ${r.status}`);const list=(await r.json()).fine||[];
  fineCache=Object.fromEntries(list.filter(m=>m&&m.id).map(m=>[m.id,m]));fineLoaded=true}catch{fineCache=null}
  finally{if(finePromise===run)finePromise=null;fineWaiters.forEach(fn=>fn(fineCache))}})();
 finePromise=run;return run}
function useFineMarks(){const [marks,setMarks]=useState(fineCache);
 useEffect(()=>{const fn=m=>setMarks(m);fineWaiters.add(fn);if(!fineLoaded)loadFineMarks();else setMarks(fineCache);
  return()=>{fineWaiters.delete(fn)}},[]);return marks}
function FineMark({group}){
 const marks=useFineMarks(),mark=marks&&marks[group.id]||null;
 const [open,setOpen]=useState(false),[reason,setReason]=useState(''),[saving,setSaving]=useState(false),[note,setNote]=useState('');
 const reasonRef=useRef();
 const day=ts=>ts?new Date(ts*1000).toLocaleDateString([],{month:'short',day:'numeric'}):'';
 async function send(path,body,failure){try{const d=await postAction(path,body);
  if(d.ok){setOpen(false);setReason('');setNote('');await loadFineMarks(true);return true}
  setNote(d.error||failure)}catch{setNote(failure)}return false}
 async function markFine(){if(saving)return;setSaving(true);
  await send('/api/action/nightly-fine',{id:group.id,host:group.host,level:group.level,
   pattern:group.message||group.summary,reason:reason.slice(0,FINE_LIMIT)},'The dashboard did not save the mark.');
  setSaving(false)}
 async function undoFine(){if(saving)return;setSaving(true);
  await send('/api/action/nightly-fine-remove',{id:group.id},'The dashboard did not remove the mark.');
  setSaving(false)}
 return <div className="nightly-fine">
  {mark&&<p className="nightly-fine-mark"><Icon name="check" size={16}/>You marked this as fine {day(mark.marked_at)}{mark.reason?` — ${mark.reason}`:''}</p>}
  <div className="nightly-fine-actions">
   {mark?<button type="button" className="m3-btn m3-btn--text m3-state text-button" aria-disabled={saving||undefined} onClick={()=>{if(!saving)undoFine()}}>Not fine any more</button>
    :<button type="button" className="m3-btn m3-btn--tonal m3-state secondary-button" aria-disabled={saving||undefined} aria-expanded={open}
      onClick={()=>{if(!saving)setOpen(v=>{if(!v)requestAnimationFrame(()=>reasonRef.current?.focus());return !v})}}>{saving?'Saving…':open?'Cancel':'This is fine'}</button>}
   {open&&!mark&&<span className="nightly-fine-reason"><input ref={reasonRef} type="text" maxLength={FINE_LIMIT} value={reason}
     aria-label="Why this is fine (optional, one line)" placeholder="Why — optional" onChange={e=>setReason(e.target.value.slice(0,FINE_LIMIT))}/>
    <button type="button" className="m3-btn m3-btn--tonal m3-state secondary-button" aria-disabled={saving||undefined} onClick={()=>{if(!saving)markFine()}}>Save mark</button></span>}
  </div>
  {note&&<p className="source-note error" role="status">{note}</p>}
  {marks===null&&<p className="source-note" role="status">Your saved marks could not be read, so this group may already be marked.</p>}
 </div>}
function NightlyReview({activity}){
 const r=activity?.nightly,[expandedOverride,setExpandedOverride]=useState(null);
 const date=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'—';
 const age=r?.completed_at?Date.now()/1000-r.completed_at:null,old=age!==null&&age>36*3600;
 const interrupted=r&&['running','waiting_backup','waiting_resources'].includes(r.status)&&Date.now()/1000-r.updated_at>2*3600;
 const hasFull=Array.isArray(r?.evidence?.groups);
 const hasAct=(r?.findings||[]).some(f=>f.verdict==='act');
 const collapsed=r?.status!=='failed'&&!interrupted&&!hasAct;
 const expanded=expandedOverride??!collapsed;
 const labels={complete:old?'Older report':'Reviewed',waiting_backup:'Waiting for backup',waiting_resources:'Waiting for resources',running:'Reviewing',failed:'Run failed'};
 const headLine=r?.status==='complete'?`${num(r.evidence?.distinct_groups)} log ${r.evidence?.distinct_groups===1?'group':'groups'} found`:r?'Nightly review':'First run pending';
 const headSub=r?.completed_at?`Finished ${date(r.completed_at)}`:'Runs after the 3 AM backup finishes';
 return <section className="nightly-section" aria-label="Nightly log review"><article className={'m3-card m3-card--outlined panel nightly-panel'+(expanded?' is-expanded':' is-collapsed')}>
  <button type="button" className="nightly-head m3-state" aria-expanded={expanded} aria-controls="nightly-body" onClick={()=>setExpandedOverride(!(expandedOverride??!collapsed))}>
   <span className="icon-tile"><Icon name="book"/></span>
   <span className="nightly-head__text"><strong>{headLine}</strong><small>{headSub} · <span className="mono">3 AM · New York time</span>{r?.model_label?` · ${r.model_label}`:''}{r?.load_seconds?` · loaded in ${num(r.load_seconds,0)} s`:''}</small></span>
   <Badge state={r?.status==='failed'?false:interrupted?'warn':null} label={r?interrupted?'Run overdue':labels[r.status]||'Unknown':'Scheduled'}/>
   <Icon name={expanded?'up':'down'} size={22} className="nightly-chevron"/>
  </button>
  {expanded&&<div className="nightly-body" id="nightly-body">
   {activity?.nightly_source_available===false&&<p className="source-note error">Report source unavailable. Showing the last received report.</p>}
   {interrupted&&<p className="source-note error">No progress reported for over two hours. The run may have stopped.</p>}{r?.fallback_reason&&<p className="source-note">Model note: {r.fallback_reason}.</p>}{r?.skipped_groups?.length>0&&<p className="source-note">{r.skipped_groups.length} log group{r.skipped_groups.length>1?'s':''} skipped ({[...new Set(r.skipped_groups.map(g=>g.reason))].join(', ')}). The rest were reviewed.</p>}
   {r?.status!=='complete'&&<p className="muted">{r?.notes||'The local model loads for the review and stops when it finishes.'}</p>}
   {r?.status==='complete'&&!hasFull&&<p className="muted">Loading full nightly report…</p>}
   {r?.status==='complete'&&hasFull&&<><div className="nightly-facts"><span><strong>{num(r.evidence?.matched_entries)}</strong> matching log {r.evidence?.matched_entries===1?'entry':'entries'}</span><span><strong>{num(r.evidence?.files_scanned)}</strong> host log{r.evidence?.files_scanned===1?'':'s'} scanned</span><span>{date(r.evidence?.window_start)} – {date(r.evidence?.window_end)}</span></div>
   <p className="nightly-scope">{r.evidence?.scope?`${r.evidence.scope}. `:''}{r.evidence?.coverage_limited?'Some log coverage is missing; this report cannot establish a clean day.':'Review covers retained, timestamped entries within the scan limits.'}{r.evidence?.groups_omitted_from_model>0?` ${r.evidence.groups_omitted_from_model} ${r.evidence.groups_omitted_from_model===1?'group was':'groups were'} not sent to the model.`:''}{r.findings?.some(f=>f.withheld_reason)?` Withheld model explanations: ${r.findings.filter(f=>f.withheld_reason).length}.`:''}</p>
   <div className="nightly-findings">{(()=>{const order={act:0,watch:1,ignore:2};const fOf=id=>(r.findings||[]).find(f=>f.group_id===id);return [...(r.evidence?.groups||[])].sort((a,b)=>(order[fOf(a.id)?.verdict]??3)-(order[fOf(b.id)?.verdict]??3)).map(g=>{const finding=fOf(g.id);return <article key={g.id}><h4>{g.host} <span>{g.level} · {num(g.count)} matching {g.count===1?'entry':'entries'}</span></h4><p className="nightly-pattern">{g.message}</p><p className="source-note">First: {date(g.first_at)} · Last: {date(g.last_at)}</p><p className="nightly-verified">Service state at review: {{running_again:'running again',running:'running',failed:'failed',restarting:'restarting',stopped:'stopped',unverified:'unverified'}[g.current_service_state?.state]||'unverified'}</p>{finding&&<div className="nightly-model-note"><div className="nightly-note-head"><small>{finding.withheld_reason?'Explanation withheld':'Model interpretation'}{finding.repeated&&finding.repeat_nights>1?` · repeated (${num(finding.repeat_nights)} nights)`:''}</small>{finding.verdict&&<Badge state={{act:false,watch:'warn',ignore:null}[finding.verdict]} label={finding.verdict}/>}</div><p>{finding.interpretation}</p>{finding.next&&<p className="nightly-next"><strong>Next:</strong> {finding.next}</p>}</div>}<FineMark group={g}/></article>})})()}{!r.evidence?.groups?.length&&<p>No entries matched the monitor’s warning/critical patterns. This is not a full system-health check.</p>}<p className="source-note">{r.model} · A310 · {num(r.inference_seconds)}s including model load · suggestions only{r.model_output_truncated?' · output limit reached':''}</p></div></>}
  </div>}
 </article></section>
}

function LogGroups({source}){
 const [showAll,setShowAll]=useState(false);const window=source.log_window,groups=source.log_groups;
 if(!Array.isArray(groups))return source.last_alert?<><SourceNote source={source}/><LogNotice source={source}/></>:null;
 const fresh=sourceFresh(source)&&window?.observed_at&&Date.now()/1000-window.observed_at<45;
 const date=ts=>ts?new Date(ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit'}):'Unknown';
 const labels={running_again:'Running again',running:'Running now',failed:'Failed now',restarting:'Restarting',stopped:'Stopped now',unverified:'Status unverified'};
 return <section className="log-groups" aria-label="Recent log groups"><header className="section-heading"><div><h2>Recent log groups <span className="count">{groups.length}</span></h2><p className="log-window-note">{window?.returned} latest entries · repeats grouped · counts cover this returned window</p></div></header>{!fresh&&<p className="source-note error">Log readings are stale. Current service status is unverified.</p>}
 {!groups.length&&<p className="muted">No entries returned by the log source.</p>}
 <div className="log-group-list">{(showAll?groups:groups.slice(0,3)).map(g=>{
 const status=g.service_status||{},checked=fresh&&status.checked_at&&Date.now()/1000-status.checked_at<=90,state=checked?status.state:'unverified';
 const known=g.host==='utilities'&&g.unit==='filebrowser.service';
 return <article className={'m3-card m3-card--outlined panel log-group '+(['running','running_again'].includes(state)?'log-running':'')} key={g.id}>
 <header className="log-group-heading"><div><h3>{known?'FileBrowser':g.unit||g.host}<span className="log-group-host">{g.host} · {g.level}</span></h3></div><Badge state={['running','running_again'].includes(state)?true:['failed','restarting'].includes(state)?false:state==='unverified'||!labels[state]?'warn':null} label={labels[state]||labels.unverified}/></header>
 <p className="log-group-summary">{g.summary}</p><div className="log-group-times"><strong>{num(g.count)} matching {g.count===1?'entry':'entries'}</strong><span>First {date(g.first_at)}</span><span>Last {date(g.last_at)}</span></div>
 <div className="log-current-state">{checked&&state!=='unverified'?<><span>{['running','running_again'].includes(state)?`Service running since ${date(status.active_since)}`:`Service ${status.active||'unknown'} · ${status.sub||'unknown'}`}</span><span>Checked {date(status.checked_at)}</span></>:<span>Current service state has not been verified.</span>}</div>
 <details className="log-entry-details"><summary>Latest full entry</summary><p className="log-message">{g.message}</p></details><FineMark group={g}/>
 {known&&<a className="m3-btn m3-btn--text m3-state text-button" href="http://192.168.0.13:6501" target="_blank" rel="noreferrer">Open FileBrowser <Icon name="external" size={15}/></a>}
 </article>})}</div>{groups.length>3&&<button className="secondary-button log-more" aria-expanded={showAll} onClick={()=>setShowAll(v=>!v)}>{showAll?'Show fewer groups':`Show all ${groups.length} groups`}</button>}</section>
}

function LogNotice({source}){
 const event=source.latest_event,message=event?.msg||source.last_alert||'',long=message.length>300;
 const [expanded,setExpanded]=useState(false);useEffect(()=>setExpanded(false),[message]);
 return <section className="notice log-notice" aria-label="Latest log entry"><Icon name="bell" size={20}/><div className="log-notice-content"><div className="log-notice-heading"><strong>Latest log entry</strong>{event&&<span className="log-event-meta">{event.level} · {event.host} · {Number.isFinite(+event.ts)&&<time dateTime={new Date(event.ts*1000).toISOString()}>{new Date(event.ts*1000).toLocaleString()}</time>}</span>}</div><p className="log-message">{long&&!expanded?message.slice(0,300)+'…':message}</p>{long&&<button className="text-button log-expand" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>{expanded?'Show less':'Show full entry'}</button>}{!source.last_alert_full&&<p className="log-detail-note">Full entry unavailable. The log source supplied this shortened summary.</p>}<a className="text-button log-open" href={serviceUrl('syslog')||'https://logs.lan'} target="_blank" rel="noreferrer">Open logs <Icon name="external" size={15}/></a></div></section>
}
// Overview side column: compact backup status (cloud, Proxmox jobs, parity) linking to Infrastructure.
function BackupSummary({activity,cb,onOpen,failed=false}){
  const r=activity?.recovery||{},now=Date.now()/1000,ago=t=>!t?'never':fmtRelative(now-t)||'—';
  // Readings older than 3 min are shown as no current reading, never as a tick (the Infra cards already treat them so).
  const live=x=>x?.observed_at&&now-x.observed_at<180;
  const cloudOk=cb?.last_success&&!cb.last_failed_start&&now-cb.last_success<36*3600,jobOk=r.backup?.latest?.status==='OK',parity=live(r.parity)?r.parity:null,backupLive=live(r.backup);
  const rows=[['cloud','Cloud backup',!cb?(failed?'No current reading':'Checking…'):cb.running?'Uploading now':cb.last_failed_start?'Last run failed':cb.last_success?`Last success ${ago(cb.last_success)}`:'First upload pending',!cb?null:cb.running?null:!!cloudOk],
    ['dns','Proxmox backup jobs',!backupLive?(r.backup?'No current reading':'Checking…'):r.backup.latest?`${r.backup.latest.status==='OK'?'Succeeded':'Failed'} ${ago(r.backup.latest.finished_at)}`:'No job reported',backupLive&&r.backup.latest?jobOk:null],
    ['shield','Unraid parity',!parity?(r.parity?'No current reading':'Checking…'):parity.operation==='running'?'Check running':(parity.assigned_disks||[]).some(d=>d.status!=='DISK_OK')?'Disk fault':'Disks OK',!parity?null:parity.operation==='running'?null:!(parity.assigned_disks||[]).some(d=>d.status!=='DISK_OK')]];
  const bad=rows.some(x=>x[3]===false),missing=rows.some(x=>x[2]==='No current reading');
  return <article className={'ov-status'+(bad?' ov-status--bad':'')}><header className="ov-status__head"><h3>Backups</h3><Chip compact tone={bad?'error':rows.every(x=>x[3])?'success':'neutral'} icon={bad?'error':rows.every(x=>x[3])?'check_circle':'schedule'}>{bad?'Needs a look':rows.every(x=>x[3])?'Protected':missing?'No reading':'Checking'}</Chip></header>
    <ul className="m3-list">{rows.map(([ic,h,sup,ok])=><ListItem key={h} icon={ok===false?'error':ok?'check_circle':ic} headline={h} supporting={sup} className={ok===false?'is-bad':ok?'is-ok':''}/>)}</ul>
    <Button variant="text" icon="arrow_forward" onClick={onOpen}>Backups & recovery</Button></article>;
}
// Restore drill (SPEC-backup-restore-verify-20261210): a monthly drill on Proxmox unpacks every real
// backup into a temp dir and checks what came out (sqlite integrity_check, toml/json parse, caddy
// validate, zstd -t). One row, fed by /var/lib/homelab-restore-verify/last.json through the Proxmox
// host probe and /api/storage. Nothing here runs a restore: it reports what the drill proved.
function RestoreDrill({drill}){
 const now=Date.now()/1000;
 const when=t=>t>0?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'never';
 const head=sub=><div className="panel-title"><span className="icon-tile"><Icon name="backup"/></span><div><h3>Restore drill</h3><p>{sub}</p></div></div>;
 if(!drill)return <section className="restore-drill"><article className="m3-card m3-card--outlined panel recovery-card"><header className="panel-header">{head('Proxmox, 1st of each month: every backup unpacked in a temp dir and checked')}<Badge state={null} label="No drill yet"/></header><p className="source-note" style={{margin:0}}>No report from Proxmox yet. The drill writes its result to last.json and runs on the 1st of each month.</p></article></section>;
 const failed=(drill.targets||[]).filter(t=>!t.passed),stale=drill.stale===true,bad=drill.failed_required>0||stale;
 const days=Math.max(0,Math.round((now-(drill.verified_at||0))/86400));
 // A target that is not gating (a retired job) still shows in the details, never as an alert.
 return <section className="restore-drill"><article className={'m3-card m3-card--outlined panel recovery-card'+(bad?' is-bad':'')}><header className="panel-header">{head('Every backup unpacked in a temp dir and checked · Proxmox, 1st of each month')}<Badge state={!bad} label={bad?drill.failed_required>0?'Failed':'Overdue':'Verified'}/></header><strong className="recovery-value">{num(drill.passed||0)} / {num(drill.total||0)} targets OK</strong><p>Last verified {when(drill.verified_at)}{drill.verified_at?` · ${fmtRelative(now-drill.verified_at)||'—'}`:''} · {num(drill.required||0)} gating</p>{stale&&<p className="source-note error">No drill report in {num(days)} days; it should have run on the 1st.</p>}{failed.length>0?<details className="m3-disclosure"><summary><Icon name="warning" size={20}/><span>{num(failed.length)} target{failed.length===1?'':'s'} did not verify</span></summary><ul>{failed.map(t=><li key={t.target}><strong>{t.target}</strong>{t.required?'':' · not gating'}{t.archive?` · ${t.archive}`:''}{t.detail?` · ${t.detail}`:''}</li>)}</ul></details>:<p className="source-note">All {num(drill.total||0)} targets verified{drill.duration_s?` in ${num(drill.duration_s)} s`:''}.</p>}</article></section>;
}
function RecoveryPanel({activity,children}){
 const r=activity?.recovery||{},stamp=activity?.latest?.ts,live=stamp&&Date.now()/1000-stamp<45;
 const fresh=s=>live&&s?.observed_at&&Date.now()/1000-s.observed_at>=0&&Date.now()/1000-s.observed_at<180;
 const b=fresh(r.backup)?r.backup:null,p=fresh(r.parity)?r.parity:null;
 const coverage=b?.coverage,missing=coverage?.status==='checked'?coverage.uncovered||[]:null;
 const skipped=g=>g.status==='stopped';
 const gaps=(missing||[]).filter(g=>!skipped(g)),off=(missing||[]).filter(skipped);
 const guestName=g=>g.name&&!g.name.includes(String(g.vmid))?`${g.name} · ${g.vmid}`:g.name||`Guest ${g.vmid}`;
 const date=t=>t>0?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'Unknown';
 // Same wording as every other age on the page: minutes, then whole hours, then days.
 const age=t=>{if(!(t>0))return 'Unknown';return fmtRelative(Date.now()/1000-t)||'—';};
 const complete=p?.operation==='idle'&&p?.last_exit===0&&p?.last_started_at>0&&p?.last_finished_at>=p?.last_started_at;
 const assigned=p?.assigned_disks||[],faults=assigned.filter(d=>d.status!=='DISK_OK');
 const result=p?p.operation==='running'?'Running':p.operation==='paused'?'Paused':p.operation==='unknown'?'Unknown':complete?'Completed':p.last_exit!=null&&p.last_exit!==0?'Incomplete':'Unknown':'Unknown';
 return <section className="recovery-section"><div className="section-heading"><h2>Backups, off-site & parity</h2></div><div className="two-grid"><article className="m3-card m3-card--outlined panel recovery-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="clock"/></span><div><h3>Proxmox backup jobs</h3><p>Latest recorded backup job</p></div></div><Badge state={b?.latest?.status?b.latest.status==='OK':null} label={b?.running?'Running':b?.latest?.status==='OK'?'Succeeded':b?.latest?.status?'Check job':'Unknown'}/></header><strong className="recovery-value">{b?.last_success?age(b.last_success.finished_at):'—'}</strong><p>Last success · {date(b?.last_success?.finished_at)}</p><p>Latest job · {date(b?.latest?.finished_at)}{b?.latest?.status&&b.latest.status!=='OK'?` · ${b.latest.status}`:''}</p><div className="backup-coverage" role={gaps.length?'alert':undefined}>{missing===null?<p className="source-note">Backup coverage unknown</p>:<><p className={gaps.length?'source-note error':'source-note'}><strong>{coverage.covered} / {coverage.total-off.length} guests in enabled backup jobs</strong></p>{gaps.length>0&&<><p className="source-note error">Not covered:</p><ul>{gaps.map(g=><li key={g.vmid}>{guestName(g)} · {g.status}</li>)}</ul></>}{off.length>0&&<p className="source-note">Not backed up by choice: {off.map(guestName).join(', ')}</p>}<p className="source-note">Schedule membership; each guest still needs a successful archive.</p></>}</div><footer className="host-footer"><span>Memos & Open WebUI restore-tested Oct 20, 2026</span><a href={serviceUrl('pve')||'https://proxmox.lan'} target="_blank" rel="noreferrer">Proxmox <Icon name="external" size={14}/></a></footer></article><article className="m3-card m3-card--outlined panel recovery-card"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="shield"/></span><div><h3>Unraid parity</h3><p>Array {p?.array_state?.toLowerCase()||'unknown'}</p></div></div><Badge state={!p?null:faults.length?false:assigned.length?true:null} label={!p?'Unknown':faults.length?'Check disks':assigned.length?'Assigned disks OK':'Unknown'}/></header><strong className="recovery-value">{result}</strong><p>{p?.operation==='idle'?'Last check':'Current operation'} · {p?.action?.startsWith('check')?'Parity check':p?.action?.startsWith('recon')?'Disk rebuild':p?.action?.startsWith('clear')?'Disk clearing':'Operation'}{p?.operation==='running'||p?.operation==='paused'?` · ${num(p.position/p.size*100,1)}%`:''}</p><p>{complete?`${date(p.last_finished_at)} · ${num(p.last_errors)} sync errors`:p?.operation==='running'||p?.operation==='paused'?'Completion pending':p?.last_exit?`Last operation exit code ${p.last_exit}`:'No completed check reported'}</p>{faults.length>0&&<p className="source-note error">{faults.map(d=>`${d.name}: ${d.status}`).join(' · ')}</p>}<footer className="host-footer"><span>{p?.operation==='idle'?'No check running':p?.operation==='running'?'Operation in progress':p?.operation==='paused'?'Operation paused':'Status unavailable'}</span><a href={`${serviceUrl('unraid')||'https://nas.lan'}/Main`} target="_blank" rel="noreferrer">Unraid <Icon name="external" size={14}/></a></footer></article>{children}</div></section>
}

const navigation=[['overview','Overview','home'],['services','All services','grid'],['ai','Local AI','terminal'],['media','Media & downloads','play'],['network','Network & DNS','network'],['fleet','Hosts & containers','layers'],['storage','Storage','disk'],['ops','Operations','server']];
// Inside the Android app (its WebView exposes AndroidBridge before page scripts run): app-only CSS hangs off html.in-app.
if(typeof window!=='undefined'&&window.AndroidBridge)document.documentElement.classList.add('in-app');
// Biometric action gate (spec v1.11 item B): the Android app asks natively for auth before a disruptive
// action. Cancelled means the action is NOT sent and a short snackbar shows. Browsers without the bridge
// are unchanged. The native side answers through window.__homelabAuthResult(id, {ok, reason}).
const __authPending=new Map();
let __authSeq=0;
if(typeof window!=='undefined'){
  window.__homelabAuthResult=(id,result)=>{const r=__authPending.get(id);if(!r)return;__authPending.delete(id);r({ok:!!result?.ok,reason:typeof result?.reason==='string'?result.reason:'cancelled'})};
}
function __biometricGate(title,subtitle){
  const B=window.AndroidBridge;
  if(!B||typeof B.requestAuth!=='function')return Promise.resolve({ok:true,reason:'web'});
  const id='auth-'+(++__authSeq);
  return new Promise(resolve=>{
    __authPending.set(id,resolve);
    try{B.requestAuth(id,title||'Confirm action',subtitle||'',300)}catch(e){__authPending.delete(id);resolve({ok:false,reason:'error'})}
  });
}
const VIEWS=['overview','services','ai','media','network','fleet','storage','ops'];
// Design review 2026-11-27: Local AI leads with Chat & Ask, then GPUs, History and the Engine queue.
const SUBTABS={ops:['backups','energy','logs','timeline'],fleet:['hosts','updates'],ai:['chat','monitor','gpus','history']};
const DEFAULT_TAB={ops:'backups',fleet:'hosts',ai:'chat'};
const ANDROID_ALLOWED=new Set([...VIEWS,'infra','updates','hosts','ops/backups','ops/energy','ops/logs','ops/timeline','fleet/hosts','fleet/updates','ai/live','ai/gpus','ai/history','ai/chat','ai/monitor']);
function routeHash(view,tab){
 if(view==='ops')return '#/ops/'+(SUBTABS.ops.includes(tab)?tab:'backups');
 if(view==='fleet')return tab==='updates'?'#/fleet/updates':'#/fleet';
 if(view==='ai')return tab&&tab!=='chat'&&SUBTABS.ai.includes(tab)?'#/ai/'+tab:'#/ai';
 return '#/'+view;
}
function parseRoute(rawHash){
 const clean=String(rawHash||'').replace(/^#\/?/,'').replace(/\/+$/,'');
 if(!clean)return {view:'overview',tab:null,redirect:false};
 const [seg0,seg1]=clean.split('/');
 if(seg0==='infra')return {view:'ops',tab:'backups',redirect:true};
 if(seg0==='updates')return {view:'fleet',tab:'updates',redirect:true};
 if(seg0==='hosts')return {view:'fleet',tab:'hosts',redirect:true};
 if(seg0==='ops'){
  const t=SUBTABS.ops.includes(seg1)?seg1:'backups';
  return {view:'ops',tab:t,redirect:!seg1||!SUBTABS.ops.includes(seg1)};
 }
 if(seg0==='fleet'){
  const t=seg1==='updates'?'updates':'hosts';
  return {view:'fleet',tab:t,redirect:Boolean(seg1&&seg1!=='updates')};
 }
 if(seg0==='ai'){
  const legacy={live:'chat'};
  const t=SUBTABS.ai.includes(seg1)?seg1:(legacy[seg1]||'chat');
  return {view:'ai',tab:t,redirect:Boolean(seg1&&t!==seg1)};
 }
 if(VIEWS.includes(seg0))return {view:seg0,tab:null,redirect:Boolean(seg1)};
 return {view:'overview',tab:null,redirect:true};
}
// Per-view & per-tab /api/storage sections: canonical sorted order avoids redundant refetches on identical slices.
function storageSectionsFor(view,tab){
 if(view==='overview')return 'summary';
 if(view==='storage')return 'ai,disks,recovery,temps';
 if(view==='network')return 'ai,network,recovery';
 if(view==='media')return 'activity,ai';
 if(view==='ai'){
  if(tab==='gpus')return 'ai,gpu,pc_gpu,recovery';
  if(tab==='history')return 'ai,ai_history,recovery';
  if(tab==='monitor')return 'ai,recovery';
  return 'ai,ai_telemetry,recovery';
 }
 if(view==='ops'){
  if(tab==='energy')return 'ai,energy,recovery';
  if(tab==='logs')return 'ai,nightly,recovery';
  return 'ai,recovery';
 }
 return 'ai,recovery';
}
function PageTabs({label,tabs,active,onSelect}){
 const refs=useRef([]);
 useEffect(()=>{
  const i=tabs.findIndex(t=>t.id===active);
  if(i>=0)refs.current[i]?.scrollIntoView?.({block:'nearest',inline:'nearest'});
 },[active]);
 const onKey=(ev,i)=>{
  let next=null;
  if(ev.key==='ArrowRight')next=(i+1)%tabs.length;
  else if(ev.key==='ArrowLeft')next=(i-1+tabs.length)%tabs.length;
  else if(ev.key==='Home')next=0;
  else if(ev.key==='End')next=tabs.length-1;
  if(next!==null){ev.preventDefault();haptic('tick');onSelect(tabs[next].id);refs.current[next]?.focus()}
 };
 return <div className="page-tabs" role="tablist" aria-label={label}>{tabs.map((t,i)=>{
  const sel=active===t.id;
  return <button key={t.id} ref={el=>refs.current[i]=el} type="button" role="tab" id={`tab-${t.id}`} aria-selected={sel} tabIndex={sel?0:-1} className={'page-tab m3-state'+(sel?' is-selected':'')} onClick={()=>{haptic('tick');onSelect(t.id)}} onKeyDown={ev=>onKey(ev,i)}><Icon name={t.icon} size={18}/>{t.shortLabel?<><span className="page-tab__full">{t.label}</span><span className="page-tab__short" aria-hidden="true">{t.shortLabel}</span></>:<span>{t.label}</span>}{t.badge>0&&<span className="page-tab__badge" aria-label={`${t.badge} pending`}>{t.badge}</span>}</button>;
 })}</div>;
}
function QuickLaunch({ids,data,onAll}){
 const items=ids.map(id=>catalog.find(c=>c.id===id)).filter(s=>s&&s.url);
 if(!items.length)return null;
 return <section className="quick-launch" aria-label="Quick launch"><div className="quick-launch__head"><span className="quick-launch__label">Quick launch</span>{onAll&&<button type="button" className="m3-btn m3-btn--text m3-state text-button quick-launch__all" onClick={onAll}>All services <Icon name="arrow" size={15}/></button>}</div><div className="quick-launch__pills">{items.map(s=>{
  const st=serviceState(s,data);
  const stLabel=st===null?'Unmonitored':st==='unknown'?'No reading':st==='stale'?'Stale':st==='asleep'?'PC asleep':st==='stopped'?'Stopped':st?'Online':'Unreachable';
  return <a key={s.id} className="quick-launch__pill m3-state" href={s.url} target="_blank" rel="noreferrer"><i className={'service-dot '+(st===true?'online':st===false?'offline':'unknown')+(st==='stale'?' stale':'')} role="img" aria-label={stLabel} title={stLabel}/><Icon name={s.icon} size={16}/><span>{s.name}</span><Icon name="external" size={14} className="quick-launch__ext"/></a>;
 })}</div></section>;
}
function mergeStorage(prev,next){
 if(!prev)return next;
 const out={...prev,...next};
 // Preserve cached disk histories when a slim summary arrives without .history.
 if(Array.isArray(prev.disks)&&Array.isArray(next.disks)){
  const prevById=new Map(prev.disks.map(d=>[d.id,d]));
  out.disks=next.disks.map(d=>{
   const old=prevById.get(d.id);
   return !Array.isArray(d.history)&&Array.isArray(old?.history)?{...d,history:old.history,bucket_seconds:d.bucket_seconds??old.bucket_seconds}:d;
  });
 }
 // Preserve cached network host histories when a slim summary arrives without .history.
 if(prev.network?.hosts&&next.network?.hosts){
  const prevById=new Map(prev.network.hosts.map(h=>[h.id,h]));
  out.network={...next.network,hosts:next.network.hosts.map(h=>{
   const old=prevById.get(h.id);
   return !Array.isArray(h.history)&&Array.isArray(old?.history)?{...h,history:old.history}:h;
  })};
 }
 if(prev.activity&&next.activity){
  const mergedAct={...prev.activity,...next.activity};
  // Keep full nightly evidence/findings when a slim summary arrives for the same completed run.
  if(next.activity.nightly&&!Array.isArray(next.activity.nightly.evidence?.groups)&&Array.isArray(prev.activity.nightly?.evidence?.groups)&&next.activity.nightly.completed_at===prev.activity.nightly.completed_at){
   mergedAct.nightly={...prev.activity.nightly,...next.activity.nightly,evidence:{...prev.activity.nightly.evidence,...(next.activity.nightly.evidence||{})}};
  }
  out.activity=mergedAct;
 }
 return out;
}
export const haptic=(type='tap')=>{
 if(typeof window!=='undefined'&&window.AndroidHaptics){
  if(type==='tick')window.AndroidHaptics.tick();
  else if(type==='snap')window.AndroidHaptics.snap();
  else window.AndroidHaptics.tap();
 }else if(typeof navigator!=='undefined'&&navigator.vibrate){
  try{
   if(type==='tick')navigator.vibrate(8);
   else if(type==='snap')navigator.vibrate(22);
   else navigator.vibrate(12);
  }catch{}
 }
};
function App(){
 const [data,setData]=useState(window.__INITIAL_TELEMETRY__?.updated_at?window.__INITIAL_TELEMETRY__:{}),[storage,setStorage]=useState(null),[error,setError]=useState(false),[storageError,setStorageError]=useState(false),[route,setRoute]=useState(()=>{const r=parseRoute(location.hash);if(r.redirect)history.replaceState(null,'',routeHash(r.view,r.tab));return {view:r.view,tab:r.tab}}),[cmdSearch,setCmdSearch]=useState(''),[serviceSearch,setServiceSearch]=useState(''),[fleetSearch,setFleetSearch]=useState(''),[command,setCommand]=useState(false),[cmdIndex,setCmdIndex]=useState(0),[range,setRange]=useState(3600),[capacity,setCapacity]=useState(false),[now,setNow]=useState(Date.now()),[refreshing,setRefreshing]=useState(false),[toast,setToast]=useState(''),[dialog,setDialog]=useState(null),[busy,setBusy]=useState(false),[menu,setMenu]=useState(false),[filter,setFilter]=useState('all');
 const view=route.view,tab=route.tab;
 const [compare,setCompare]=useState(()=>window.innerWidth>=840),[diskPick,setDiskPick]=useState('cache');const [category,setCategory]=useState('all');useEffect(()=>setCategory('all'),[view]);const [favorites,setFavorites]=useStored('homelab.favorites.v2',['pve','jellyfin','sabnzbd','files','nexterm','router']);useEffect(()=>{setFavorites(f=>{if(!Array.isArray(f))return f;const next=[...new Set(f.map(id=>id==='guacamole'?'nexterm':id).filter(id=>catalog.some(c=>c.id===id)))];return next.join()===f.join()?f:next})},[]);const [wanShown,setWanShown]=useState(false);useEffect(()=>{if(view!=='network')setWanShown(false)},[view]);const [hostSort,setHostSort]=useState({key:'state',dir:1});const [hostPlat,setHostPlat]=useState('all');const [themePref,setThemePref]=useStored('homelab.theme.v3','system');const [sysLight,setSysLight]=useState(()=>!!window.matchMedia?.('(prefers-color-scheme: light)').matches);useEffect(()=>{const m=window.matchMedia?.('(prefers-color-scheme: light)');if(!m?.addEventListener)return;const on=e=>setSysLight(e.matches);m.addEventListener('change',on);return()=>m.removeEventListener('change',on)},[]);const theme=themePref==='light'||themePref==='dark'?themePref:sysLight?'light':'dark';const setTheme=f=>{const next=typeof f==='function'?f(theme):f;setThemePref(next===(sysLight?'light':'dark')?'system':next)};const [seedPref,setSeedPref]=useStored('homelab.seed.v1','auto');const [wallSeed,setWallSeed]=useState(readWallpaperSeed);const [sysColors,setSysColors]=useState(readSystemColors);const [palette,setPalette]=useState(false);const win=useWindowClass();const [railPref,setRailPref]=useStored('homelab.rail.v1',true);const [railModal,setRailModal]=useState(false);const navOpener=useRef(null);const [sheet,setSheet]=useState(false);const [navClosing,setNavClosing]=useState(false);// set while the sheet/drawer plays the fast close a destination pick started (see navigate)
 const [dialogCount,setDialogCount]=useState(0);
 const dialogActive=dialogCount>0;
 const [cmdClosing,setCmdClosing]=useState(false);
 const closeCommand=()=>{
  if(window.matchMedia('(prefers-reduced-motion: reduce)').matches){
   setCommand(false);setCmdClosing(false);return;
  }
  setCmdClosing(true);
 };
 useEffect(()=>{
  if(cmdClosing){
   const t=setTimeout(()=>{setCmdClosing(false);setCommand(false)},220);
   return()=>clearTimeout(t);
  }
 },[cmdClosing]);
 useEffect(()=>{
  const onOpen=()=>setDialogCount(c=>c+1),onClose=()=>setDialogCount(c=>Math.max(0,c-1));
  window.addEventListener('m3:dialog-open',onOpen);window.addEventListener('m3:dialog-close',onClose);
  return()=>{window.removeEventListener('m3:dialog-open',onOpen);window.removeEventListener('m3:dialog-close',onClose)}
 },[]);
 const anyOverlay=Boolean(menu||command||cmdClosing||dialog||dialogActive||(win==='expanded'&&railModal));
 const overlayPushedRef=useRef(false),ignoreNextPopRef=useRef(false),progBackAtRef=useRef(0),viewRef=useRef(view),tabRef=useRef(tab),historyDepthRef=useRef(0),cmdPointerAtRef=useRef(0);
 viewRef.current=view;tabRef.current=tab;
 const closeAllOverlays=()=>{
  setMenu(false);setSheet(false);setCommand(false);setCmdClosing(false);setDialog(null);setPalette(false);setRailModal(false);
  window.dispatchEvent(new CustomEvent('m3:close-all-overlays'));
 };
 const useOverlayHistory=win==='compact'||(typeof window!=='undefined'&&!!window.AndroidBridge);
 useEffect(()=>{
  if(anyOverlay){
   if(useOverlayHistory&&!overlayPushedRef.current){
    overlayPushedRef.current=true;
    history.pushState({overlay:true},'');
   }
  }else if(overlayPushedRef.current){
   overlayPushedRef.current=false;
   ignoreNextPopRef.current=true;
   progBackAtRef.current={at:performance.now(),hash:location.hash}; // stamp the entry our back() lands on: the overlay entry shares its URL, so a duplicate pop of this close lands on the same hash
   history.back();
  }
 },[anyOverlay,useOverlayHistory]);
 // A modal navigation (phone/tablet drawer, or the expanded rail on 840-1199px) makes the rest of the page inert, moves focus in, and returns it on close.
 const navModal=(menu&&(win==='compact'||win==='medium'))||(railModal&&win==='expanded');
 // Close modal navigation that can't exist in the new window class (drawer/sheet above medium, modal rail outside
 // expanded); it otherwise stayed open but invisible and ate the next Back. Compact <-> medium keeps the drawer open.
 useEffect(()=>{if(win!=='compact'&&win!=='medium'){setMenu(false);setSheet(false)}if(win!=='expanded')setRailModal(false)},[win]);
 useEffect(()=>{
  const on=ev=>{
   const r=parseRoute(location.hash);
   let wasIgnored=false;
   if(ignoreNextPopRef.current){
    ignoreNextPopRef.current=false;
    if(r.view===viewRef.current&&r.tab===tabRef.current&&!r.redirect)return;
    wasIgnored=true;
   }
   // A pop inside the overlay-close window belongs to that close only when it lands on the entry the close already
   // landed on (a duplicate of our own history.back(), e.g. Android firing the system traversal on top of ours).
   // A pop that lands anywhere else is a user navigation (Back press, hash change, pushState) and must be honoured -
   // audit #2 B5: the old blind 400 ms guard history.forward()ed every such pop and bounced users to the old page.
   const pb=progBackAtRef.current;
   if(pb&&performance.now()-pb.at<400&&location.hash===pb.hash&&!r?.redirect){progBackAtRef.current=0;ignoreNextPopRef.current=true;history.forward();return}
   if(!wasIgnored)progBackAtRef.current=0;
   // Forward into an old overlay entry: skip it rather than leave a dead Back press.
   if(ev.state?.overlay){if(!overlayPushedRef.current){ignoreNextPopRef.current=true;history.back()}return}
   if(overlayPushedRef.current){
    overlayPushedRef.current=false;
    closeAllOverlays();
    if(r.view===viewRef.current&&r.tab===tabRef.current&&!r.redirect)return;
   }
   historyDepthRef.current=Math.max(0,historyDepthRef.current-1);
   if(r.redirect)history.replaceState(null,'',routeHash(r.view,r.tab));
   if(r.view!==viewRef.current){
    navigatedRef.current=true;
    withPageTransition(()=>{setRoute({view:r.view,tab:r.tab});setFilter('all')});
   }else if(r.tab!==tabRef.current){
    withPageTransition(()=>{setRoute({view:r.view,tab:r.tab})},null,null,{animateTitle:false});
   }
  };
  window.addEventListener('popstate',on);return()=>window.removeEventListener('popstate',on);
 },[]);
 const bridgeRef=useRef({});
 bridgeRef.current={anyOverlay,closeAllOverlays,navigate:null};
 useEffect(()=>{
  window.__hasOpenOverlay=()=>bridgeRef.current.anyOverlay;
  window.__closeAllOverlays=()=>bridgeRef.current.closeAllOverlays();
  window.__navigateOverview=()=>bridgeRef.current.navigate?.('overview');
  // Android deep links and launcher shortcuts (MainActivity passes only allowlisted page names and actions).
  window.__homelabOpen=page=>{
   if(typeof page!=='string'||!ANDROID_ALLOWED.has(page))return;
   const r=parseRoute('#/'+page);
   bridgeRef.current.navigate?.(r.view,null,{tab:r.tab});
  };
  window.__homelabShortcut=action=>{if(action==='wake-pc'){bridgeRef.current.navigate?.('overview');setTimeout(()=>window.__homelabWake?.(),400)}};
  // Android Back (gesture committed or button): an open overlay is closed by the 'commit' handler, else go back a page,
  // else to Overview. The overlay check runs before the commit event, which starts closing it.
  window.__homelabBack=()=>{
   const open=[...document.querySelectorAll('.m3-menu-select__menu,.m3-search-view,.m3-dialog,.m3-nav-drawer.is-modal.open,.m3-xrail.is-modal,.m3-scrim:not(.is-leaving)')]
    .some(m=>getComputedStyle(m).display!=='none'&&m.getClientRects().length>0);
   window.dispatchEvent(new CustomEvent('predictiveback',{detail:{phase:'commit'}}));
   if(bridgeRef.current.anyOverlay||open)return;
   if(historyDepthRef.current>0&&location.hash&&location.hash!=='#/'&&location.hash!=='#/overview'){history.back();return}
   bridgeRef.current.navigate?.('overview');
  };
  // Android share sheet: text shared to the app opens the AI page's Ask box with it filled in (never sent on its own).
  // Empty text (the "Ask AI" launcher shortcut) just opens the box with the keyboard up.
  window.__homelabAsk=text=>{window.__homelabPendingAsk={text:typeof text==='string'?text.trim().slice(0,3000):''};bridgeRef.current.navigate?.('ai',null,{tab:'live'});window.dispatchEvent(new Event('homelab-ask'))};
  return()=>{
   window.__hasOpenOverlay=null;
   window.__closeAllOverlays=null;
   window.__navigateOverview=null;
   window.__homelabOpen=null;
   window.__homelabShortcut=null;
   window.__homelabBack=null;
   window.__homelabAsk=null;
  };
 },[]);
 useEffect(()=>{
  const shouldIntercept=Boolean(anyOverlay||view!=='overview');
  if(typeof window!=='undefined'&&window.AndroidBridge?.setBackEnabled){
   window.AndroidBridge.setBackEnabled(shouldIntercept);
  }
 },[anyOverlay,view]);
 useEffect(()=>{
  let pbWatchdog;
  const onPb=ev=>{
   const {phase,progress=0,edge=0}=ev.detail||{};
   const m=document.querySelector('.m3-menu-select__menu,.m3-search-view,.m3-dialog,.m3-nav-drawer.is-modal.open,.m3-xrail.is-modal');
   const s=document.querySelectorAll('.m3-scrim');
   const main=document.querySelector('main');
   clearTimeout(pbWatchdog);
   if(phase==='start'||phase==='progress'){
    // If neither cancel nor commit arrives (focus lost mid-gesture), put everything back after 2 s without events.
    pbWatchdog=setTimeout(()=>onPb({detail:{phase:'cancel'}}),2000);
    if(m){
     const isDialog=m.classList.contains('m3-dialog');
     const isSheet=m.classList.contains('is-sheet');
     const isDockedSearch=m.classList.contains('m3-search-view')&&window.innerWidth>=840;
     m.style.transition='none';
     if(isDialog){
      m.style.transform=`translate(-50%, -50%) scale(${1-progress*0.08})`;
     }else if(isSheet){
      m.style.transformOrigin='bottom center';
      m.style.transform=`translateY(${progress*80}px) scale(${1-progress*0.04})`;
     }else if(isDockedSearch){
      m.style.transformOrigin='top center';
      m.style.transform=`translateX(-50%) scale(${1-progress*0.06})`;
     }else{
      m.style.transformOrigin='center center';
      m.style.transform=`scale(${1-progress*0.06})`;
      if(m.classList.contains('m3-search-view')){
       m.style.borderRadius=`${progress*28}px`;
      }
     }
     s.forEach(el=>{el.style.opacity=String(Math.max(0.05,1-progress*0.5));el.style.transition='none'});
    }else if(main&&viewRef.current!=='overview'){
     main.style.transition='none';
     main.style.transformOrigin=edge===0?'right center':'left center';
     main.style.transform=`scale(${1-progress*0.03}) translateX(${edge===0?progress*14:-progress*14}px)`;
    }
   }else if(phase==='cancel'){
    if(m){
     const isDialog=m.classList.contains('m3-dialog');
     const isDockedSearch=m.classList.contains('m3-search-view')&&window.innerWidth>=840;
     m.style.transition='transform 0.22s var(--md-sys-motion-spring-expressive-default-spatial, cubic-bezier(0.2, 0.8, 0.2, 1)), border-radius 0.22s ease';
     if(isDialog){
      m.style.transform='translate(-50%, -50%)';
     }else if(isDockedSearch){
      m.style.transform='translateX(-50%)';
     }else{
      m.style.transform='';
      m.style.borderRadius='';
     }
     m.style.transformOrigin='';
     setTimeout(()=>{if(m){m.style.transition='';if(isDialog)m.style.transform='';if(isDockedSearch)m.style.transform=''}},250);
    }
    s.forEach(el=>{el.style.transition='opacity 0.2s ease';el.style.opacity='';setTimeout(()=>{if(el)el.style.transition=''},220)});
    if(main){
     main.style.transition='transform 0.22s cubic-bezier(0.2, 0.8, 0.2, 1)';
     main.style.transform='';
     setTimeout(()=>{if(main)main.style.transition=''},250);
    }
   }else if(phase==='commit'){
    if(m){
     const isDialog=m.classList.contains('m3-dialog');
     const isSheet=m.classList.contains('is-sheet');
     const isDockedSearch=m.classList.contains('m3-search-view')&&window.innerWidth>=840;
     m.style.transition='transform 0.18s cubic-bezier(0.4, 0, 1, 1), opacity 0.18s ease, border-radius 0.18s ease';
     // Tells Dialog's unmount that the exit already played, so it does not replay it.
     if(isDialog)m.dataset.pbClosed='1';
     if(isDialog&&window.innerWidth<600){
      // Phones: the dialog nearly fills the screen; fading it showed it and the page through each other. Slide it down opaque.
      m.style.transform='translate(-50%, 60vh) scale(0.9)';
     }else{
      if(isDialog){
       m.style.transform='translate(-50%, -46%) scale(0.9)';
      }else if(isSheet){
       m.style.transform='translateY(100%)';
      }else if(isDockedSearch){
       m.style.transform='translateX(-50%) scale(0.9)';
      }else{
       m.style.transform='scale(0.9)';
      }
      m.style.opacity='0';
     }
    }
    s.forEach(el=>{
     el.style.transition='opacity 0.18s ease';
     el.style.opacity='0';
    });
    if(main){
     main.style.transition='transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1)';
     main.style.transform='';
    }
    setTimeout(()=>{
     // Close only if an overlay was open when the gesture committed; one opened in the meantime stays.
     if(m)closeAllOverlays();
     if(main){main.style.transform='';main.style.transition=''}
     // Keep the overlay and scrims at their faded, off-screen values until React has actually closed them. Clearing
     // them first let the WebView paint the still-open sheet at full opacity for a frame, after which its normal close
     // transition slid it down across the nav bar and gesture line (27 Oct recording).
     // A dialog that has already unmounted keeps its data-pb-closed mark: React may run Dialog's cleanup (which reads it to
     // skip the exit replay) after this, and clearing it first replayed the exit on the phone (30 Oct 16:08 recording).
     const reset=el=>{if(!el.isConnected)return;delete el.dataset.pbClosed;el.style.transition='none';el.style.transform='';el.style.opacity='';el.style.borderRadius='';
      void el.offsetHeight;el.style.transition=''};
     // Sheets and the drawer stay mounted and lose .open; dialogs and search unmount. Give up after 800 ms.
     const until=performance.now()+800;
     const stillOpen=()=>m&&m.isConnected&&(!m.classList.contains('m3-nav-drawer')||m.classList.contains('open'));
     const settle=()=>{
      if(stillOpen()&&performance.now()<until){requestAnimationFrame(settle);return}
      if(m)reset(m);
      s.forEach(el=>{el.style.transition='none';el.style.opacity='';void el.offsetHeight;el.style.transition=''});
     };
     requestAnimationFrame(settle);
    },180);
   }
  };
  window.addEventListener('predictiveback',onPb);
  return()=>window.removeEventListener('predictiveback',onPb);
 },[]);
 useEffect(()=>{const label=view==='overview'?'Overview':navigation.find(n=>n[0]===view)?.[1];document.title=`${label} · Homelab`;
  if(navigatedRef.current&&!navModal){navigatedRef.current=false;requestAnimationFrame(()=>document.querySelector('main h1')?.focus({preventScroll:true}))}},[view,navModal]);
 // Sub-tab changes (clicks and hash/popstate) focus the newly selected tab, not the previously clicked one. Page-level
 // switches keep the h1 focus above; first page load and live data refreshes do nothing.
 const prevSubTabRef=useRef(null);
 useEffect(()=>{
  const prev=prevSubTabRef.current;
  prevSubTabRef.current={view,tab};
  if(!prev||prev.view!==view||prev.tab===tab)return;
  // First-visit tab clicks swap the page for the skeleton, unmounting the tab list mid-focus: retry until the
  // selected tab renders again. Never on first load or data refreshes.
  let cancelled=false,tries=0;
  const tryFocus=()=>{if(cancelled)return;
   const el=document.querySelector('main .page-tabs [role="tab"][aria-selected="true"]');
   const a=document.activeElement;if(tries>0&&a&&a!==document.body&&!a.closest?.('.page-tabs'))return;  // the user moved on: never steal focus
   if(el&&el.getClientRects().length){el.focus({preventScroll:true});return}
   if(tries++<120)setTimeout(tryFocus,100)};
  requestAnimationFrame(tryFocus);
  return()=>{cancelled=true};
 },[view,tab]);
 const trapTab=ev=>{if(ev.key!=='Tab')return;const n=tabbables(ev.currentTarget);if(!n.length)return;
  if(ev.shiftKey&&document.activeElement===n[0]){ev.preventDefault();n.at(-1).focus()}else if(!ev.shiftKey&&document.activeElement===n.at(-1)){ev.preventDefault();n[0].focus()}};
 const searchOpener=useRef(null);
 useEffect(()=>{
  if(command){
   searchOpener.current=document.activeElement;
   requestAnimationFrame(()=>cmdRef.current?.focus());
   return;
  }
  setCmdSearch('');setCmdIndex(0);
  if(searchOpener.current){
   const o=searchOpener.current;searchOpener.current=null;
   requestAnimationFrame(()=>{
    // Never steal focus out of a dialog just opened by a Cmd-K quick action.
    if(document.querySelector('.m3-dialog'))return;
    const t=o.isConnected&&o.getClientRects().length?o:document.querySelector('[aria-label="Find a service"]');
    t?.focus();
   });
  }
 },[command]);
 useEffect(()=>{for(const q of ['#main','.skip','.m3-nav-bar','.m3-nav-rail','.m3-xrail','.m3-nav-drawer:not(.is-modal)']){const el=document.querySelector(q);if(el&&!(navModal&&q==='.m3-xrail'))el.inert=command||(navModal&&['#main','.skip','.m3-nav-bar'].includes(q))||(navModal&&win==='medium'&&q==='.m3-nav-rail')}},[command,navModal,win]);
 useEffect(()=>command||navModal?lockScroll():undefined,[command,navModal]);
 // Phone gestures. Swipe the More sheet down to dismiss (past 100px or a quick flick); pull down at the top of the page to
 // refresh, with the Expressive loading shape following the finger (refresh past 64px of travel).
 const sheetDrag=useRef(null);
 const sheetDown=ev=>{if(win==='compact'&&menu)sheetDrag.current={y:ev.clientY,t:performance.now(),dy:0,el:ev.currentTarget,id:ev.pointerId}};
 const sheetMove=ev=>{const d=sheetDrag.current;if(!d)return;d.dy=Math.max(0,ev.clientY-d.y);if(d.dy>8&&!d.captured){d.captured=true;d.el.setPointerCapture?.(d.id);d.el.style.transition='none';d.el.style.animation='none'}if(d.captured)d.el.style.transform=`translateY(${d.dy}px)`};
 const sheetUp=()=>{const d=sheetDrag.current;sheetDrag.current=null;if(!d?.captured)return;const flick=d.dy/Math.max(1,performance.now()-d.t)>0.6;const reset=()=>{d.el.style.transition='';d.el.style.transform='';d.el.style.animation=''};if(d.dy>100||flick){haptic('snap');setMenu(false);requestAnimationFrame(reset)}else reset()};
 const [pull,setPull]=useState(0),[pullHold,setPullHold]=useState(false),[pullShown,setPullShown]=useState(false),[pullLeaving,setPullLeaving]=useState(false);
 const pullActive=pull>0||refreshing||pullHold;
 // Leaving: the indicator stays mounted for 360 ms so it can shrink, rise and fade (the reverse of its entrance).
 useEffect(()=>{if(win!=='compact')return;if(pullActive){setPullShown(true);setPullLeaving(false);return}if(!pullShown)return;setPullLeaving(true);const t=setTimeout(()=>{setPullShown(false);setPullLeaving(false)},360);return()=>clearTimeout(t)},[pullActive,win]);
 useEffect(()=>{if(win!=='compact')return;let y0=null,dist=0;
  const start=ev=>{if(window.scrollY>0||command||menu||document.querySelector('.m3-dialog'))return;y0=ev.touches[0].clientY;dist=0};
  const move=ev=>{if(y0===null)return;if(window.scrollY>0){y0=null;setPull(0);return}dist=Math.max(0,ev.touches[0].clientY-y0)*0.5;setPull(Math.min(110,dist))};
  const end=()=>{if(y0===null)return;y0=null;if(dist>=64){haptic('snap');setRefreshing(true);setPullHold(true);setTimeout(()=>setPullHold(false),1200);loadRef.current?.();storageRef.current?.()}setPull(0)};
  window.addEventListener('touchstart',start,{passive:true});window.addEventListener('touchmove',move,{passive:true});window.addEventListener('touchend',end);window.addEventListener('touchcancel',end);
  return()=>{window.removeEventListener('touchstart',start);window.removeEventListener('touchmove',move);window.removeEventListener('touchend',end);window.removeEventListener('touchcancel',end)}},[win,command,menu]);
 useEffect(()=>{const sel=['#main','.skip','.m3-nav-bar',win==='medium'?'.m3-nav-rail':null].filter(Boolean);for(const q of sel){const el=document.querySelector(q);if(el)el.inert=navModal}
  if(navModal){navOpener.current=document.activeElement;const box=document.querySelector(railModal?'.m3-xrail':'.m3-nav-drawer.is-modal');{let n=0;const tryFocus=()=>{const t=box?.querySelector('[aria-current=page]')||box?.querySelector('button,a');t?.focus();if(!box?.contains(document.activeElement)&&n++<20)requestAnimationFrame(tryFocus)};requestAnimationFrame(tryFocus)}}
  else if(navOpener.current){const o=navOpener.current;navOpener.current=null;if(navigatedRef.current){navigatedRef.current=false;requestAnimationFrame(()=>document.querySelector('main h1')?.focus({preventScroll:true}))}else if(o.isConnected&&o.getClientRects().length&&!o.closest('.m3-nav-drawer'))o.focus();else tabbables(document.querySelector('.m3-top-app-bar,.m3-nav-rail,.m3-xrail'))[0]?.focus()}},[navModal]);const [scrolled,setScrolled]=useState(false);const [scrimGone,setScrimGone]=useState(true);useEffect(()=>{if(menu){setScrimGone(false);return}const t=setTimeout(()=>setScrimGone(true),260);return()=>clearTimeout(t)},[menu]);useEffect(()=>{const on=()=>setScrolled(window.scrollY>4);on();window.addEventListener('scroll',on,{passive:true});return()=>window.removeEventListener('scroll',on)},[]);const cmdRef=useRef(null),toastTimer=useRef(),loadRef=useRef(),storageRef=useRef(),updRefresh=useRef(null),updRunning=useRef(false);
 const notify=msg=>{setToast(msg);clearTimeout(toastTimer.current);toastTimer.current=setTimeout(()=>setToast(''),3600)};
 // lastSource: a tapped tile/row in the page (morphs into the title). lastNav: the centre of the tapped navigation item,
 // so the new page grows out of the button that was pressed.
 const lastSource=useRef(null),lastNav=useRef(null);useEffect(()=>{const on=ev=>{const el=ev.target.closest?.('button,a,[role=button]');lastSource.current=el&&el.closest('main')&&!el.closest('.m3-nav-bar,.m3-nav-rail,.m3-xrail,.m3-nav-drawer')?{el,t:performance.now()}:null;
  const nav=el?.closest('.m3-nav-bar,.m3-nav-rail,.m3-xrail,.m3-nav-drawer')&&el;if(nav){const r=nav.getBoundingClientRect();lastNav.current={x:r.left+r.width/2,y:r.top+r.height/2,t:performance.now()}}};document.addEventListener('pointerdown',on,true);document.addEventListener('keydown',on,true);return()=>{document.removeEventListener('pointerdown',on,true);document.removeEventListener('keydown',on,true)}},[]);
 const navigatedRef=useRef(false);// section: element id to scroll to and focus once the new page is showing (Overview shortcuts into a long page).
 const navigate=(v,section,opts={})=>{
  haptic('tap');
  let nextView=v,nextTab=opts.tab??null;
  if(nextView==='infra'){nextView='ops';nextTab=nextTab||'backups'}
  if(nextView==='updates'){nextView='fleet';nextTab='updates'}
  if(SUBTABS[nextView])nextTab=SUBTABS[nextView].includes(nextTab)?nextTab:DEFAULT_TAB[nextView];
  else nextTab=null;
  const hash=routeHash(nextView,nextTab);
  if(overlayPushedRef.current){
   overlayPushedRef.current=false;
   history.replaceState(null,'',hash);
  }else if(location.hash!==hash){history.pushState(null,'',hash);historyDepthRef.current++}
  // Picking a destination while the More sheet or the medium drawer is open used to switch the page first (withPageTransition
  // flush-syncs the route) and close the navigation after it: the sheet stayed fully visible, then slid down across the
  // incoming page for its full 380 ms spring (Ryan, Dec 2026). Now the navigation closes first with a fast snap exit
  // (.is-nav-closing) and the page switches once it is gone. Closing via scrim, Escape or Back keeps the normal slide.
  const picked=menu&&(nextView!==view||nextTab!==tab),reduced=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  const switchPage=()=>{
   if(nextView!==view){
    navigatedRef.current=true;
    const src=lastSource.current&&performance.now()-lastSource.current.t<1500&&lastSource.current.el.isConnected?lastSource.current.el:null;
    const origin=!src&&lastNav.current&&performance.now()-lastNav.current.t<1500?lastNav.current:null;
    lastSource.current=null;lastNav.current=null;
    withPageTransition(()=>{window.scrollTo({top:0,behavior:'instant'});setScrolled(false);setRoute({view:nextView,tab:nextTab});setFilter(opts.filter||'all')},src,origin)
     .then(()=>section?jump(section):(picked&&requestAnimationFrame(()=>document.querySelector('main h1')?.focus({preventScroll:true}))));
    window.scrollTo({top:0,behavior:'instant'});
   }else if(nextTab!==tab){
    navigatedRef.current=false;
    withPageTransition(()=>{window.scrollTo({top:0,behavior:'instant'});setScrolled(false);setRoute({view:nextView,tab:nextTab});setFilter(opts.filter||'all')},null,null,{animateTitle:false}).then(()=>section&&jump(section));
   }else{
    setFilter(opts.filter||'all');if(section)jump(section);
   }
  };
  setMenu(false);setSheet(false);setRailModal(false);setCommand(false);setCmdClosing(false);setDialog(null);setPalette(false);
  if(picked&&!reduced){setNavClosing(true);setTimeout(()=>{setNavClosing(false);switchPage()},240)}else switchPage();
 };
 bridgeRef.current.navigate=navigate;
 useEffect(()=>{document.documentElement.dataset.theme=theme},[theme]);
 // Material You: the page's colours come from a seed. 'auto' is the phone wallpaper in the Android app (Android 12+) and
 // the built-in pine elsewhere; any other choice is a preset or a picked colour. Tokens are generated here with the same
 // code the build uses and set on <html>, so every component follows; clearing them falls back to the built-in pine.
 const seed=resolveSeed(seedPref,wallSeed);
 const applied=useRef([]);
 useLayoutEffect(()=>{const el=document.documentElement;applied.current.forEach(k=>el.style.removeProperty(k));applied.current=[];
  if(!seed)return;const t=m3Tokens(theme!=='light',seed);
  // Wallpaper on Android 14+: the system's own roles replace the generated ones, so colours match other apps exactly.
  if(seedPref==='auto'&&sysColors)for(const [k,v] of Object.entries(sysColors[theme==='light'?'light':'dark']||{}))if(/^#[0-9a-f]{6}$/i.test(v))t['--md-sys-color-'+k]=v;
  for(const [k,v] of Object.entries(t))el.style.setProperty(k,v);applied.current=Object.keys(t)},[seed,theme,seedPref,sysColors]);
 useEffect(()=>{const on=()=>{if(!document.hidden){setWallSeed(readWallpaperSeed());setSysColors(readSystemColors())}};document.addEventListener('visibilitychange',on);return()=>document.removeEventListener('visibilitychange',on)},[]);
 // Android status and navigation bars follow the theme: the page surface behind the status bar, the nav bar container
 // (or the surface when there's no bottom bar) behind the gesture bar. The native side validates and remembers them.
 useEffect(()=>{const id=requestAnimationFrame(()=>{const toHex=c=>{const m=String(c).match(/\d+(\.\d+)?/g);if(!m||m.length<3)return null;return '#'+m.slice(0,3).map(x=>Math.round(+x).toString(16).padStart(2,'0')).join('')};
   const root=getComputedStyle(document.documentElement);const surface=root.getPropertyValue('--md-sys-color-surface').trim();const status=/^#[0-9a-f]{6}$/i.test(surface)?surface:toHex(getComputedStyle(document.body).backgroundColor);
   const bar=document.querySelector('.m3-nav-bar');const nav=bar&&getComputedStyle(bar).display!=='none'?toHex(getComputedStyle(bar).backgroundColor)||status:status;
   document.querySelector('meta[name="theme-color"]')?.setAttribute('content',status);try{window.AndroidBridge?.setSystemBars?.(status,nav,theme==='light')}catch{}});return()=>cancelAnimationFrame(id)},[theme,win,seedPref,wallSeed]);
 // /api/ai/live (Spec C, Part D): Local AI Live/GPUs tabs only - the page asks the server to poll the gaming PC
 // fast (live tokens/s) while it is open; everywhere else the endpoint stays quiet so the model can reach
 // llama.cpp's idle sleep (fast /slots polling kept it loaded for hours). AbortController + in-flight guard.
 useEffect(()=>{
  if(view!=='ai'||(tab&&tab!=='chat'&&tab!=='monitor'&&tab!=='gpus')){setAiLive(null);setAiLiveErr(false);return}
  let alive=true,controller,inflight=false,timer=null;
  function schedule(){
   clearTimeout(timer);if(!alive)return;
   if(document.hidden){timer=setTimeout(schedule,10000);return}
   timer=setTimeout(get,aiPollInterval({generating:aiGeneratingRef.current,queueHolder:queueHolderRef.current,forced:fastUntilRef.current>Date.now()}));
  }
  async function get(){
   if(inflight)return;
   inflight=true;controller=new AbortController();const t=setTimeout(()=>controller.abort(),15000);
   try{const r=await fetch('/api/ai/live',{cache:'no-store',signal:controller.signal});if(!r.ok)throw Error();if(alive){setAiLive(await r.json());setAiLiveErr(false)}}
   catch{if(alive&&!(controller.signal.aborted&&document.hidden)){setAiLive(null);setAiLiveErr(true)}}
   finally{clearTimeout(t);inflight=false;schedule()}
  }
  fastGetters.current.add(get);
  get();
  const vis=()=>{if(!document.hidden){fastUntilRef.current=Date.now()+10000;get()}};document.addEventListener('visibilitychange',vis);
  return()=>{alive=false;clearTimeout(timer);fastGetters.current.delete(get);controller?.abort();document.removeEventListener('visibilitychange',vis)}
 },[view,tab]);
 // /api/ai/monitor (Engine monitor, 21 Nov 2026): the same 2 s beat as /api/ai/live, but only on the Monitor tab
 // (design review 2026-11-27: the panel mounts on Monitor alone, so the other tabs never poll the engine).
 // while the page is visible. Asking it is what tells the server it may poll the gaming PC; the browser never
 // touches 192.168.0.12 itself, so no model is loaded and no lease is touched by looking at the panel.
 useEffect(()=>{
  if(view!=='ai'||tab!=='monitor'){setEmon(null);return}
  setEmon(emonCache.data&&Date.now()-emonCache.at<EMON_KEEP_MS?emonCache.data:EMON_LOADING);
  let alive=true,controller,inflight=false,timer=null;
  function schedule(){
   clearTimeout(timer);if(!alive)return;
   if(document.hidden){timer=setTimeout(schedule,10000);return}
   timer=setTimeout(get,aiPollInterval({generating:aiGeneratingRef.current,queueHolder:queueHolderRef.current,forced:fastUntilRef.current>Date.now()}));
  }
  async function get(){
   if(inflight)return;
   inflight=true;controller=new AbortController();const t=setTimeout(()=>controller.abort(),15000);
   try{const r=await fetch('/api/ai/monitor',{cache:'no-store',signal:controller.signal});if(!r.ok)throw Error();const d=await r.json();emonCache.data=d;emonCache.at=Date.now();if(alive)setEmon(d)}
   catch{if(alive&&!(controller.signal.aborted&&document.hidden)){const keep=emonCache.data&&Date.now()-emonCache.at<EMON_KEEP_MS?{...emonCache.data,error:'Monitor poll failed; showing last reading.'}:null;setEmon(keep||{error:'The engine monitor probe could not be reached. It retries on its own; check the probe below if this lasts'})}}
   finally{clearTimeout(t);inflight=false;schedule()}
  }
  fastGetters.current.add(get);
  get();
  const vis=()=>{if(!document.hidden){fastUntilRef.current=Date.now()+10000;get()}};document.addEventListener('visibilitychange',vis);
  return()=>{alive=false;clearTimeout(timer);fastGetters.current.delete(get);controller?.abort();document.removeEventListener('visibilitychange',vis)}
 },[view,tab]);
 // /api/ai/queue (Spec C, Part D): the Local AI Chat & Ask tab, plus Overview, where the Pause AI action and the
 // Media & AI row read the same lease snapshot.
 useEffect(()=>{
  if(!((view==='ai'&&(tab||'chat')==='chat')||view==='overview')){setAiQueue(null);setAiQueueErr(false);return}
  let alive=true,controller,inflight=false;
  async function get(){
   if(inflight)return;
   inflight=true;controller=new AbortController();const t=setTimeout(()=>controller.abort(),15000);
   try{const r=await fetch('/api/ai/queue',{cache:'no-store',signal:controller.signal});if(!r.ok)throw Error();if(alive){setAiQueue(await r.json());setAiQueueErr(false)}}
   catch{if(alive&&!(controller.signal.aborted&&document.hidden)){setAiQueue(null);setAiQueueErr(true)}}
   finally{clearTimeout(t);inflight=false}
  }
  aiQueueGet.current=get;
  get();const iv=setInterval(()=>{if(!document.hidden)get()},5000);
  const vis=()=>{if(!document.hidden)get()};document.addEventListener('visibilitychange',vis);
  return()=>{alive=false;controller?.abort();clearInterval(iv);document.removeEventListener('visibilitychange',vis);if(aiQueueGet.current===get)aiQueueGet.current=null}
 },[view,tab]);
 // /api/iptv: background-collected IPTV recorder & app build progress (Media page + Overview alert line).
 useEffect(()=>{
  if(!(view==='media'||view==='overview'))return;
  let alive=true,controller,inflight=false;
  async function get(){
   if(inflight)return;
   inflight=true;controller=new AbortController();const t=setTimeout(()=>controller.abort(),8000);
   try{const r=await fetch('/api/iptv',{cache:'no-store',signal:controller.signal});if(!r.ok)throw Error();if(alive){setIptv(await r.json());setIptvErr(false)}}
   catch{if(alive&&!(controller.signal.aborted&&document.hidden)){setIptvErr(true)}}
   finally{clearTimeout(t);inflight=false}
  }
  get();const iv=setInterval(()=>{if(!document.hidden)get()},30000);
  const vis=()=>{if(!document.hidden)get()};document.addEventListener('visibilitychange',vis);
  return()=>{alive=false;controller?.abort();clearInterval(iv);document.removeEventListener('visibilitychange',vis)}
 },[view]);
 // Tells the Android splash screen the dashboard has painted.
 useEffect(()=>{requestAnimationFrame(()=>requestAnimationFrame(()=>{try{window.AndroidBridge?.ready?.()}catch{}}))},[]);
 // Fast-poll triggers (Ask, engine switch, queue actions): the two 2 s-beat effects below keep their own timers,
 // but an immediate get() is requested by the trigger and the next interval is short while forced.
 const fastUntilRef=useRef(0),aiGeneratingRef=useRef(false),queueHolderRef=useRef(false),fastGetters=useRef(new Set());
 const triggerFast=()=>{fastUntilRef.current=Date.now()+15000;for(const g of [...fastGetters.current]){try{g()}catch{}}};
 useEffect(()=>{const on=()=>triggerFast();window.addEventListener('homelab-ai-action',on);return()=>window.removeEventListener('homelab-ai-action',on)},[]);
 const [aiLive,setAiLive]=useState(null),[aiLiveErr,setAiLiveErr]=useState(false),[emon,setEmon]=useState(null),[aiQueue,setAiQueue]=useState(null),[aiQueueErr,setAiQueueErr]=useState(false),aiQueueGet=useRef(null),[iptv,setIptv]=useState(null),[iptvErr,setIptvErr]=useState(false),[upd,setUpd]=useState(null),[updData,setUpdData]=useState(null),[updErr,setUpdErr]=useState(false),[fleet,setFleet]=useState(()=>{try{return JSON.parse(localStorage.getItem('homelab.fleet.v1'))}catch{return null}}),[fleetError,setFleetError]=useState(false);
 // Fleet and backup state: the last copy shows at once (this browser's, then the server's cache), so the Overview
 // never reads green just because the ~8 s Proxmox probe hasn't answered. An old server copy triggers a quick re-ask.
 useEffect(()=>{let alive=true,again,inflight=false;async function get(){if(inflight)return;inflight=true;const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),20000);try{const r=await fetch('/api/fleet',{cache:'no-store',signal:controller.signal});if(!r.ok)throw Error();const d=await r.json();if(alive){setFleet(d);setFleetError(false);try{localStorage.setItem('homelab.fleet.v1',JSON.stringify(d))}catch{}
  clearTimeout(again);if(d.cloud_backup?.running)again=setTimeout(get,15000);else if(d.checked_at&&Date.now()/1000-d.checked_at>90)again=setTimeout(get,12000)}}catch{if(alive&&!controller.signal.aborted)setFleetError(true)}finally{clearTimeout(timer);inflight=false}}get();const iv=setInterval(()=>{if(!document.hidden)get()},60000);const vis=()=>{if(!document.hidden)get()};document.addEventListener('visibilitychange',vis);return()=>{alive=false;clearInterval(iv);clearTimeout(again);document.removeEventListener('visibilitychange',vis)}},[]);
 // Updates (Spec C, Part D): one poll for the whole app - the Hosts nav badge, the Updates page and the "run now"
 // busy state. 3 s while a run is going, 20 s on Hosts → Updates, 60 s elsewhere; paused while the tab is
 // hidden, refreshed on visibility change.
 useEffect(()=>{let alive=true,again,inflight=false;
  async function get(){
   // One loop only: a visibility or manual refresh must not start a second chain beside the pending timer.
   if(inflight)return null;
   clearTimeout(again);
   if(document.hidden){again=setTimeout(get,10000);return null}
   inflight=true;
   try{const r=await fetch('/api/updates',{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error();
    const d=await r.json();lastUpdates=d;const items=d.items||[];
    if(alive){setUpdErr(false);setUpd({pending:items.filter(i=>i.state==='pending').length,failed:d.job?.status==='failed'&&d.job?.kind==='update'});setUpdData(d);updRunning.current=d.job?.status==='running'}
    return true}
   // A failed poll must be visible on the Updates page (audit #2 B2): it used to stay a skeleton forever.
   catch{if(alive)setUpdErr(true);return false}
   finally{inflight=false;if(alive)again=setTimeout(get,updRunning.current?3000:(view==='fleet'&&tab==='updates')?20000:60000)}
  }
  updRefresh.current=get;
  const vis=()=>{if(!document.hidden)get()};
  document.addEventListener('visibilitychange',vis);
  get();
  return()=>{alive=false;updRefresh.current=null;clearTimeout(again);document.removeEventListener('visibilitychange',vis)}
 },[view,tab]);
 useEffect(()=>{let alive=true;let controller;let running=false;async function load(){if(running)return;running=true;controller=new AbortController();const timer=setTimeout(()=>controller.abort(),12000);try{const r=await fetch('/api/telemetry',{signal:controller.signal,cache:'no-store'});if(!r.ok)throw Error();const d=await r.json();if(!alive)return;setData(d.updated_at?d:{});setError(false);}catch{if(alive)setError(true)}finally{clearTimeout(timer);running=false;if(alive)setRefreshing(false)}}loadRef.current=load;
  // The HTML arrives with the telemetry baked in (per-request inline, Spec C). If it is still fresh, the 5 s
  // interval makes the first fetch - no double request on load.
  const inlinedAt=window.__INITIAL_TELEMETRY__?.updated_at;
  if(!(valid(inlinedAt)&&Date.now()/1000-inlinedAt<5))load();
  const iv=setInterval(()=>{if(!document.hidden)load()},5000);const clock=setInterval(()=>{if(!document.hidden)setNow(Date.now())},15000);
  // No polling or clock ticks while the app is in the background; refresh as soon as it is visible again.
  const onVisible=()=>{if(!document.hidden)load()};document.addEventListener('visibilitychange',onVisible);
  return()=>{alive=false;controller?.abort();clearInterval(iv);clearInterval(clock);document.removeEventListener('visibilitychange',onVisible)}},[]);
 const storageSections=storageSectionsFor(view,tab);
 // The range switcher sets the window; pages without it ask for the 1 h default (Spec C, Part D).
 const storageWindow=['storage','network','media'].includes(view)||(view==='ai'&&tab==='gpus')?range:3600;
 useEffect(()=>{let alive=true,controller,running=false;async function load(){if(running)return;running=true;controller=new AbortController();const timer=setTimeout(()=>controller.abort(),12000);try{const r=await fetch(`/api/storage?window=${storageWindow}&sections=${encodeURIComponent(storageSections)}`,{signal:controller.signal,cache:'no-store'});if(!r.ok)throw Error();const d=await r.json();if(!d||typeof d!=='object'||(!('collected_at' in d)&&!Array.isArray(d.disks)))throw Error();if(alive){setStorage(prev=>mergeStorage(prev,d));setStorageError(false)}}catch{if(alive)setStorageError(true)}finally{clearTimeout(timer);running=false}}storageRef.current=load;load();const iv=setInterval(()=>{if(!document.hidden)load()},10000);const vis=()=>{if(!document.hidden)load()};document.addEventListener('visibilitychange',vis);return()=>{alive=false;controller?.abort();clearInterval(iv);document.removeEventListener('visibilitychange',vis)}},[storageWindow,storageSections]);
 useEffect(()=>{const onKey=ev=>{const editing=['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName);const modal=document.querySelector('.m3-dialog,.m3-nav-drawer.is-modal.open,.m3-xrail.is-modal');if(((ev.key==='k'&&(ev.metaKey||ev.ctrlKey))||(ev.key==='/'&&!editing))&&!modal){ev.preventDefault();if(command&&!cmdClosing)closeCommand();else{setCmdClosing(false);setCmdIndex(0);setCommand(true)}}if(ev.key==='Escape'){if(command)closeCommand();if(!busy)setDialog(null);setMenu(false);setRailModal(false)}};window.addEventListener('keydown',onKey);return()=>window.removeEventListener('keydown',onKey)},[busy,command,cmdClosing]);
 useEffect(()=>{if(command)setCmdIndex(0)},[cmdSearch,command]);
 useEffect(()=>{if(!menu)return;const previous=document.activeElement;document.querySelector('.sidebar .nav-item')?.focus();return()=>{if(previous?.isConnected)previous.focus()}},[menu]);
 // Idle-poll state: the two 2 s-beat effects re-read these on each reschedule.
 const aiGenerating=(emon?.state==='generating'||emon?.state==='reading')||aiLive?.is_active===true;
 aiGeneratingRef.current=aiGenerating;
 queueHolderRef.current=!!aiQueue?.holder;
 const wasActiveRef=useRef(false);
 useEffect(()=>{
  const active=aiGenerating||!!aiQueue?.holder;
  if(active&&!wasActiveRef.current)for(const g of [...fastGetters.current]){try{g()}catch{}}
  wasActiveRef.current=active;
 },[aiGenerating,aiQueue?.holder]);

 const fresh=!!data.updated_at&&!error&&now/1000-data.updated_at<45;
 const dashboardData={...data,ai:storage?.ai};
 // First load only: a page/tab whose required slice hasn't arrived yet shows a skeleton; after a failure the normal states take over.
 const missingSlice=!storageError&&(
  (view==='ai'&&tab==='gpus'&&storage?.pc_gpu===undefined&&storage?.gpu===undefined)||
  (view==='ai'&&tab==='history'&&storage?.ai_history===undefined)||
  (view==='ops'&&tab==='energy'&&storage?.energy===undefined)
 );
 const pageLoading=(['storage','media','ai','ops','network'].includes(view)&&(!storage||missingSlice)&&!storageError)||(view==='fleet'&&tab!=='updates'&&!fleet&&!fleetError);
 const known=catalog.filter(s=>{const st=serviceState(s,dashboardData);return st!==null&&st!=='unknown'&&st!=='asleep'&&st!=='stopped'}),online=known.filter(s=>serviceState(s,dashboardData)===true).length;
 const disks=storage?.disks||[];const driveFor=d=>(data.scrutiny?.drives||[]).find(x=>x.name===d?.device);const getDisk=id=>disks.find(d=>d.id===id)||{id,name:{scratch:'Proxmox scratch',array:'Unraid array',cache:'Unraid cache',parity:'Unraid parity'}[id]};
 const p=data.pve||{},u=data.unraid||{},dns=data.pihole||{},speed=data.speedtest||{},sys=data.syslog||{},sab=data.media?.sabnzbd||{};const dnsFresh=fresh&&sourceFresh(dns.primary)&&sourceFresh(dns.secondary),dnsLabel=!dnsFresh?'Unknown':dns.status==='mixed'?'Mixed':dns.blocking===true?'Protected':dns.blocking===false?'Paused':'Unknown';
 const alerts=Number(sys.warnings_24h||0)+Number(sys.errors_24h||0);const displayed=catalog.filter(s=>(view!=='services'||category==='all'||s.group===category)&&(filter==='all'||(filter==='pinned'?favorites.includes(s.id):filter==='online'?serviceState(s,dashboardData)===true:filter==='unmonitored'?serviceState(s,dashboardData)===null:filter==='stale'?serviceState(s,dashboardData)==='stale':serviceState(s,dashboardData)===false))&&`${s.name} ${s.desc} ${s.ip}`.toLowerCase().includes(serviceSearch.toLowerCase()));
 // Alert snooze (30 Oct 2026): homelab-alerts, the Proxmox watchdog and the Unraid agent hold new alerts until it ends.
 const [snooze,setSnooze]=useState(null);
 // /api/maintenance (Spec C, Part D): AbortController cancelled on unmount.
 useEffect(()=>{let alive=true,controller=new AbortController();async function load(){try{const r=await fetch('/api/maintenance',{cache:'no-store',signal:controller.signal});if(r.ok&&alive)setSnooze(await r.json())}catch{}}
  load();const iv=setInterval(()=>{if(!document.hidden)load()},30000);return()=>{alive=false;controller.abort();clearInterval(iv)}},[]);
 const snoozeFor=async minutes=>{const d=await postAction('/api/action/maintenance',{minutes}).catch(()=>({ok:false}));if(d.ok){setSnooze(d);setDialog(null);notify(minutes?`Alerts snoozed until ${new Date(d.until*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'})}.`:'Alerts are back on.')}else{setDialog(null);notify(d.error||'The snooze could not be saved.')}};
 const snoozeUntil=snooze?.active?new Date(snooze.until*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):null;
 const openSnooze=()=>setDialog({type:'snooze',icon:'notifications_paused',title:'Snooze alerts?',text:'New problems found by homelab-alerts, the Proxmox watchdog and Unraid (except critical alerts) wait until the snooze ends, then alert if they are still there. Uptime Kuma, Scrutiny and Proxmox\'s own notifications still send.',choices:[30,120,240].map(m=>({label:m<60?`${m} min`:`${m/60} h`,run:()=>snoozeFor(m)}))});
 const openResumeSnooze=()=>setDialog({type:'snooze',icon:'notifications_paused',title:'Resume alerts now?',text:`Alerts are currently snoozed until ${snoozeUntil}. Resume notifications immediately?`,confirmLabel:'Resume alerts',run:()=>snoozeFor(0)});
 const snoozeButton=snooze?.active?<button className="m3-btn m3-btn--tonal m3-state secondary-button is-snoozed" onClick={()=>snoozeFor(0)} aria-label={`Alerts snoozed until ${snoozeUntil}. Resume alerts`}><Icon name="notifications_paused" size={16}/>Snoozed until {snoozeUntil} · Resume</button>:<button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!snooze} onClick={openSnooze}><Icon name="notifications_paused" size={16}/>Snooze alerts</button>;
 const openDnsDialog=()=>setDialog({type:'dns',enable:dns.blocking===false,title:dns.blocking===false?'Resume DNS?':'Pause DNS (5 min)?',text:'This applies to both Pi-hole servers. Other devices on the network will be affected.',confirmLabel:dns.blocking===false?'Resume DNS':'Pause DNS (5 min)'});
 const openClearLogsDialog=()=>setDialog({type:'logs',title:'Clear the current log alerts?',text:'This clears the current 24-hour alert summary in your syslog monitor.',confirmLabel:'Clear alerts'});
 // Pause AI off the Overview quick-action row (design review 2026-11-27): the same guarded action as on Local AI.
 const aiPaused=aiQueue?.manual_paused===true;
 const openAIPauseDialog=()=>{const v=!aiPaused;setDialog({type:'ai-pause',icon:v?'pause':'play_arrow',title:v?'Unload models & pause AI?':'Resume Local AI?',text:v?'Unloads any model in RTX 5070 Ti VRAM and holds incoming pi, Pocket and Open WebUI requests until you resume. Useful before launching a game.':'Allows pi, Pocket and Open WebUI requests to load models on the gaming PC again.',confirmLabel:v?'Pause AI · Free VRAM':'Resume AI',run:async()=>{window.dispatchEvent(new Event('homelab-ai-action'));try{const d=await postAction('/api/action/ai-pause',{paused:v});setDialog(null);if(d.ok){notify(v?'AI paused: models unloaded, requests held until you resume.':'Local AI is running again.');aiQueueGet.current?.()}else notify(typeof d?.error==='string'?d.error:d?.error?.message||'The pause state could not be set.',true)}catch{setDialog(null);notify('The pause state could not be set.',true)}}})};
 const pcSignal=storage?.ai?.pc,pcOnline=pcSignal?pcSignal.online===true:sourceFresh(storage?.ai?.desktop);
 const runPcSleep=force=>async()=>{try{const d=await postAction('/api/action/sleep-pc',{force});if(d.ok){setDialog(null);notify(d.already?(d.action==='already asleep'?'The PC is already asleep.':'The PC is already going to sleep.'):'The PC shows a 60-second warning, then sleeps.')}else if(d.busy)setDialog({type:'pc',icon:'moon',title:`The GPU is busy (${d.gpu}%)`,text:'A game or model may be running. Put the PC to sleep anyway?',confirmLabel:'Sleep anyway',run:runPcSleep(true)});else{setDialog(null);notify(d.error||'The PC did not accept the request.')}}catch{setDialog(null);notify('Could not reach the gaming PC.')}};
 async function wakePc(){try{const d=await postAction('/api/action/wake-pc');notify(d.ok?(d.already?(d.cancelled_sleep?'The PC is on. Its sleep countdown was cancelled.':'The PC is already on.'):'Wake signal sent. From sleep, the models are back in about 30 s.'):'The wake signal could not be sent.')}catch{notify('The wake signal could not be sent.')}}
const openPcPowerDialog=()=>pcOnline?setDialog({type:'pc',icon:'moon',title:'Put the gaming PC to sleep?',text:'It shows a 60-second warning on screen first. Wake PC brings it back.',confirmLabel:'Sleep PC',run:runPcSleep(false)}):wakePc();
  const power=<PcPowerControl pc={pcSignal??storage?.ai?.desktop} ask={setDialog} notify={notify}/>;
 const issues=[];
 {const down=known.filter(s=>serviceState(s,dashboardData)===false);if(fresh&&down.length)issues.push({label:`${down.length} ${down.length===1?'service':'services'} down`,go:()=>navigate('services',null,{filter:'offline'})})}
 if(dnsFresh&&dns.status==='mixed')issues.push({label:'DNS cluster mixed',go:()=>navigate('network')});
 if(upd?.failed)issues.push({label:'Update run failed',go:()=>navigate('fleet',null,{tab:'updates'})});
 if(upd?.pending)issues.push({label:`${upd.pending} ${upd.pending===1?'update':'updates'} pending`,go:()=>navigate('fleet',null,{tab:'updates'}),soft:true});
 {const b=storage?.activity?.recovery?.backup;if(b?.latest?.status&&b.latest.status!=='OK')issues.push({label:'Backup job failed',go:()=>navigate('ops','ops-backups',{tab:'backups'})})}
 if(storage?.activity?.nightly?.status==='failed')issues.push({label:'Nightly log review failed',go:()=>navigate('ops','ops-logs',{tab:'logs'})});
 if(fresh&&sourceFresh(sys)&&Number(sys.errors_24h)>0)issues.push({label:`${num(sys.errors_24h)} log ${Number(sys.errors_24h)===1?'error':'errors'}`,go:()=>navigate('ops','ops-logs',{tab:'logs'}),clear:openClearLogsDialog});
 {const bad=(data.scrutiny?.drives||[]).filter(d=>d.healthy===false);if(sourceFresh(data.scrutiny)&&bad.length)issues.push({label:'Drive health warning',go:()=>navigate('storage')})}
 {const t=Date.parse(String(speed.tested_at||'').replace(' ','T'));if(Number.isFinite(t)&&Date.now()-t>14*3600000)issues.push({label:'Speed tests failing',go:()=>navigate('network'),soft:true})}
 {const cb=fleet?.cloud_backup;if(cb&&!cb.running&&cb.last_failed_start)issues.push({label:'Cloud backup failed',go:()=>navigate('ops','ops-backups',{tab:'backups'})});else if(cb?.last_success&&Date.now()/1000-cb.last_success>36*3600)issues.push({label:'Cloud backup stale',go:()=>navigate('ops','ops-backups',{tab:'backups'})});else if((cb?.sources||[]).some(x=>x.last&&Date.now()/1000-x.last>x.stale_h*3600))issues.push({label:'Cloud backup stale',go:()=>navigate('ops','ops-backups',{tab:'backups'})})}
 async function checkUpdates(){try{const d=await postAction('/api/updates',{action:'check'});notify(d.ok?'Checking for updates. Results appear in Hosts & containers → Updates.':(d.error||'The check could not start.'))}catch{notify('Could not reach the update service.')}}
 const pin=(id,ev)=>{
  // Unpinning unmounts this card; focus the next card's pin button (or the list heading when none).
  const btn=ev?.currentTarget;
  const article=btn?.closest?.('.service-card');
  // Step across sibling groups: the whole grid/list is the card pool, not just the group this card is in
  // (the last card of a group otherwise has no next and focus fell to body - audit #2 B6).
  const list=article?.closest?.('.service-groups,.service-grid')||article?.closest?.('.service-list');
  const cards=[...(list?.querySelectorAll('.service-card')||[])];
  const i=cards.indexOf(article);
  const next=cards[i+1]||cards[i-1];
  const target=next?.getAttribute?.('data-id')||null;
  setFavorites(old=>old.includes(id)?old.filter(x=>x!==id):[...old,id]);
  requestAnimationFrame(()=>{
   const targetBtn=target?document.querySelector(`.service-card[data-id="${CSS.escape(target)}"] .pin-button`):null;
   const fallback=document.querySelector('.ov-favorites .section-heading h2,.m3-page-header__title');
   (targetBtn||fallback)?.focus?.({preventScroll:true});
  });
 };
 const rows=items=><div className="service-list">{items.map(s=><ServiceCard key={s.id} row service={s} data={dashboardData} favorite={favorites.includes(s.id)} onFavorite={pin}/>)}</div>;
 const SERVICE_GROUPS=[['media','Media'],['ai','AI'],['network','Network'],['infra','Infrastructure'],['cloud','Tools']];
 const grouped=items=>{const pinned=items.filter(s=>favorites.includes(s.id)),rest=items.filter(s=>!favorites.includes(s.id));return <div className="service-groups">{pinned.length>0&&<section className="service-group"><h3 className="service-group__title"><Icon name="star" size={18} filled/>Pinned <span className="count">{pinned.length}</span></h3>{rows(pinned)}</section>}{SERVICE_GROUPS.map(([g,l])=>{const list=rest.filter(s=>s.group===g);return list.length?<section className="service-group" key={g}><h3 className="service-group__title">{l} <span className="count">{list.length}</span></h3>{rows(list)}</section>:null})}</div>};
 const grid=items=><div className="service-grid">{items.map(s=><ServiceCard key={s.id} service={s} data={dashboardData} favorite={favorites.includes(s.id)} onFavorite={pin}/>)}</div>;
 const ranges=<Segmented compact label="History range" value={range} onChange={setRange} options={[[900,'15m'],[3600,'1h'],[21600,'6h'],[86400,'24h']]}/>;
 async function action(choice){if(!dialog)return;const gate={'pc':['Sleep PC','Put the gaming PC to sleep. It shows a 60-second warning first.'],'dns':['Pause DNS','Applies to both Pi-hole servers.'],'ai-pause':['Pause AI','Unloads models and holds requests.'],'logs':['Clear alerts','Clears the 24-hour syslog alert summary.'],'ai-queue-force':['Force release','Interrupts the active GPU session.']}[dialog.type];if(gate){const r=await __biometricGate(gate[0],gate[1]);if(!r.ok){setDialog(null);notify(r.reason==='cancelled'?'Biometric check cancelled.':'Biometric check did not complete.');return}}const run=choice?.run||dialog.run;if(run){setBusy(true);try{await run()}finally{setBusy(false)}return}setBusy(true);try{const res=await fetch(dialog.type==='dns'?'/api/action/pihole-toggle':'/api/action/syslog-clear',{method:'POST',headers:{'Content-Type':'application/json','X-Dashboard-Action':'1'},body:JSON.stringify(dialog.type==='dns'?{enable:dialog.enable===true,timer:300}:{})});const result=await res.json();if(!res.ok||!result.ok)throw Error();if(result.results&&Object.values(result.results).some(v=>v===false||v?.ok===false||v?.success===false))throw Error();notify('Request completed. Refreshing status.');setDialog(null);loadRef.current?.()}catch{setDialog(null);notify('The action could not be confirmed. Check the service directly.')}finally{setBusy(false)}}
 async function copy(text){try{if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(text);else{const ta=document.createElement('textarea');ta.value=text;ta.style.position='fixed';ta.style.opacity='0';document.body.appendChild(ta);ta.select();const ok=document.execCommand('copy');ta.remove();if(!ok)throw Error()}notify('Address copied')}catch{notify('Copy unavailable. Select the address to copy it.')}}
 const hostList=[...(p.guests||[]).map(g=>({...g,online:sourceFresh(p)?g.online:null,id:'p'+g.vmid,kind:g.type,detail:`Proxmox · ${g.vmid}`,ram:g.ram_mb})),...(u.containers||[]).map(g=>({...g,online:sourceFresh(u)?g.online:null,id:'u'+g.name,kind:'Docker',detail:'Unraid',ram:g.ram_mb}))];
 const sortHosts=key=>setHostSort(x=>x.key===key?{key,dir:-x.dir}:{key,dir:key==='cpu'||key==='memory'?-1:1});
 const hostSorters={name:(a,b)=>a.name.localeCompare(b.name),platform:(a,b)=>a.kind.localeCompare(b.kind)||a.name.localeCompare(b.name),cpu:(a,b)=>(Number(a.cpu)||0)-(Number(b.cpu)||0),memory:(a,b)=>(Number(a.ram)||0)-(Number(b.ram)||0),state:(a,b)=>(a.online===false)-(b.online===false)||a.name.localeCompare(b.name)};
 const hostScope=hostPlat==='proxmox'?hostList.filter(h=>h.kind!=='Docker'):hostPlat==='unraid'?hostList.filter(h=>h.kind==='Docker'):hostList;
 const filteredHosts=hostScope.filter(h=>`${h.name} ${h.detail} ${h.kind}`.toLowerCase().includes(fleetSearch.toLowerCase())).sort((a,b)=>(hostSorters[hostSort.key]||hostSorters.state)(a,b)*hostSort.dir);
 // Navigation: [id,label,icon]. SHORT labels are for the rail, bar and More sheet. PRIMARY order = compact bar (first 4).
 const SHORT={overview:'Overview',services:'Services',ai:'Local AI',media:'Media',network:'Network',fleet:'Hosts',storage:'Storage',ops:'Operations'};
 const PRIMARY=['overview','services','media','ai','network','storage'];
 const MORE_PAGES=['network','fleet','storage','ops'];
 const navName=(id,label)=>id==='services'?`${label} ${catalog.length}`:label;
 const updBadge=upd?.pending>0?upd.pending:undefined;
 const drawerItems=modal=>navigation
  .filter(([id])=>(modal&&win==='compact')?MORE_PAGES.includes(id):true)
  .map(([id,label,icon])=><button key={id} type="button" className="m3-nav-drawer__item m3-state nav-item" onClick={()=>navigate(id)} aria-current={view===id?'page':undefined}><Icon name={icon} size={24}/><span className="m3-nav-drawer__label">{label}</span>{id==='services'&&<span className="m3-nav-drawer__badge">{catalog.length}</span>}{id==='fleet'&&updBadge&&<span className="m3-nav-drawer__badge" aria-label={`${updBadge} pending`}>{updBadge}</span>}</button>);
 // Brand corner = logo + live status (Ryan, 27 Oct): what the homelab is doing right now, and a way back to Overview.
 const hard=issues.filter(i=>!i.soft).length;
 // Backup status needs both sources: fleet (cloud backup) and storage (Proxmox jobs, parity). Until both answer it is
 // 'checking'; if either failed or came back without backup data it is 'unknown'. Neither ever reads as All clear.
 const bkPending=(!fleet&&!fleetError)||(!storage&&!storageError),bkUnknown=!bkPending&&(!fleet?.cloud_backup||!storage?.activity?.recovery);
 const calm=bkPending?'Checking backups…':bkUnknown?'Backup status unknown':'All clear';
 const isCalm=fresh&&hard===0;
 const brandTitle=!fresh?'Waiting for data':hard?`${hard} ${hard===1?'thing needs':'things need'} attention`:calm;
 const brandSub=fresh?`${online} of ${known.length} monitored`:'Telemetry is reconnecting';
 const lastRead=valid(data.updated_at)?new Date(data.updated_at*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):null;
 // Overview calm card (SPEC 2026-11-27): one supporting line under the title and a label/value/context tile each.
 const calmSupport=bkPending?(lastRead?`Telemetry checked ${lastRead} · backups still loading`:'Backups still loading'):bkUnknown?(lastRead?`Telemetry checked ${lastRead} · backup status unavailable`:'Backup status unavailable'):(lastRead?`Everything reachable · checked ${lastRead}`:'Everything reachable');
 const calmServicesCtx=known.length&&online<known.length?`${known.length-online} down`:'all reachable';
 const calmDevices=sourceFresh(data.netalertx)&&valid(data.netalertx.connected);
 const calmDevicesCtx=calmDevices?'on the network':'no reading yet';
 const calmDnsCtx=dnsFresh&&valid(dns.pct)?`${num(dns.pct,1)}% blocked`:dnsFresh?(dns.blocking===true?'both Pi-holes protecting':dns.blocking===false?'both Pi-holes paused':'no readings'):'no reading yet';
 const calmLogsFresh=sourceFresh(sys);
 const calmLogsCtx=calmLogsFresh?(Number(alerts)===0?'quiet':`${num(sys.errors_24h)} ${Number(sys.errors_24h)===1?'error':'errors'} · ${num(sys.warnings_24h)} ${Number(sys.warnings_24h)===1?'warning':'warnings'}`):'no reading yet';
 const brand=cls=><a className={cls+' m3-brand'+(hard?' is-attention':'')+(!fresh?' is-stale':'')} href="#/overview" aria-label={`Overview. ${brandTitle}, ${brandSub}`} onClick={ev=>{ev.preventDefault();navigate('overview')}}><LogoMark size={32}/><span className="m3-brand__text"><strong>{brandTitle}</strong><small>{brandSub}</small></span></a>;
 const drawerBody=modal=><>{modal&&<span className="m3-sheet__handle" aria-hidden="true"/>}{modal&&<IconButton icon="close" label="Close navigation" className="m3-nav-drawer__close" touch onClick={()=>setMenu(false)}/>}{win==='compact'&&<h2 className="m3-sheet__title">More</h2>}{win!=='compact'&&brand('m3-nav-drawer__brand')}{drawerItems(modal)}{win!=='compact'&&<div className="m3-nav-drawer__footer"><Divider/><p className="m3-nav-drawer__meta m3-body-medium"><span className="live-dot"/> Local network 192.168.0.0/24 · {num(sourceFresh(data.netalertx)?data.netalertx.connected:null)} devices</p></div>}</>;
 const railItem=([id,label,icon],extra='')=><button key={id} type="button" className={'m3-nav-rail__item nav-item '+extra} onClick={()=>navigate(id)} aria-current={view===id?'page':undefined} aria-label={navName(id,label)+(id==='fleet'&&updBadge?` ${updBadge} pending`:'')}><span className="m3-nav-indicator"><BadgeHost count={id==='fleet'?updBadge:undefined}><Icon name={icon} size={24}/></BadgeHost></span><span className="m3-nav-label">{SHORT[id]}</span></button>;
 // Expressive navigation rail: collapsed 96px (icon in a 56x32 indicator, label below) or expanded (icon + label in a 56px pill).
 const railExpanded=win==='large'?railPref:(win==='expanded'&&railModal);
 const xrailItem=([id,label,icon])=><button key={id} type="button" className="m3-xrail__item nav-item" onClick={()=>navigate(id)} aria-current={view===id?'page':undefined} aria-label={navName(id,label)+(id==='fleet'&&updBadge?` ${updBadge} pending`:'')}><span className="m3-nav-indicator m3-xrail__indicator"><BadgeHost count={!railExpanded&&id==='fleet'?updBadge:undefined}><Icon name={icon} size={24}/></BadgeHost></span><span className="m3-xrail__label">{railExpanded?label:SHORT[id]}</span>{railExpanded&&id==='services'&&<span className="m3-xrail__count">{catalog.length}</span>}{railExpanded&&id==='fleet'&&updBadge&&<span className="m3-xrail__count">{updBadge}</span>}</button>;
 const railItems=navigation;
 // The sheet's scrim fades out with the sheet (200 ms), then leaves the layout. A faded but still-displayed scrim made
 // Android's Back think a sheet was open, so Back did nothing on any page reached from More (Ryan, 30 Oct 2026).
 const modalDrawer=(win==='compact'||(win==='medium'&&menu))&&<><div {...scrimProps({onClose:()=>setMenu(false),leaving:!menu,style:menu||!scrimGone?undefined:{display:'none'}})}/><nav className={'m3-nav-drawer is-modal'+(win==='compact'?' sidebar is-sheet':'')+(menu?' open':'')+(navClosing?' is-nav-closing':'')} {...shellProps({modal:menu,label:win==='compact'?'More destinations':'Navigation menu'})} onPointerDown={sheetDown} onPointerMove={sheetMove} onPointerUp={sheetUp} onPointerCancel={sheetUp} onKeyDown={trapTab} ref={el=>{if(el)el.inert=!menu}}>{drawerBody(true)}</nav></>;
 const serviceDirectory=<div className="service-directory"><div className="section-heading"><div></div><div className="directory-controls"><label className="inline-search"><Icon name="search" size={16}/><input aria-label="Filter services" placeholder="Filter services…" value={serviceSearch} onChange={ev=>setServiceSearch(ev.target.value)}/></label><MenuSelect aria-label="Service status filter" value={filter} onChange={v=>{haptic('tap');setFilter(v)}}
  options={[{value:'all',label:'All statuses'},{value:'pinned',label:'Pinned'},{value:'online',label:'Online'},{value:'offline',label:'Unreachable'},{value:'unmonitored',label:'Unmonitored'},{value:'stale',label:'Stale'}]}/></div></div>{view==='services'&&<div className="chip-row service-categories" role="group" aria-label="Service category">{[['all','All'],...SERVICE_GROUPS].map(([v,l])=>{const on=category===v;return <button type="button" key={v} className={'m3-chip m3-state'+(on?' has-icon':'')} aria-pressed={on} onClick={()=>setCategory(v)}>{on&&<Icon name="check" size={18}/>}{l}</button>})}</div>}{displayed.length?(view==='services'?grouped(displayed):rows(displayed)):<div className="empty"><Icon name="search" size={30}/><h3>No matching services</h3><p>Try a different name or IP address.</p><button className="m3-btn m3-btn--tonal m3-state secondary-button" onClick={()=>{setServiceSearch('');setFilter('all');setCategory('all');requestAnimationFrame(()=>document.querySelector('.inline-search input')?.focus())}}>Clear filters</button></div>}</div>;
 const jump=id=>{const el=document.getElementById(id);if(!el)return;el.scrollIntoView({behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});el.focus({preventScroll:true})};
 const shell=<>
 {(win==='expanded'||win==='large')&&<><nav className={'m3-xrail sidebar'+(railExpanded?' is-expanded':'')+(win==='expanded'&&railModal?' is-modal':'')} {...shellProps({modal:win==='expanded'&&railModal,label:'Navigation'})} onKeyDown={win==='expanded'&&railModal?trapTab:undefined}>
  <div className="m3-xrail__top"><IconButton icon={railExpanded?'menu_open':'menu'} label={railExpanded?'Collapse navigation':'Expand navigation'} touch aria-expanded={railExpanded} onClick={()=>win==='large'?setRailPref(!railPref):setRailModal(!railModal)}/>{railExpanded&&brand('m3-xrail__brand')}</div>
  {navigation.map(n=>xrailItem(n))}
  {railExpanded&&<p className="m3-xrail__meta m3-body-small"><span className="live-dot"/> Local network · {num(sourceFresh(data.netalertx)?data.netalertx.connected:null)} devices</p>}
 </nav>{win==='expanded'&&railModal&&<div {...scrimProps({onClose:()=>setRailModal(false)})}/>}</>}
 {win==='medium'&&<nav className="m3-nav-rail sidebar" aria-label="Navigation"><IconButton icon="menu" label="Open navigation" className="m3-nav-rail__menu" touch aria-expanded={menu} onClick={()=>setMenu(!menu)}/>{railItems.map(n=>railItem(n))}</nav>}
 </>;
 const topBar=<header className={'m3-top-app-bar topbar'+(scrolled?' is-scrolled':'')}>
  <span key={view} className="m3-top-app-bar__title" aria-hidden={!scrolled}>{view==='overview'?'Overview':win==='compact'?SHORT[view]:navigation.find(n=>n[0]===view)?.[1]}</span>
  {(win==='expanded'||win==='large')&&<div className="m3-search-bar-wrap"><button type="button" className="m3-search-bar m3-state" aria-label="Find a service" onClick={()=>{haptic('tick');setCmdIndex(0);setCommand(true)}}><Icon name="search" size={24}/><span className="m3-search-bar__text">Search pages, actions, services</span><Chip compact tone="neutral">⌘ K</Chip></button></div>}
  <div className="m3-top-app-bar__actions">
   {(win==='compact'||win==='medium')&&<IconButton icon="search" label="Find a service" touch onClick={()=>{haptic('tick');setCmdIndex(0);setCommand(true)}}/>}
   {fresh?<span className="live-chip live-chip--quiet" title="Live"><i className="live-chip__dot" aria-hidden="true"/>Live</span>:<Chip compact tone="warning" icon="schedule" className="live-chip" title="Sync pending"><span className="live-chip__text">Sync pending</span></Chip>}
   <IconButton icon="refresh" label="Refresh telemetry" touch className={refreshing?'spinning':''} onClick={()=>{setRefreshing(true);loadRef.current?.();storageRef.current?.();notify('Refreshing telemetry…')}}/>
   <AppearanceMenu pref={themePref} onSet={v=>{haptic('tap');setThemePref(v)}} onColours={()=>{haptic('tap');setPalette(true)}}/>
  </div></header>;
 const pageSub=(()=>{
  const date=new Date(now).toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});
  if(view==='overview')return[date,valid(data.weather?.temp_f)?[`${data.weather.temp_f}°F`,data.weather.desc].filter(Boolean).join(' · '):null].filter(Boolean).join(' · ');
  if(view==='services')return known.length?`${displayed.length} ${displayed.length===1?'service':'services'} · ${online} of ${known.length} monitored online`:'Waiting for readings';
  if(view==='storage'){const drives=data.scrutiny?.drives||[],bad=drives.filter(d=>d.healthy===false);return[`${disks.length||4} pools`,drives.length?`${drives.length} drives`:null,sourceFresh(data.scrutiny)?(bad.length?`${bad.length} SMART ${bad.length===1?'warning':'warnings'}`:'all SMART OK'):'SMART unknown'].filter(Boolean).join(' · ')}
  if(view==='media'){const m=data.media||{};return[sourceFresh(m.jellyfin)?`${num(m.jellyfin.active_streams)} streaming`:null,sourceFresh(m.sabnzbd)?`${num(m.sabnzbd.queue)} in the SABnzbd queue`:null,sourceFresh(m.readarr)&&Number(m.readarr.queue)?`${num(m.readarr.queue)} books waiting`:null].filter(Boolean).join(' · ')||'Waiting for readings'}
  if(view==='ai'){const a=storage?.ai||{},live=sourceFresh(a.desktop),kv=sourceFresh(a.kv),q4=sourceFresh(a.qwen4),fl=sourceFresh(a.flash),nemo=sourceFresh(a.nemo),glim=sourceFresh(a.glimmer);if(!live&&!kv&&!q4&&!fl&&!nemo&&!glim)return'Waiting for engine status';const loaded=[live&&(a.desktop?.models||[]).some(m=>m.state==='loaded'),kv&&(a.kv?.models||[]).some(m=>m.state==='loaded'),q4&&a.qwen4?.loaded,fl&&a.flash?.loaded,nemo&&a.nemo?.loaded,glim&&a.glimmer?.loaded].filter(Boolean).length;return loaded?`${loaded} model${loaded>1?'s':''} loaded`:'No model loaded'}
  if(view==='network')return[valid(speed.dl)&&valid(speed.ul)?`${num(speed.dl/1e3,2)} Gbps down · ${num(speed.ul)} Mbps up`:null,dnsFresh?`DNS ${dnsLabel.toLowerCase()}`:null].filter(Boolean).join(' · ')||'Waiting for readings';
  if(view==='fleet'){if(tab==='updates'){const n=typeof upd?.pending==='number'?upd.pending:null;return n==null?'Waiting for update status':n?`${n} update${n>1?'s':''} available`:'Up to date'}return hostList.length?`${hostList.filter(h=>h.online===true).length} running · ${hostList.filter(h=>h.online===false).length} stopped · ${hostList.length} guests`:'Waiting for host data'}
  if(view==='ops'){const cb=fleet?.cloud_backup;let age=null;if(cb?.last_success){const s=Date.now()/1e3-cb.last_success;age=`Backup ${fmtRelative(s)||'—'}`}return[age,sourceFresh(sys)?`${num(sys.errors_24h)} errors · ${num(sys.warnings_24h)} warnings (24 h)`:null].filter(Boolean).join(' · ')||'Waiting for status'}
  return date;
 })();
 const opsTabs=[{id:'backups',label:'Backups',icon:'backup'},{id:'energy',label:'Energy',icon:'bolt'},{id:'logs',label:'Logs & review',shortLabel:'Logs',icon:'receipt_long'},{id:'timeline',label:'Timeline',icon:'history'}];
 const fleetTabs=[{id:'hosts',label:'Hosts',icon:'layers'},{id:'updates',label:'Updates',icon:'refresh',badge:updBadge}];
 const aiTabs=[{id:'chat',label:'Chat & Ask',icon:'forum'},{id:'monitor',label:'Monitor',icon:'monitoring'},{id:'gpus',label:'GPUs',icon:'activity'},{id:'history',label:'History',icon:'history'}];
 const cmdQuery=cmdSearch.trim().toLowerCase();
 const cmdPages=[
  {id:'p-overview',kind:'page',label:'Overview',sub:'Health, quick actions and activity',icon:'home',view:'overview',tab:null,kw:'home status health dashboard'},
  {id:'p-services',kind:'page',label:'All services',sub:`${catalog.length} homelab services`,icon:'grid',view:'services',tab:null,kw:'apps directory pinned'},
  {id:'p-search-router',kind:'page',label:'Search Router',sub:'Local AI · Monitor: cache, tiers, budgets, breakers',icon:'bolt',view:'ai',tab:'monitor',kw:'searxng search router stats cache tier breaker exa tavily brave'},
  {id:'p-ai-chat',kind:'page',label:'Local AI · Chat & Ask',sub:'Loaded model, Open WebUI, Ask box, Pause AI',icon:'forum',view:'ai',tab:'chat',kw:'llm chat qwen gemma ask'},
  {id:'p-ai-monitor',kind:'page',label:'Local AI · Monitor',sub:'Engine, GPU and expert telemetry',icon:'monitoring',view:'ai',tab:'monitor',kw:'engine monitor vram tokens gpu experts'},
  {id:'p-ai-gpus',kind:'page',label:'Local AI · GPUs',sub:'RTX 5070 Ti and Intel Arc A310 metrics',icon:'activity',view:'ai',tab:'gpus',kw:'vram power temp rtx a310'},
  {id:'p-ai-history',kind:'page',label:'Local AI · History',sub:'Request speed and session history',icon:'history',view:'ai',tab:'history',kw:'requests sessions timings tok/s'},
  {id:'p-media',kind:'page',label:'Media & downloads',sub:'Now playing, search, SABnzbd and debrid',icon:'play',view:'media',tab:null,kw:'jellyfin movies shows torrent usenet'},
  {id:'p-network',kind:'page',label:'Network & DNS',sub:'Speedtest, Pi-hole cluster and LAN map',icon:'network',view:'network',tab:null,kw:'wan dns wifi pihole lan'},
  {id:'p-fleet',kind:'page',label:'Hosts & containers',sub:'Proxmox, Unraid, Orange Pi and fleet',icon:'layers',view:'fleet',tab:'hosts',kw:'proxmox unraid orangepi lxc docker'},
  {id:'p-updates',kind:'page',label:'Hosts · Updates',sub:updBadge?`${updBadge} pending`:'Check and install guest updates',icon:'refresh',view:'fleet',tab:'updates',kw:'apt docker upgrade pending'},
  {id:'p-storage',kind:'page',label:'Storage',sub:'Disk throughput, capacity and SMART health',icon:'disk',view:'storage',tab:null,kw:'array cache parity scratch smart'},
  {id:'p-ops-backups',kind:'page',label:'Operations · Backups',sub:'Proxmox jobs, off-site restic and parity',icon:'backup',view:'ops',tab:'backups',kw:'infra recovery cloud restore'},
  {id:'p-ops-energy',kind:'page',label:'Operations · Energy',sub:'Homelab power draw and electricity cost',icon:'bolt',view:'ops',tab:'energy',kw:'infra watts kwh power cost'},
  {id:'p-ops-logs',kind:'page',label:'Operations · Logs & review',sub:'Nightly log review and syslog groups',icon:'receipt_long',view:'ops',tab:'logs',kw:'infra nightly syslog warnings errors'},
  {id:'p-ops-timeline',kind:'page',label:'Operations · Timeline',sub:'What changed in the last 7 days',icon:'history',view:'ops',tab:'timeline',kw:'infra events changes deploys'},
 ].filter(x=>!cmdQuery||`${x.label} ${x.sub} ${x.kw}`.toLowerCase().includes(cmdQuery));
 const cmdActions=[
  {id:'a-pc',kind:'action',label:pcOnline?'Sleep Gaming PC':'Wake Gaming PC',sub:pcOnline?'Confirm first · disruptive':'One tap · not destructive',icon:pcOnline?'moon':'power_settings_new',kw:'gaming pc power wol sleep wake',run:openPcPowerDialog},
  ...(dnsFresh&&typeof dns.blocking==='boolean'?[{id:'a-dns',kind:'action',label:dns.blocking===false?'Resume DNS':'Pause DNS (5 min)',sub:'Applies to both Pi-hole servers · confirms first',icon:'shield',kw:'pihole dns blocking pause resume',run:openDnsDialog}]:[]),
  ...(snooze?[{id:'a-snooze',kind:'action',label:snooze.active?'Resume alerts':'Snooze alerts',sub:snooze.active?`Snoozed until ${snoozeUntil} · confirms first`:'Hold non-critical alerts · confirms first',icon:'notifications_paused',kw:'maintenance mute alerts snooze',run:snooze.active?openResumeSnooze:openSnooze}]:[]),
  {id:'a-updates',kind:'action',label:'Check for updates',sub:'Read-only check across hosts · one tap',icon:'refresh',kw:'updates check scan',run:()=>checkUpdates()},
  ...(sourceFresh(sys)?[{id:'a-logs',kind:'action',label:'Clear log alerts',sub:'Clears 24h syslog alert summary · confirms first',icon:'bell',kw:'syslog clear warnings errors',run:openClearLogsDialog}]:[]),
  {id:'a-theme',kind:'action',label:theme==='dark'?'Switch to light theme':'Switch to dark theme',sub:'Toggle appearance on this device',icon:theme==='dark'?'sun':'moon',kw:'theme dark light mode colour',run:()=>setTheme(v=>v==='dark'?'light':'dark')},
  {id:'a-refresh',kind:'action',label:'Refresh telemetry',sub:'Fetch fresh readings now · one tap',icon:'refresh',kw:'reload sync refresh',run:()=>{setRefreshing(true);loadRef.current?.();storageRef.current?.();notify('Refreshing telemetry…')}},
 ].filter(x=>!cmdQuery||`${x.label} ${x.sub} ${x.kw}`.toLowerCase().includes(cmdQuery));
 const cmdServicePool=cmdQuery?catalog:catalog.filter(s=>favorites.includes(s.id));
 const cmdServices=cmdServicePool.filter(s=>!cmdQuery||`${s.name} ${s.desc} ${s.ip||''}`.toLowerCase().includes(cmdQuery)).map(s=>{
  const st=serviceState(s,dashboardData);
  const stLabel=st===null?'Unmonitored':st==='unknown'?'No reading':st==='stale'?'Stale':st==='asleep'?'PC asleep':st==='stopped'?'Stopped':st?'Online':'Unreachable';
  return {id:'s-'+s.id,kind:'service',service:s,state:st,stateLabel:stLabel};
 });
 const cmdWeb=cmdQuery?[{id:'w-search',kind:'web',query:cmdSearch.trim()}]:[];
 const cmdAll=[...cmdPages,...cmdActions,...cmdServices,...cmdWeb];
 const activeCmdIdx=cmdAll.length?Math.max(0,Math.min(cmdIndex,cmdAll.length-1)):0;
 const runCmdItem=item=>{
  if(!item)return;
  if(item.kind==='page'){closeCommand();navigate(item.view,null,{tab:item.tab})}
  else if(item.kind==='action'){closeCommand();item.run()}
  else if(item.kind==='service'){if(item.service.url)window.open(item.service.url,'_blank','noopener');else if(item.service.ip)copy(item.service.ip);closeCommand()}
  else if(item.kind==='web'){window.open(webSearchUrl(item.query),'_blank','noopener');closeCommand()}
 };
 return <div className={`m3-app m3-app--${win}${win==='large'&&!railPref?' m3-app--rail-collapsed':''} app`}><a href="#main" className="skip">Skip to content</a>{shell}{modalDrawer}
 {/* --pull: pull is >0 only while actively dragging (live ramp); the instant it resets to 0 on release, hold at 72
    through refreshing/pullHold AND the gap before the leave effect runs. Deriving this from refreshing/pullHold/
    pullLeaving instead (as before) left one render where all three are false but pullShown still is: --pull fell to
    0, opacity snapped to 0 with no transition (only .is-leaving has one), and the later fade had nothing left to
    animate from. That gap's width depends on render timing, which is why the vanish was inconsistent. */}
 {win==='compact'&&pullShown&&<div className={'m3-pull'+(refreshing||pullHold?' is-refreshing':'')+(pullLeaving?' is-leaving':'')} style={{'--pull':pull||72}} aria-hidden="true"><LoadingIndicator contained label="Refreshing"/></div>}
 <main id="main" tabIndex={-1} className="m3-app__main"><div className="m3-app__content">{topBar}<PageHeader large title={view==='fleet'?(tab==='updates'?'Updates':'Hosts'):view==='overview'?'Overview':navigation.find(n=>n[0]===view)?.[1]} subtitle={pageSub}/>
 {!fresh&&<div className="notice warning"><Icon name="clock" size={18}/><span>{error?'Connection interrupted. Showing the last received readings.':'Waiting for fresh telemetry. Values may be out of date.'}</span></div>}
 <SectionBoundary key={view}>{pageLoading?<PageSkeleton view={view}/>:<>{view==='overview'&&<>
 {/* 1. Health: compact status strip (~80 px) when calm; expands into full attention card when something needs attention or telemetry is stale. */}
 <section className={'ov-hero'+(isCalm?' ov-hero--calm':'')+(!fresh?' ov-hero--stale':hard?' ov-hero--attention':bkPending||bkUnknown?' ov-hero--checking':'')} aria-labelledby="ov-health">
  {isCalm?<>
   <div className="ov-hero__head"><span className="ov-hero__glyph"><Icon name={bkPending?'schedule':bkUnknown?'help':'check_circle'} filled size={24}/></span>
    <div className="ov-hero__calm-text"><h2 id="ov-health" className="ov-hero__title">{calm}</h2>
     <p className="ov-hero__sub">{calmSupport}</p>
     {issues.length>0&&<div className="status-line ok" role="status">{issues.map((i,k)=><button key={k} className="issue-chip soft" onClick={i.go}>{i.label}<Icon name="arrow" size={14}/></button>)}</div>}
    </div></div>
   <div className="ov-strip__stats">
    <button className="summary-stat summary-link" onClick={()=>navigate('services')} aria-label={`Services ${online} of ${known.length}, ${calmServicesCtx}`}><small className="ov-strip__label">Services</small><strong>{online}<em>/{known.length}</em></strong><span className="ov-strip__context">{calmServicesCtx}</span></button>
    <button className="summary-stat summary-link" onClick={()=>navigate('network')} aria-label={`Devices ${calmDevices?num(data.netalertx.connected):'no reading'}, ${calmDevicesCtx}`}><small className="ov-strip__label">Devices</small><strong>{calmDevices?num(data.netalertx.connected):'—'}</strong><span className="ov-strip__context">{calmDevicesCtx}</span></button>
    <button className="summary-stat summary-link" onClick={()=>navigate('network')} aria-label={`DNS ${dnsLabel}, ${calmDnsCtx}`}><small className="ov-strip__label">DNS</small><strong>{dnsLabel}</strong><span className="ov-strip__context">{calmDnsCtx}</span></button>
    <button className="summary-stat summary-link" onClick={()=>navigate('ops','ops-logs',{tab:'logs'})} aria-label={`Logs 24h ${calmLogsFresh?num(alerts):'no reading'}, ${calmLogsCtx}`}><small className="ov-strip__label">Logs 24h</small><strong>{calmLogsFresh?num(alerts):'—'}</strong><span className="ov-strip__context">{calmLogsCtx}</span></button>
   </div>
  </>:<>
   <div className="ov-hero__head"><span className="ov-hero__glyph"><Icon name={!fresh?'schedule':'warning'} filled size={32}/></span>
    <div><p className="ov-hero__eyebrow">Homelab health</p><h2 id="ov-health" className="ov-hero__title">{!fresh?(lastRead?`Last reading ${lastRead}`:'Waiting for data'):`${hard} ${hard===1?'thing needs':'things need'} attention`}</h2>
    {fresh&&<p className="ov-hero__sub">{`${online} of ${known.length} monitored services reachable`}{dnsFresh?` · DNS ${dnsLabel.toLowerCase()}`:''}</p>}</div></div>
   {issues.length>0&&<div className={'status-line '+(issues.filter(i=>!i.soft).length?'warn':'ok')} role="status">{issues.flatMap((i,k)=>[<button key={k} className={'issue-chip'+(i.soft?' soft':'')} onClick={i.go}>{i.label}<Icon name="arrow" size={14}/></button>,i.clear&&<button key={k+'c'} className="issue-chip issue-chip--clear" onClick={i.clear} aria-label={`Clear ${i.label}`}><Icon name="close" size={14}/>Clear</button>])}</div>}
   <div className="summary-grid"><button className="summary-stat summary-link" onClick={()=>navigate('services')}><span className="summary-icon mint"><Icon name="grid"/></span><div><small>Services reachable</small><strong>{fresh?<CountUp value={online}/>:'—'}<em>/ {fresh?known.length:'—'}</em></strong><p>{fresh?`${catalog.length-known.length} without a direct monitor`:'Waiting for readings'}</p></div></button><button className="summary-stat summary-link" onClick={()=>navigate('network')}><span className="summary-icon blue"><Icon name="network"/></span><div><small>Devices connected</small><strong>{sourceFresh(data.netalertx)&&valid(data.netalertx.connected)?<CountUp value={data.netalertx.connected}/>:'—'}<em>/ {num(sourceFresh(data.netalertx)?data.netalertx.total:null)}</em></strong><p>Tracked on your local network</p></div></button><button className="summary-stat summary-link" onClick={()=>navigate('network')}><span className="summary-icon violet"><Icon name="shield"/></span><div><small>DNS protection</small><strong className="text-value">{dnsLabel}</strong><p>{num(dnsFresh?dns.blocked:null)} queries blocked</p></div></button><button className="summary-stat summary-link" onClick={()=>navigate('ops','ops-logs',{tab:'logs'})}><span className="summary-icon amber"><Icon name="bell"/></span><div><small>Log events · 24h</small><strong>{sourceFresh(sys)?num(alerts):'—'}</strong><p>{num(sourceFresh(sys)?sys.errors_24h:null)} errors · {num(sourceFresh(sys)?sys.warnings_24h:null)} warnings</p></div></button></div>
  </>}
 </section>
 {/* 2. Quick actions: the controls used most, straight under the health summary (they sat below six pinned cards on phones). */}
 <div className="ov-actions" role="group" aria-labelledby="ov-actions-h"><h3 id="ov-actions-h" className="ov-actions__title">Quick actions</h3><div className="quick-actions"><PcPowerControl pc={pcSignal??storage?.ai?.desktop} ask={setDialog} notify={notify} compact/><div className="quick-actions__grid"><button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!dnsFresh||typeof dns.blocking!=='boolean'} onClick={openDnsDialog}><Icon name="shield" size={16}/>{dns.blocking===false?'Resume DNS':'Pause DNS (5 min)'}</button>{snoozeButton}<button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!aiQueue||(!pcOnline&&!aiPaused)} onClick={openAIPauseDialog} aria-label={aiPaused?'Resume Local AI':'Pause AI'}><Icon name={aiPaused?'play_arrow':'pause'} size={16}/>{aiPaused?'Resume AI':'Pause AI'}</button><button className="m3-btn m3-btn--tonal m3-state secondary-button" onClick={checkUpdates}><Icon name="refresh" size={16}/>Check updates</button></div></div></div>
 {/* 3. Activity: one line per area; full telemetry lives on its own page. */}
 <section className="ov-activity" aria-labelledby="ov-activity"><div className="section-heading"><div><h2 id="ov-activity">Activity</h2></div></div>
  {storageError&&<div className="notice warning">Storage metrics are unavailable. The collector will retry.</div>}
  <ul className="m3-list ov-rows">{(()=>{const hs=storage?.network?.hosts||[],live=hs.filter(h=>h.online&&h.sampled_at&&Date.now()/1000-h.sampled_at<30),mb=v=>v>=1e9?`${num(v/1e9,2)} Gbps`:`${num(v/1e6,v<1e7?1:0)} Mbps`;
   const tx=live.reduce((n,h)=>n+(Number(h.tx_bps)||0),0),rx=live.reduce((n,h)=>n+(Number(h.rx_bps)||0),0);
   const ds=['array','cache','scratch'].map(getDisk).filter(d=>valid(d.used_pct)),fullest=ds.reduce((m,d)=>!m||d.used_pct>m.used_pct?d:m,null);
   const diskShort=d=>{const n=String(d.name||'Disk').replace('Unraid ','').replace('Proxmox ','');return n[0].toUpperCase()+n.slice(1)};
   const hostsOk=[['Proxmox',p],['Unraid',u]].filter(([,h])=>sourceFresh(h||{}));
   const jf=data.media?.jellyfin,jfStreams=sourceFresh(jf||{})&&valid(jf.active_streams)?Number(jf.active_streams):null;
   const sabLocal=data.media?.sabnzbd;
   const gpuHolder=aiQueue?.holder?(queueClients[aiQueue.holder.client]||aiQueue.holder.client||'a session'):null;
   const mediaAi=[jfStreams===null?'Media not reporting':(jfStreams?`${jfStreams} active ${jfStreams===1?'stream':'streams'}`:'Nothing streaming'),sabLocal&&sourceFresh(sabLocal)&&Number(sabLocal.queue)>0?`${num(sabLocal.queue)} queued in SABnzbd`:null,gpuHolder?`GPU: ${gpuHolder}`:(aiQueue?'GPU free':null)].filter(Boolean).join(' · ');
   return <>
    <ListItem icon="network" headline="Network" supporting={live.length?<><strong className="ov-num">{live.length} of {hs.length}</strong> hosts live · ↑ <strong className="ov-num">{mb(tx)}</strong> · ↓ <strong className="ov-num">{mb(rx)}</strong></>:'Waiting for a reading'} trailing={live.length?<>Live<Icon name="arrow_forward" size={20}/></>:<Icon name="arrow_forward" size={20}/>} onClick={()=>navigate('network')}/>
    <ListItem icon="disk" headline="Storage" supporting={ds.length?<>{ds.map((d,i)=><React.Fragment key={d.id}>{i?' · ':''}{diskShort(d)} <strong className="ov-num">{num(d.used_pct,0)}%</strong></React.Fragment>)}{fullest&&<LinearProgress value={fullest.used_pct} label={`${fullest.name} used`}/>}</>:(storage||storageError?'Capacity not reported':<Skeleton w="55%" h={14}/>)} trailing={fullest&&fullest.used_pct>=85?<>{diskShort(fullest)} nearly full<Icon name="arrow_forward" size={20}/></>:<Icon name="arrow_forward" size={20}/>} onClick={()=>navigate('storage')}/>
    <ListItem icon="server" headline="Hosts" supporting={hostsOk.length?hostsOk.map(([n,h])=><span className="ov-host" key={n}>{n} CPU <strong className="ov-num">{num(h.cpu,0)}%</strong> · RAM <strong className="ov-num">{num(h.ram_pct,0)}%</strong></span>):'No fresh reading'} trailing={<Icon name="arrow_forward" size={20}/>} onClick={()=>navigate('fleet')}/>
    <ListItem icon="play" headline="Media & AI" supporting={mediaAi} trailing={jfStreams?<>Live<Icon name="arrow_forward" size={20}/></>:<Icon name="arrow_forward" size={20}/>} onClick={()=>navigate('media')}/>
    {(()=>{const line=iptvOverviewLine(iptv);if(!line)return null;return <ListItem icon={line.icon} headline="IPTV recorder" supporting={line.text} trailing={<Icon name="arrow_forward" size={20}/>} onClick={()=>navigate('media')}/>})()}
   </>})()}
  </ul>
 </section>
 {/* 4. Favorites (two thirds) beside backup status (one third). Nightly log review lives on Operations -> Logs & review only. */}
 <div className="ov-columns">
  <section className="ov-favorites"><div className="section-heading"><div><h2 tabIndex={-1}>Pinned services <span className="count">{favorites.length}</span></h2></div><button className="m3-btn m3-btn--text m3-state text-button" onClick={()=>navigate('services')}>All services <Icon name="arrow" size={16}/></button></div>{favorites.length?grid(catalog.filter(s=>favorites.includes(s.id))):<div className="empty">No pinned services. Use the stars in All services.</div>}</section>
  <aside className="ov-side" aria-label="Backups"><BackupSummary activity={storage?.activity} cb={fleet?.cloud_backup} failed={fleetError} onOpen={()=>navigate('ops','ops-backups',{tab:'backups'})}/></aside>
 </div>
 {/* 5. Ask AI: optional entry point, last so a long answer never pushes the controls and activity down. */}
 <AskQwen gpu={storage?.gpu} ai={storage?.ai} slim/>
 </>}
 {view==='ai'&&<><PageTabs label="Local AI sections" tabs={aiTabs} active={tab||'chat'} onSelect={t=>navigate('ai',null,{tab:t})}/>
  {(tab||'chat')==='chat'&&<><LocalAI ai={storage?.ai} gpu={storage?.gpu} live={aiLive} liveErr={aiLiveErr} queue={aiQueue} queueErr={aiQueueErr} power={power} ask={setDialog} notify={notify} refreshQueue={()=>aiQueueGet.current?.()}/><AiTelemetryCard t={storage?.ai_telemetry}/></>}
  {tab==='gpus'&&<><PcGpuPanel live={aiLive} history={storage?.pc_gpu} ranges={ranges}/><GpuPanel gpu={storage?.gpu} ranges={ranges}/></>}
  {tab==='history'&&<AiHistoryPanel history={storage?.ai_history}/>}
  {tab==='monitor'&&<><EngineMonitorPanel m={emon}/><SearchRouterCard sr={data.search_router} notify={notify}/></>}

 </>}
 {storageError&&['storage','media','ai','network','overview'].includes(view)&&view!=='overview'&&<div className="notice warning" role="alert">Disk and network readings are unavailable right now. Retrying every 10 seconds.</div>}
 {fleetError&&!fleet&&['fleet','ops'].includes(view)&&!(view==='fleet'&&tab==='updates')&&<div className="notice warning" role="alert">Host and backup status is unavailable right now. Retrying every minute.</div>}
 {view==='storage'&&<><DiskSummary disks={['scratch','array','cache','parity'].map(getDisk)} scrutiny={data.scrutiny} onPick={(id,el)=>morph(()=>{setCompare(false);setDiskPick(id)},el,'.storage-grid .storage-card',()=>document.querySelector('.storage-grid')?.scrollIntoView({behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'}))}/><div className="section-heading"><h2>History</h2></div><p className="source-note">Download speeds and scratch-disk activity are on <button className="text-button inline" onClick={()=>navigate('media')}>Media & downloads</button>.</p><div className="storage-toolbar">{ranges}<Segmented compact label="Disks shown" value={compare?'compare':'one'} onChange={v=>setCompare(v==='compare')} options={[['one','One disk'],['compare','Compare']]}/><Segmented compact label="Chart content" value={capacity?'capacity':'throughput'} onChange={v=>setCapacity(v==='capacity')} options={[['throughput','Throughput'],['capacity','Capacity used']]}/></div>{!compare&&<div className="disk-pick"><Segmented compact label="Disk" value={diskPick} onChange={setDiskPick} options={[['scratch','Scratch'],['array','Array'],['cache','Cache'],['parity','Parity']]}/></div>}<div className={'storage-grid'+(compare?' two-grid':' is-single')}>{(compare?['scratch','array','cache','parity']:[diskPick]).map(id=><StorageCard key={id} disk={getDisk(id)} drive={driveFor(getDisk(id))} capacity={capacity}/>)}</div><details className="m3-disclosure"><summary><Icon name="info" size={20}/><span>Metric details</span><Icon name="down" size={20} className="m3-disclosure__chevron"/></summary><div className="m3-disclosure__body"><p>~10s samples · 24h retention · longer ranges averaged. Physical disk I/O; parity separate. Busy, latency and queue use kernel counters. SMB transfer speed is not measured separately. {storage?.history_since?`History starts ${new Date(storage.history_since*1000).toLocaleString()}.`:"Waiting for samples."}</p></div></details><Temperatures temps={storage?.temps} range={storageWindow}/><div className="section-heading"><h2>Drive health</h2><a className="m3-btn m3-btn--text m3-state text-button" href={serviceUrl('scrutiny')||'https://scrutiny.lan'} target="_blank" rel="noreferrer">Open Scrutiny <Icon name="external" size={15}/></a></div><SourceNote source={data.scrutiny}/>{fleet?.smart&&<p className="source-note">Unraid self-tests run automatically at 5:10 AM: extended every {fleet.smart.extended_every_days} days on array disks, short every {fleet.smart.short_every_days} days on the cache SSD, never on Sundays or during a parity check.</p>}<div className="drive-list">{(data.scrutiny?.drives||[]).map((d,i)=><div className="drive-row" key={d.name+i}><Icon name="disk"/><div><strong>{d.model}</strong><p>{d.name}{/\d\s*[GT]B\b/i.test(d.model||'')?'':` · ${d.cap}`} · {num(d.hours)} power-on hours</p><SmartDetail s={(fleet?.smart?.disks||[]).find(x=>x.device===d.name)}/></div><span className="mono">{num(sourceFresh(data.scrutiny)?d.temp:null)}°C</span><Badge state={sourceFresh(data.scrutiny)?d.healthy:null} label={!sourceFresh(data.scrutiny)?'Unknown':d.healthy===true?'SMART OK':d.healthy===false?'Check SMART':'Unknown'}/></div>)}<C200DriveRows c200={fleet?.c200} observedAt={fleet?.observed_at}/></div></>}
 {view==='network'&&<><div className="two-grid net-status"><article className="m3-card m3-card--outlined panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="wifi"/></span><div><h3>Internet connection</h3><p>Latest Speedtest Tracker result</p></div></div><SourceBadge source={speed} onlineLabel="Online"/></header><div className="wan-speeds"><div><small><Icon name="down" size={15}/>Download</small><strong>{num(speed.dl/1000,2)}<em>Gbps</em></strong></div><div><small><Icon name="up" size={15}/>Upload</small><strong>{num(speed.ul)}<em>Mbps</em></strong></div></div><div className="host-footer"><span>{num(speed.ping,1)} ms latency · {speed.server||'—'}{testedLabel(speed.tested_at)}</span><span className="speed-links"><a href={serviceUrl('openspeedtest')||'https://lanspeed.lan'} target="_blank" rel="noreferrer">LAN test <Icon name="external" size={13}/></a><a href={serviceUrl('speedtest')||'https://speedtest.lan'} target="_blank" rel="noreferrer">History <Icon name="external" size={13}/></a></span></div><SourceNote source={speed}/><div className="wan-ip-row"><button className="copy-ip" onClick={()=>{if(!data.wan?.ip)return;wanShown?copy(data.wan.ip):setWanShown(true)}} aria-label={wanShown?`Copy WAN address ${data.wan.ip}`:'Reveal the WAN address'}><span>WAN <span className="mono">{!data.wan?.ip?'—':wanShown?data.wan.ip:maskWan(data.wan.ip)}</span></span><Icon name={wanShown?'copy':'visibility'} size={14}/></button>{wanShown&&data.wan?.ip&&<button type="button" className="m3-btn m3-btn--text m3-state text-button wan-hide" onClick={()=>{setWanShown(false);requestAnimationFrame(()=>document.querySelector('.wan-ip-row .copy-ip')?.focus())}} aria-label="Hide WAN address">Hide</button>}</div></article><article className="m3-card m3-card--outlined panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="shield"/></span><div><h3>Pi-hole cluster</h3><p>VRRP VIP .8 · Primary + replica DNS filtering</p></div></div><Badge state={dnsFresh?dns.blocking:null} label={dnsLabel}/></header><div className="dns-stat"><strong>{num(dnsFresh?dns.pct:null,1)}<em>% blocked</em></strong><p>{num(dnsFresh?dns.queries:null)} total queries · {num(dnsFresh?dns.domains:null)} domains</p></div><div className="dns-nodes"><span><i className={(data.services?.pihole_vip??(sourceFresh(dns.primary)||sourceFresh(dns.secondary)))?'tiny-dot':'tiny-dot unknown'}/>VIP .8</span><span><i className={sourceFresh(dns.primary)?'tiny-dot':'tiny-dot unknown'}/>Primary .11</span><span><i className={sourceFresh(dns.secondary)?'tiny-dot':'tiny-dot unknown'}/>Replica .10</span></div><button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!dnsFresh||typeof dns.blocking!=='boolean'} onClick={openDnsDialog}>{dns.blocking===false?'Resume DNS':'Pause DNS (5 min)'}</button></article></div><NetworkPanel network={storage?.network} ranges={ranges}/><div className="section-heading"><h2>Network map</h2><span className="mono muted">192.168.0.0/24</span></div><div className="network-map">{(data.ip_matrix||[]).map(h=><a href={h.url} key={h.ip} target="_blank" rel="noreferrer"><span className="ip-square">{h.octet}</span><div><strong>{h.name}</strong><small>{h.role}</small></div><i className={h.online?'tiny-dot':'tiny-dot unknown'}/></a>)}</div><QuickLaunch ids={['router','pihole11','netalertx']} data={dashboardData} onAll={()=>navigate('services')}/></>}
 {view==='media'&&<><MediaSummary data={data} activity={storage?.activity}/><NowPlaying jf={data.media?.jellyfin}/><IptvPanel iptv={iptv} error={iptvErr}/><DownloadsPanel notify={notify}/><ActivityPanel activity={storage?.activity} ranges={ranges}/><details className="m3-disclosure"><summary><Icon name="info" size={20}/><span>Playback setup</span><Icon name="down" size={20} className="m3-disclosure__chevron"/></summary><div className="m3-disclosure__body"><p>Jellyfin transcodes on the Intel Arc A310 (QSV): 5 simultaneous 4K HDR remux → 1080p streams in real time, limited by the data disk. Throttled transcoding, seek thumbnails refreshed Wednesdays at 10 AM, library scanned hourly, array disks never spin down.</p></div></details><QuickLaunch ids={['prowlarr','readarr','rdt']} data={dashboardData} onAll={()=>navigate('services')}/></>}
 {view==='services'&&serviceDirectory}
 {view==='ops'&&<><PageTabs label="Operations sections" tabs={opsTabs} active={tab||'backups'} onSelect={t=>navigate('ops',null,{tab:t})}/>
  {(tab||'backups')==='backups'&&<section id="ops-backups" className="infra-section" tabIndex={-1} aria-label="Backups"><RecoveryPanel activity={storage?.activity}><OffsiteCard cb={fleet?.cloud_backup} failed={fleetError}/></RecoveryPanel><RestoreDrill drill={storage?.activity?.recovery?.backup?.restore_drill}/><RecoveryReadiness cb={fleet?.cloud_backup} activity={storage?.activity} failed={fleetError}/><QuickLaunch ids={['pve','unraid','kuma']} data={dashboardData} onAll={()=>navigate('services')}/></section>}
  {tab==='energy'&&<section id="ops-energy" className="infra-section" tabIndex={-1} aria-label="Energy and cost"><EnergyPanel energy={storage?.energy}/></section>}
  {tab==='logs'&&<section id="ops-logs" className="infra-section" tabIndex={-1} aria-label="Logs and review"><div className="logs-24h m3-card m3-card--outlined panel"><div className="logs-24h__body"><strong>{sourceFresh(sys)?<>{num(sys.warnings_24h)} {Number(sys.warnings_24h)===1?'warning':'warnings'} · {num(sys.errors_24h)} {Number(sys.errors_24h)===1?'error':'errors'}</>:'Log source unavailable'}</strong><p>{sourceFresh(sys)?`${num(sys.hosts_reporting)} host${Number(sys.hosts_reporting)===1?'':'s'} reporting · past 24 hours · repeated entries included`:'Readings could not be confirmed.'}</p></div><div className="logs-24h__actions"><a className="m3-btn m3-btn--text m3-state text-button" href={serviceUrl('syslog')||'https://logs.lan'} target="_blank" rel="noreferrer">Open logs <Icon name="external" size={15}/></a><button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!sourceFresh(sys)} onClick={openClearLogsDialog}>Clear alerts</button></div></div><LogGroups source={sys}/><NightlyReview activity={storage?.activity}/></section>}
  {tab==='timeline'&&<section id="ops-timeline" className="infra-section" tabIndex={-1} aria-label="Timeline"><AgentsQueue/><Timeline/></section>}
 </>}
 {view==='fleet'&&<><PageTabs label="Hosts sections" tabs={fleetTabs} active={tab||'hosts'} onSelect={t=>navigate('fleet',null,{tab:t})}/>
  {(tab||'hosts')==='hosts'&&<><div className="host-grid"><HostCard name="Proxmox" ip="192.168.0.3" host={p} cpu={fleet?.cpu?.proxmox} cpuObservedAt={fleet?.observed_at}/><HostCard name="Unraid" ip="192.168.0.4" host={u} icon="layers" cpu={fleet?.cpu?.unraid} cpuObservedAt={fleet?.observed_at}/><PiCard pi={fleet?.pi} observedAt={fleet?.observed_at} cpu={fleet?.cpu?.orangepi} failed={fleetError}/><C200Card c200={fleet?.c200} observedAt={fleet?.observed_at} failed={fleetError}/></div><div className="section-heading"><h2>Compute fleet <span className="count">{filteredHosts.length} / {hostList.length}</span></h2><div className="fleet-controls"><div className="fleet-chips" role="group" aria-label="Filter hosts by platform">{[['all','All'],['proxmox','Proxmox'],['unraid','Unraid']].map(([v,l])=><button key={v} type="button" className={'m3-chip m3-state'+(hostPlat===v?' has-icon':'')} aria-pressed={hostPlat===v} onClick={()=>setHostPlat(v)}>{hostPlat===v&&<Icon name="check" size={18}/>}{l}</button>)}</div><label className="inline-search"><Icon name="search" size={16}/><input aria-label="Filter hosts and containers" placeholder="Filter containers & guests…" value={fleetSearch} onChange={ev=>setFleetSearch(ev.target.value)}/></label></div></div><div className="fleet-table" role="table" aria-label="Hosts and containers">{!filteredHosts.length&&<div className="empty"><h3>No matching hosts or containers</h3><button className="m3-btn m3-btn--tonal m3-state secondary-button" onClick={()=>{setFleetSearch('');setHostPlat('all');requestAnimationFrame(()=>document.querySelector('.fleet-controls input')?.focus())}}>Clear search</button></div>}<div className="fleet-row table-head" role="row">{[['name','NAME'],['platform','PLATFORM'],['cpu','CPU'],['memory','MEMORY'],['state','STATE']].map(([key,txt])=><button key={key} type="button" role="columnheader" aria-sort={hostSort.key===key?(hostSort.dir===1?'ascending':'descending'):'none'} className={'fleet-sort m3-state'+(hostSort.key===key?' is-active':'')} onClick={()=>sortHosts(key)}>{txt}{hostSort.key===key&&<Icon name={hostSort.dir===1?'up':'down'} size={15} className="fleet-sort__icon"/>}</button>)}</div>{filteredHosts.map(h=><div className="fleet-row" role="row" key={h.id}><span className="fleet-name" role="rowheader"><span className="icon-tile"><Icon name={h.kind==='Docker'?'layers':'server'} size={17}/></span><strong>{h.name}<small>{h.detail}</small></strong></span><span role="cell">{h.kind}</span><span role="cell" className="mono">{h.online==null?'—':`${num(h.cpu,1)}%`}</span><span role="cell" className="mono">{h.online==null?'—':`${num(h.ram)} MiB`}</span><span role="cell"><Badge state={h.online===false?null:h.online} label={h.online===true?'Running':h.online===false?'Stopped':'Unknown'}/></span></div>)}</div></>}
  {tab==='updates'&&<UpdatesPanel notify={notify} data={updData} refresh={updRefresh} pollError={updErr} staged={fleet?.staged}/>}
 </>}
 </>}</SectionBoundary>  <footer className="page-footer"><span>{fresh?'Updated':'Last sample'} {data.updated_at?new Date(data.updated_at*1000).toLocaleTimeString():'—'} <i className={fresh?'tiny-dot':'tiny-dot unknown'}/></span></footer>
 </div></main>
 {win==='compact'&&<nav className="m3-nav-bar" aria-label="Primary" aria-hidden={menu?'true':undefined}>{navigation.filter(n=>PRIMARY.slice(0,4).includes(n[0])).map(([id,label,icon])=><button key={id} type="button" className="m3-nav-bar__item nav-item" onClick={()=>navigate(id)} aria-current={view===id?'page':undefined} aria-label={navName(id,label)}><span className="m3-nav-indicator"><Icon name={icon} size={24}/></span><span className="m3-nav-label">{SHORT[id]}</span>{id==='services'&&<span className="m3-visually-hidden">All services</span>}</button>)}<button type="button" className="m3-nav-bar__item" aria-haspopup="dialog" aria-label="More" onClick={()=>{haptic('tap');setSheet(true);setMenu(true)}} aria-current={!PRIMARY.slice(0,4).includes(view)?'page':undefined}><span className="m3-nav-indicator"><BadgeHost count={updBadge}><Icon name="more_horiz" size={24}/></BadgeHost></span><span className="m3-nav-label">More</span></button></nav>}
 {(command||cmdClosing)&&<><div {...scrimProps({onClose:closeCommand,leaving:cmdClosing})}/><div className={'m3-search-view'+(cmdClosing?' is-closing':'')} {...shellProps({label:'Find a service'})} onAnimationEnd={ev=>{if(ev.target===ev.currentTarget&&cmdClosing){setCmdClosing(false);setCommand(false)}}} onKeyDown={ev=>{if(ev.key==='Tab'){const nodes=tabbables(ev.currentTarget);if(ev.shiftKey&&document.activeElement===nodes[0]){ev.preventDefault();nodes.at(-1)?.focus()}else if(!ev.shiftKey&&document.activeElement===nodes.at(-1)){ev.preventDefault();nodes[0]?.focus()}}}}><div className="m3-search-view__header"><IconButton icon="arrow_back" label="Close search" touch onClick={closeCommand}/><input className="m3-search-view__input" ref={cmdRef} role="combobox" aria-expanded="true" aria-controls="cmd-listbox" aria-autocomplete="list" aria-label="Search service names, IPs or the web" aria-activedescendant={cmdAll[activeCmdIdx]?'cmd-opt-'+cmdAll[activeCmdIdx].id:undefined} value={cmdSearch} onChange={ev=>setCmdSearch(ev.target.value)} onKeyDown={ev=>{if(ev.key==='ArrowDown'){ev.preventDefault();cmdPointerAtRef.current=performance.now();if(cmdAll.length){const next=(activeCmdIdx+1)%cmdAll.length;setCmdIndex(next);requestAnimationFrame(()=>document.getElementById('cmd-opt-'+cmdAll[next].id)?.scrollIntoView({block:'nearest'}))}}else if(ev.key==='ArrowUp'){ev.preventDefault();cmdPointerAtRef.current=performance.now();if(cmdAll.length){const next=(activeCmdIdx-1+cmdAll.length)%cmdAll.length;setCmdIndex(next);requestAnimationFrame(()=>document.getElementById('cmd-opt-'+cmdAll[next].id)?.scrollIntoView({block:'nearest'}))}}else if(ev.key==='Home'&&cmdAll.length){ev.preventDefault();cmdPointerAtRef.current=performance.now();setCmdIndex(0);requestAnimationFrame(()=>document.getElementById('cmd-opt-'+cmdAll[0].id)?.scrollIntoView({block:'nearest'}))}else if(ev.key==='End'&&cmdAll.length){ev.preventDefault();cmdPointerAtRef.current=performance.now();const last=cmdAll.length-1;setCmdIndex(last);requestAnimationFrame(()=>document.getElementById('cmd-opt-'+cmdAll[last].id)?.scrollIntoView({block:'nearest'}))}else if(ev.key==='Enter'){ev.preventDefault();runCmdItem(cmdAll[activeCmdIdx])}}} placeholder="Search pages, actions, services or the web"/>{cmdSearch&&<IconButton icon="close" label="Clear search text" touch onClick={()=>{setCmdSearch('');cmdRef.current?.focus()}}/>}</div><p className="m3-visually-hidden" role="status" aria-live="polite">{cmdSearch?`${cmdPages.length+cmdActions.length+cmdServices.length} ${cmdPages.length+cmdActions.length+cmdServices.length===1?'result':'results'}`:''}</p><div id="cmd-listbox" className="m3-search-view__scroll" role="listbox" aria-label="Search results">{!(cmdPages.length||cmdActions.length||cmdServices.length)&&<div className="m3-search-view__empty"><p>No pages, actions or services match “{cmdSearch}”. Press Enter to search the web.</p><Button variant="text" icon="close" onClick={()=>{setCmdSearch('');cmdRef.current?.focus()}}>Clear search</Button></div>}
 {cmdPages.length>0&&<div className="command-group"><p className="command-group__title" role="presentation">Pages & sections</p><ul className="m3-list command-pages" role="presentation">{cmdPages.map(item=>{const idx=cmdAll.indexOf(item);return <li key={item.id} role="option" id={'cmd-opt-'+item.id} aria-selected={idx===activeCmdIdx}><button type="button" className={'m3-list-item m3-list-item--two-line m3-state'+(idx===activeCmdIdx?' is-active':'')} onPointerMove={()=>{if(performance.now()-cmdPointerAtRef.current>250)setCmdIndex(idx)}} onClick={()=>runCmdItem(item)}><span className="m3-accent-icon"><Icon name={item.icon}/></span><span className="m3-list-item__body"><span className="m3-list-item__headline">{item.label}</span><span className="m3-list-item__supporting">{item.sub}</span></span><Icon name="arrow" size={18}/></button></li>})}</ul></div>}
 {cmdActions.length>0&&<div className="command-group"><p className="command-group__title" role="presentation">Quick actions</p><ul className="m3-list command-actions" role="presentation">{cmdActions.map(item=>{const idx=cmdAll.indexOf(item);return <li key={item.id} role="option" id={'cmd-opt-'+item.id} aria-selected={idx===activeCmdIdx}><button type="button" className={'m3-list-item m3-list-item--two-line m3-state'+(idx===activeCmdIdx?' is-active':'')} onPointerMove={()=>{if(performance.now()-cmdPointerAtRef.current>250)setCmdIndex(idx)}} onClick={()=>runCmdItem(item)}><span className="m3-accent-icon"><Icon name={item.icon}/></span><span className="m3-list-item__body"><span className="m3-list-item__headline">{item.label}</span><span className="m3-list-item__supporting">{item.sub}</span></span><Icon name="bolt" size={18}/></button></li>})}</ul></div>}
 {cmdServices.length>0&&<div className="command-group"><p className="command-group__title" role="presentation">{cmdQuery?'Services':'Pinned services'}</p><ul className="m3-list command-results" role="presentation">{cmdServices.map(item=>{const s=item.service,st=item.state,idx=cmdAll.indexOf(item);return <li key={item.id} role="option" id={'cmd-opt-'+item.id} aria-selected={idx===activeCmdIdx}>{s.url?<a className={'m3-list-item m3-list-item--two-line m3-state'+(idx===activeCmdIdx?' is-active':'')} href={s.url} target="_blank" rel="noreferrer" onPointerMove={()=>{if(performance.now()-cmdPointerAtRef.current>250)setCmdIndex(idx)}} onClick={closeCommand} data-accent={s.accent}><span className="m3-accent-icon command-service-icon"><Icon name={s.icon}/><i className={'service-dot '+(st===true?'online':st===false?'offline':'unknown')+(st==='stale'?' stale':'')} role="img" aria-label={item.stateLabel} title={item.stateLabel}/></span><span className="m3-list-item__body"><span className="m3-list-item__headline">{s.name}{st!==true&&<span className="command-service-state"> · {item.stateLabel}</span>}</span><span className="m3-list-item__supporting">{s.ip}</span></span><Icon name="external" size={20}/></a>:<button type="button" className={'m3-list-item m3-list-item--two-line m3-state'+(idx===activeCmdIdx?' is-active':'')} onPointerMove={()=>{if(performance.now()-cmdPointerAtRef.current>250)setCmdIndex(idx)}} onClick={()=>runCmdItem(item)} data-accent={s.accent}><span className="m3-accent-icon command-service-icon"><Icon name={s.icon}/><i className={'service-dot '+(st===true?'online':st===false?'offline':'unknown')+(st==='stale'?' stale':'')} role="img" aria-label={item.stateLabel} title={item.stateLabel}/></span><span className="m3-list-item__body"><span className="m3-list-item__headline">{s.name}{st!==true&&<span className="command-service-state"> · {item.stateLabel}</span>}</span><span className="m3-list-item__supporting">{s.ip} · copy address</span></span><Icon name="copy" size={18}/></button>}</li>})}</ul></div>}
 {cmdWeb.length>0&&<ul className="m3-list command-web" role="presentation">{cmdWeb.map(item=>{const idx=cmdAll.indexOf(item);return <li key={item.id} role="option" id={'cmd-opt-'+item.id} aria-selected={idx===activeCmdIdx}><a className={'m3-list-item m3-list-item--two-line m3-state'+(idx===activeCmdIdx?' is-active':'')} href={webSearchUrl(item.query)} target="_blank" rel="noreferrer" onPointerMove={()=>{if(performance.now()-cmdPointerAtRef.current>250)setCmdIndex(idx)}} onClick={closeCommand} data-accent="cyan"><span className="m3-accent-icon"><Icon name="search"/></span><span className="m3-list-item__body"><span className="m3-list-item__headline">Search the web for “{item.query}”</span><span className="m3-list-item__supporting">SearXNG · search.lan</span></span><Icon name="external" size={20}/></a></li>})}</ul>}
 </div><div className="m3-search-view__footer" aria-hidden="true"><span>↑↓ Navigate</span><span>↵ Open</span><span>Esc Close</span></div></div></>}
 {dialog&&<ConfirmDialog dialog={dialog} busy={busy} close={()=>!busy&&setDialog(null)} confirm={action}/>}
 {palette&&<ColourDialog pref={seedPref} wall={wallSeed} onPick={v=>{haptic('tick');setSeedPref(v)}} close={()=>setPalette(false)}/>}
 <div className="m3-snackbar-region" role="status" aria-live="polite">{toast&&<Snackbar>{toast}</Snackbar>}</div>
 </div>
}
// Jellyfin sessions from telemetry (sanitized server-side). Posters come through the dashboard, never with the token.
function iptvLocalTime(value){
 if(value==null||value==='')return '';
 const d=typeof value==='number'?new Date(value*1000):new Date(value);
 if(Number.isNaN(d.getTime()))return '';
 return d.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
}
function iptvLocalDateTime(value){
 if(value==null||value==='')return '';
 const d=typeof value==='number'?new Date(value*1000):new Date(value);
 if(Number.isNaN(d.getTime()))return '';
 const now=new Date(),sameDay=d.toDateString()===now.toDateString();
 return sameDay?d.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):d.toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
}
function iptvFormatBytes(bytes){
 if(!valid(bytes)||bytes<0)return '—';
 if(bytes>=1024**4)return `${(bytes/1024**4).toFixed(1)} TiB`;
 if(bytes>=1024**3)return `${(bytes/1024**3).toFixed(0)} GiB`;
 return `${(bytes/1024**2).toFixed(0)} MiB`;
}
function iptvOverviewLine(iptv,nowMs=Date.now()){
 const r=iptv?.recorder;
 if(!r||r.online!==true)return null;
 const now=Array.isArray(r.recording_now)?r.recording_now:[];
 const cutoff=nowMs-24*60*60*1000;
 const recentFailed=(Array.isArray(r.failed)?r.failed:[]).filter(item=>{
  const ts=Date.parse(item.end||item.start||'');
  return !Number.isNaN(ts)&&ts>=cutoff&&ts<=nowMs+5*60*1000;
 });
 if(!now.length&&!recentFailed.length)return null;
 const parts=[];
 if(now.length===1){
  const ends=iptvLocalTime(now[0].end);
  const label=now[0].status==='finishing'?'Finishing':'Recording';
  parts.push(`${label} ${now[0].title}${ends?` (ends ${ends})`:''}`);
 }else if(now.length>1){
  const soonest=now.map(x=>x.end).filter(Boolean).sort()[0];
  const ends=iptvLocalTime(soonest);
  parts.push(`Recording ${now.length} shows${ends?` (next ends ${ends})`:''}`);
 }
 if(recentFailed.length>0){
  parts.push(`${recentFailed.length} failed`);
 }
 return {text:parts.join(' · '),icon:recentFailed.length&&!now.length?'error':'play'};
}
function IptvRecorderCard({rec,error}){
 const online=rec?.online;
 const now=Array.isArray(rec?.recording_now)?rec.recording_now:[];
 const upcoming=Array.isArray(rec?.upcoming)?rec.upcoming:[];
 const recent=Array.isArray(rec?.recent)?rec.recent:[];
 const failed=Array.isArray(rec?.failed)?rec.failed:[];
 const badgeState=error||online===false?false:online===true?(now.length?'warn':true):null;
 const badgeLabel=error||online===false?'Offline':online===true?(now.length?'Recording':'Online'):'Checking';
 return <article className="m3-card m3-card--outlined panel iptv-card" data-testid="iptv-recorder-card">
  <header className="panel-header">
   <div className="panel-title">
    <span className="icon-tile"><Icon name="play"/></span>
    <div><h3>IPTV Recorder</h3><p className="mono">{online===true&&rec.version?`v${rec.version} · 192.168.0.13:8791`:'192.168.0.13:8791'}</p></div>
   </div>
   <Badge state={badgeState} label={badgeLabel}/>
  </header>
  {online===false||error?<p className="iptv-empty">Recorder is offline or unreachable.</p>
  :online===null?<p className="iptv-empty">Checking recorder status…</p>
  :<>
   <div className="iptv-stats">
    <div><small>Streams</small><strong>{valid(rec.connections_used)?rec.connections_used:0}{valid(rec.max_connections)?` / ${rec.max_connections}`:''}</strong></div>
    <div><small>Free disk</small><strong className={rec.low_disk?'is-warn':''}>{iptvFormatBytes(rec.disk_free_bytes)}</strong></div>
    <div><small>Scheduled</small><strong>{valid(rec.scheduled_count)?rec.scheduled_count:upcoming.length}{rec.repeat_count>0?` (${rec.repeat_count} rpt)`:''}</strong></div>
   </div>
   {now.length>0&&<div className="iptv-section">
    <h4>Recording now</h4>
    <ul className="iptv-list">{now.map((item,i)=><li key={item.id??i} className="is-live"><span className="iptv-title">{item.title}</span><span className="iptv-meta">{item.status==='finishing'?'Finishing':item.end?`Ends ${iptvLocalTime(item.end)}`:'In progress'}</span></li>)}</ul>
   </div>}
   {failed.length>0&&<div className="iptv-section">
    <h4>Failed</h4>
    <ul className="iptv-list">{failed.map((item,i)=><li key={item.id??i} className="is-failed"><span className="iptv-title">{item.title}</span><span className="iptv-meta">{item.status==='interrupted'?'Interrupted':item.status==='missed'?'Missed':'Failed'}{item.end||item.start?` · ${iptvLocalDateTime(item.end||item.start)}`:''}</span></li>)}</ul>
   </div>}
   <div className="iptv-section">
    <h4>Up next</h4>
    {upcoming.length?<ul className="iptv-list">{upcoming.map((item,i)=><li key={item.id??i}><span className="iptv-title">{item.title}</span><span className="iptv-meta">{item.start?iptvLocalDateTime(item.start):''}{item.end?`–${iptvLocalTime(item.end)}`:''}</span></li>)}</ul>
    :<p className="iptv-empty">Nothing scheduled.</p>}
   </div>
   <div className="iptv-section">
    <h4>Latest finished</h4>
    {recent.length?<ul className="iptv-list">{recent.map((item,i)=><li key={item.id??i}><span className="iptv-title">{item.title}</span><span className="iptv-meta">{item.status==='finishing'?'Finishing':item.end?iptvLocalDateTime(item.end):''}</span></li>)}</ul>
    :<p className="iptv-empty">No finished recordings yet.</p>}
   </div>
  </>}
 </article>;
}
function IptvAppCard({app,gpu,error}){
 const avail=Boolean(app?.available);
 const apk=app?.apk;
 const commit=app?.commit;
 const plan=app?.plan;
 const pipWorking=app?.pip_working;
 const gpuWorking=gpu?.available===true&&gpu?.working===true;
 const modelState=pipWorking===true?'working':pipWorking===false?'idle':gpu?.available?(gpuWorking?'gpu_busy':'idle'):'unknown';
 const badgeState=error?false:modelState==='working'?'warn':avail||gpu?.available?true:null;
 const badgeLabel=error?'Unavailable':modelState==='working'?'Working':modelState==='idle'?'Idle':modelState==='gpu_busy'?'GPU busy':'Pending';
 return <article className="m3-card m3-card--outlined panel iptv-card" data-testid="iptv-app-card">
  <header className="panel-header">
   <div className="panel-title">
    <span className="icon-tile"><Icon name="terminal"/></span>
    <div><h3>IPTV App</h3><p className="mono">{commit?.branch?`branch ${commit.branch}`:'iptv-android'}</p></div>
   </div>
   <Badge state={badgeState} label={badgeLabel}/>
  </header>
  {!avail?<div className="iptv-section">
   <p className="iptv-empty">App build probe not connected yet.</p>
   {gpu?.available&&<dl className="iptv-kv"><div><dt>Local GPU</dt><dd>{gpuWorking?'Busy':'Idle'}</dd></div></dl>}
  </div>:<dl className="iptv-kv">
   <div><dt>Latest APK</dt><dd>{apk?<><strong>v{apk.version}</strong>{valid(apk.version_code)?` (vc${apk.version_code})`:''}{apk.built_at?<span className="iptv-sub">{iptvLocalDateTime(apk.built_at)}</span>:null}</>:'None found'}</dd></div>
   {plan?.step&&<div><dt>Plan step</dt><dd><strong>{plan.step}</strong>{plan.item?<span className="iptv-sub">{plan.item}</span>:null}</dd></div>}
   <div><dt>Last commit</dt><dd>{commit?<><span className="mono iptv-sha">{commit.sha}</span> {commit.subject}{commit.at?<span className="iptv-sub">{iptvLocalDateTime(commit.at)}</span>:null}</>:'Unavailable'}</dd></div>
   <div><dt>Local model</dt><dd>{pipWorking===true?(Array.isArray(app?.active_sessions)&&app.active_sessions.length?app.active_sessions.map((s,i)=><span key={i} className={i?'iptv-sub':''}>{s.title}{s.model?` (${s.model})`:''}</span>):'Working on IPTV'):pipWorking===false?'Idle':gpu?.available?(gpuWorking?'GPU busy (session unknown)':'GPU idle'):'Unknown'}{gpu?.available&&pipWorking!==null?<span className="iptv-sub">{gpuWorking?'GPU busy':'GPU idle'}</span>:null}</dd></div>
  </dl>}
 </article>;
}
function IptvPanel({iptv,error}){
 return <section className="iptv-panel" aria-labelledby="iptv-h">
  <div className="section-heading"><h2 id="iptv-h">IPTV</h2></div>
  <div className="iptv-grid">
   <IptvRecorderCard rec={iptv?.recorder} error={error}/>
   <IptvAppCard app={iptv?.app} gpu={iptv?.gpu} error={error}/>
  </div>
 </section>;
}

function NowPlaying({jf}){
 const list=sourceFresh(jf||{})&&Array.isArray(jf.now_playing)?jf.now_playing:[];
 if(!list.length)return null;
 const left=s=>{const m=Math.round(s/60);return m>=60?`${Math.floor(m/60)} h${m%60?` ${m%60} min`:''} left`:`${m} min left`};
 return <section className="now-playing" aria-labelledby="np-h"><div className="section-heading"><h2 id="np-h">Now playing <span className="count">{list.length}</span></h2></div>
  <div className="np-list">{list.map((n,i)=>{const ep=n.series?`S${n.season??'?'}E${n.episode??'?'}`:null;const transcoding=n.method==='Transcode';
   return <article className="m3-card m3-card--outlined panel np-card" key={i}>
    {n.poster?<img className="np-poster" src={`/api/media/poster/${n.poster}`} alt="" loading="lazy" onError={e=>{e.currentTarget.style.visibility='hidden'}}/>:<span className="np-poster np-poster--empty"><Icon name="play" size={28}/></span>}
    <div className="np-body"><strong className="np-title">{n.series||n.title}</strong>
     <small>{n.series?`${ep} · ${n.title}`:n.year||''}</small>
     <small>{[n.user,n.device].filter(Boolean).join(' on ')}</small>
     <div className="np-chips"><Chip compact tone={transcoding?'info':'success'} icon={transcoding?'refresh':'check'}>{transcoding?`Transcoding${n.height?` · ${n.height}p`:''}`:n.method==='DirectStream'?'Direct stream':'Direct play'}</Chip>{n.paused&&<Chip compact tone="neutral" icon="schedule">Paused</Chip>}</div>
     {transcoding&&n.reasons?.length>0&&<small className="np-reason">{n.reasons.map(r=>r.replace(/([a-z])([A-Z])/g,'$1 $2').toLowerCase()).join(', ')}</small>}
     {valid(n.progress)&&<><LinearProgress value={n.progress*100} label={`${n.title} progress`}/><small>{n.runtime_s?left(n.runtime_s*(1-n.progress)):`${Math.round(n.progress*100)}%`}</small></>}</div>
   </article>})}</div></section>}

// Material You colour choices. The wallpaper seed comes from the Android app's bridge (system_accent1_500, Android 12+).
const COLOUR_PRESETS=[['pine','Pine',PINE],['#1d5c8a','Ocean','#1d5c8a'],['#3f4fa8','Indigo','#3f4fa8'],['#6b4ca3','Violet','#6b4ca3'],['#9c3d5a','Rose','#9c3d5a'],
 ['#a04a2a','Ember','#a04a2a'],['#8a6a1a','Amber','#8a6a1a'],['#4f6b3a','Sage','#4f6b3a'],['#4a5560','Slate','#4a5560']];
// Android 14+: the exact Material You roles other apps use, light and dark ({light:{primary:'#…',…},dark:{…}}).
function readSystemColors(){try{const v=window.AndroidBridge?.getSystemColors?.();const d=v?JSON.parse(v):null;return d&&d.light&&d.dark?d:null}catch{return null}}
function readWallpaperSeed(){try{const v=window.AndroidBridge?.getWallpaperSeed?.();return /^#[0-9a-f]{6}$/i.test(v||'')?v:null}catch{return null}}
function resolveSeed(pref,wall){if(pref==='auto')return wall;if(pref==='pine')return null;return /^#[0-9a-f]{6}$/i.test(pref||'')?pref:null}
function ColourDialog({pref,wall,onPick,close}){
 const active=pref==='auto'&&!wall?'pine':pref,custom=/^#[0-9a-f]{6}$/i.test(pref)&&!COLOUR_PRESETS.some(p=>p[0]===pref);
 const opts=[...(wall?[['auto','Wallpaper',wall,'wallpaper']]:[]),...COLOUR_PRESETS];
 return <Dialog headline="Colours" icon="palette" labelId="colour-title" onClose={close} actions={<Button variant="text" onClick={close}>Done</Button>}>
  <p className="source-note" style={{margin:'0 0 16px'}}>{wall?'Wallpaper matches your phone, like other Material You apps.':'The whole dashboard is generated from the colour you pick.'} Saved on this device.</p>
  <div className="colour-grid" role="radiogroup" aria-label="Colour">{opts.map(([id,label,hex,icon],i)=>{const selIdx=Math.max(0,opts.findIndex(([x])=>x===active));
   const onKey=ev=>{const k=ev.key,n=k==='ArrowRight'||k==='ArrowDown'?(i+1)%opts.length:k==='ArrowLeft'||k==='ArrowUp'?(i-1+opts.length)%opts.length:k==='Home'?0:k==='End'?opts.length-1:-1;
    if(n<0)return;ev.preventDefault();onPick(opts[n][0]);ev.currentTarget.parentElement?.querySelectorAll('[role="radio"]')[n]?.focus()};
   return <button key={id} type="button" role="radio" aria-checked={active===id} tabIndex={i===selIdx?0:-1} onKeyDown={onKey} className={'colour-swatch m3-state'+(active===id?' is-selected':'')} onClick={()=>onPick(id)}>
    <span className="colour-swatch__dot" style={{background:hex}}>{active===id?<Icon name="check" size={20}/>:icon?<Icon name={icon} size={18}/>:null}</span><span>{label}</span></button>})}
   <label className={'colour-swatch m3-state'+(custom?' is-selected':'')}><span className="colour-swatch__dot" style={{background:custom?pref:'conic-gradient(#e57373,#ffd54f,#81c784,#4fc3f7,#9575cd,#e57373)'}}>{custom?<Icon name="check" size={20}/>:<Icon name="colorize" size={18}/>}</span><span>Custom</span>
    <input type="color" className="colour-swatch__input" value={custom?pref:PINE} onChange={e=>onPick(e.target.value)} aria-label="Pick a custom colour"/></label></div>
 </Dialog>}

// Manual downloads: one field that searches Prowlarr's indexers, or adds a pasted magnet straight to RdtClient.
// Grabs and magnets land in the 'prowlarr' category, the same folder Prowlarr's own Search page uses.
const bytes=v=>!valid(v)?'—':v>=1e12?`${num(v/1e12,2)} TB`:v>=1e9?`${num(v/1e9,1)} GB`:`${num(v/1e6,0)} MB`;
const ago=t=>{const d=(Date.now()-Date.parse(t))/864e5;return !Number.isFinite(d)?'':d<1?'today':d<60?`${Math.floor(d)}d ago`:d<730?`${Math.floor(d/30)}mo ago`:`${Math.floor(d/365)}y ago`};
// Standing in line: the queue is the state file's order, so the panel can count the place out.
const ORD=['','1st','2nd','3rd','4th','5th'],ordN=n=>(ORD[n]||n+'th')+' in line';
const dlState=t=>t.error||/error|missing/i.test(t.state||'')?['Error',false]:t.progress>=1||/UP$|^uploading$/.test(t.state||'')?['Done',true]:t.stage==='debrid'?[/^meta/.test(t.state||'')?'Finding peers':'At debrid',null]:t.stage==='unpacking'?['Unpacking',null]:t.stage==='local'?['Downloading',null]:t.stage==='finishing'?['Finishing',null]:/^meta/.test(t.state||'')?['Fetching info',null]:/^queued|^paused|^stopped/.test(t.state||'')?['Queued',null]:['Downloading',null];
// The download worker on the n100 reports these states for debrid downloads.
const sentence=s=>{s=String(s||'').trim();if(!s)return s;s=s[0].toUpperCase()+s.slice(1);return /[.!?…]$/.test(s)?s:s+'.'};
// A failure says what happened: aria2c stopping mid-file, aria2c never getting going, or the service's / worker's own
// reason (a torrent that died at Real-Debrid or TorBox, a link refused before anything was fetched).
const dlProblem=d=>{const e=String(d.error||''),code=(e.match(/aria2c exited with code (\d+)/)||[])[1],got=d.bytes>0;
 if(d.state==='failed'||d.state==='interrupted'){
  if(code)return `${got?'Stopped partway':'Did not start'} (aria2c code ${code}).${d.can_retry?'':got?' Paste the same link to resume.':' Paste the link again to try.'}`;
  if(e)return sentence(e);
  return `Stopped partway.${d.can_retry?'':' Paste the same link to resume.'}`}
 if(d.state==='missing')return 'The file is no longer on the share.';
 // a torrent Real-Debrid would not finish is now at TorBox: that is a move, not a failure
 if(d.state==='preparing'&&d.prep?.provider==='TorBox'&&/^Real-Debrid: /.test(e))return `Moved from Real-Debrid (${e.slice(13).replace(/[.\s]+$/,'')}).`;
 return sentence(e)};
const DL_STATE={preparing:['At debrid',null],queued:['Waiting',null],downloading:['Downloading',null],finished:['Downloaded',null],present:['On disk',null],failed:['Failed',false],missing:['Missing',false],stopped:['Stopped',false],interrupted:['Interrupted',false],unknown:['Unknown',null]};
// aria2c reports time left as 1h2m3s; say it the way a person would.
const etaText=s=>{s=String(s||'');const m=s.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/);if(!s||!m)return s?`about ${s} left`:'';const mins=(+(m[1]||0))*60+(+(m[2]||0))+((+(m[3]||0))>=30?1:0);return mins<1?'under a minute left':mins<60?`about ${mins} min left`:`about ${Math.floor(mins/60)} h ${mins%60} min left`};
// Release names are dot-soup. Pull out what people choose by (title, year or episode, quality) and keep the raw name
// as the tooltip. Returns null when the name has no recognisable marker, and the raw name is shown as before.
const REL_CUT=/[\s._(\[]((?:19|20)\d{2}|S\d{1,2}(?:E\d{1,3})?|\d{3,4}p|4k|uhd)(?=$|[\s._)\]])/i;
function release(name){const raw=String(name||''),m=raw.match(REL_CUT);if(!m||m.index<2)return null;
 const head=raw.slice(0,m.index).replace(/[._]+/g,' ').replace(/\s+/g,' ').trim();if(!head)return null;
 const year=(raw.match(/[\s._(\[]((?:19|20)\d{2})(?=$|[\s._)\]])/)||[])[1],ep=raw.match(/(?:^|[\s._])S(\d{1,2})(?:E(\d{1,3}))?(?=$|[\s._])/i),u=raw.toUpperCase(),has=re=>re.test(u),tags=[];
 if(has(/2160P|\b4K\b|\bUHD\b/))tags.push('4K');else{const r=u.match(/\b(1080|720|480)P\b/);if(r)tags.push(r[1]+'p')}
 if(has(/REMUX/))tags.push('Remux');else if(has(/BLU-?RAY|BDRIP|BRRIP/))tags.push('Blu-ray');else if(has(/WEB-?DL|WEBRIP|\bWEB\b/))tags.push('Web');else if(has(/HDTV/))tags.push('HDTV');
 if(has(/\bDV\b|DOLBY.?VISION|\bDOVI\b/))tags.push('DV');else if(has(/HDR/))tags.push('HDR');
 if(has(/HEVC|[XH].?265/))tags.push('HEVC');else if(has(/[XH].?264|\bAVC\b/))tags.push('H.264');else if(has(/\bAV1\b/))tags.push('AV1');
 if(has(/ATMOS/))tags.push('Atmos');if(has(/\bIMAX\b/))tags.push('IMAX');if(has(/EXTENDED|DIRECTOR/))tags.push('Extended');
 return {title:head+(ep?` · S${ep[1].padStart(2,'0')}${ep[2]?`E${ep[2].padStart(2,'0')}`:''}`:year?` (${year})`:''),tags}}
// What the hover card on a search result reads out of the name: release group (the text after the last '-', or the
// last word once the technical words are known), any trailing [uploader] tag, and source / video / audio / languages / edition.
const REL_TECH=/^(?:\d+|\d+p|4k|uhd|hdr\d*\+?|dv|dovi|sdr|hevc|avc|av1|vc-?1|[xh]\.?26[45]|10bit|8bit|remux|blu-?ray|bdrip|brrip|bd|web(?:-?dl|rip)?|hdtv|dvd\w*|dts(?:-?hd|-?x|-?es)?|hd|ma|hra|truehd|atmos|dd\+?|ddp\d*|e?ac-?3|aac\d*|flac|l?pcm|opus|mp3|imax|extended|directors?|cut|uncut|theatrical|remastered|criterion|repack\d*|proper|internal|hybrid|multi|dual|dubbed|subs?|eng|english|fre|fra|ger|deu|ita|spa|esp|cze|hun|pol|jpn|rus|kor|chi|por|nordic|mkv|mp4|avi|complete|open|matte|unrated|dl|rip|s\d+(?:e\d+)?)$/i;
const REL_PARTS=['remux','hevc','bluray','atmos','truehd','hdr10','x265','x264','h264','h265','dts-hd','web-dl','webrip','repack','proper','hybrid','extended','dolby','vision'];
function relDetails(name){let s=String(name||'').trim();const tag=[];
 s=s.replace(/(?:\s*\[([^\]]+)\])+\s*$/,m=>{m.replace(/\[([^\]]+)\]/g,(_,t)=>tag.push(t.trim()));return ''}).replace(/[\s.](?:mkv|mp4|avi)$/i,'').trim();
 // Some indexers cut names off (TorrentDownload at ~64 characters, Knaben with ' ...'): a trailing '-', an ellipsis, or a
 // last word that is only the start of a technical word ('REM' of REMUX) means the end is missing, so there is no group.
 const tail=(s.split(/[\s._-]+/).filter(Boolean).pop()||'').toLowerCase();
 const cut=/(?:-|\.{3}|…)\s*$/.test(s)||(tail.length>=2&&REL_PARTS.some(w=>w.length>tail.length&&w.startsWith(tail)));
 let group=null;const dash=s.match(/-([A-Za-z0-9][\w@]{1,24})$/);
 if(cut){}
 else if(dash&&!REL_TECH.test(dash[1]))group=dash[1];
 else if(!/-\s*\W*$/.test(s)){const last=s.split(/[\s._]+/).pop();if(last&&/[a-z]/i.test(last)&&!REL_TECH.test(last)&&s.search(/\b(?:(?:19|20)\d{2}|\d{3,4}p)\b/i)>=0&&s.lastIndexOf(last)>s.search(/\b(?:(?:19|20)\d{2}|\d{3,4}p)\b/i))group=last}
 const u=' '+s.toUpperCase().replace(/[._]/g,' ')+' ',has=re=>re.test(u),pick=list=>list.filter(([re])=>has(re)).map(([,l])=>l);
 const res=has(/2160P|\b4K\b|\bUHD\b/)?'2160p':(u.match(/\b(1080|720|480|576)P\b/)||[])[1]?.concat('p');
 const source=has(/REMUX/)?(has(/UHD|2160P/)&&has(/BLU-?RAY|BD/)?'UHD Blu-ray remux':'Blu-ray remux'):has(/BLU-?RAY|BDRIP|BRRIP/)?'Blu-ray encode':has(/WEB-?DL/)?'Web download':has(/WEBRIP/)?'Web rip':has(/\bWEB\b/)?'Web':has(/HDTV/)?'TV capture':has(/\bDVD/)?'DVD':null;
 const hdr=pick([[/\bDV\b|DOLBY.?VISION|\bDOVI\b/,'Dolby Vision'],[/HDR10\+|HDR10PLUS/,'HDR10+'],[/\bHDR(?:10)?\b(?!\+)/,'HDR10']]);
 const codec=has(/HEVC|[XH] ?265/)?'HEVC':has(/[XH] ?264|\bAVC\b/)?'H.264':has(/\bAV1\b/)?'AV1':has(/\bVC-?1\b/)?'VC-1':null;
 const bits=has(/10 ?BIT/)?'10-bit':null;
 const audio=has(/TRUE ?HD/)?'TrueHD':has(/DTS[- ]?X\b/)?'DTS:X':has(/DTS[- ]?HD[- ]?MA|DTS[- ]?MA/)?'DTS-HD MA':has(/DTS[- ]?HD[- ]?HRA/)?'DTS-HD HRA':has(/\bDTS\b/)?'DTS':has(/DDP|DD\+|E-?AC-?3/)?'Dolby Digital Plus':has(/\bDD\b|\bAC-?3\b/)?'Dolby Digital':has(/\bL?PCM\b/)?'PCM':has(/FLAC/)?'FLAC':has(/\bAAC/)?'AAC':has(/OPUS/)?'Opus':null;
 const ch=(u.match(/(?<!\d)([1-9]) ([01])(?!\d)/)||[]);const atmos=has(/ATMOS/);
 const edition=pick([[/EXTENDED/,'Extended'],[/DIRECTOR'?S?/,"Director's cut"],[/THEATRICAL/,'Theatrical'],[/UNRATED|UNCUT/,'Unrated'],[/\bIMAX\b/,'IMAX'],[/REMASTERED/,'Remastered'],[/CRITERION/,'Criterion'],[/OPEN MATTE/,'Open matte'],[/HYBRID/,'Hybrid'],[/REPACK|PROPER/,'Repack']]);
 const LANG={ENG:'English',FRE:'French',FRA:'French',GER:'German',DEU:'German',ITA:'Italian',SPA:'Spanish',ESP:'Spanish',CZE:'Czech',HUN:'Hungarian',POL:'Polish',JPN:'Japanese',RUS:'Russian',KOR:'Korean',CHI:'Chinese',POR:'Portuguese',NORDIC:'Nordic'};
 const langs=[...new Set((u.match(/\b(ENG|FRE|FRA|GER|DEU|ITA|SPA|ESP|CZE|HUN|POL|JPN|RUS|KOR|CHI|POR|NORDIC)\b/g)||[]).map(k=>LANG[k]))];if(has(/\bMULTI\b/))langs.push('Multi');if(has(/\bDUAL\b/))langs.push('Dual audio');
 return {cut,group,tag,source,video:[res,hdr.join(' + '),codec,bits].filter(Boolean).join(' · ')||null,audio:audio?[audio,ch[1]?`${ch[1]}.${ch[2]}`:null,atmos&&audio!=='Atmos'?'Atmos':null].filter(Boolean).join(' '):(atmos?'Atmos':null),languages:langs.join(', ')||null,edition:edition.join(', ')||null}}
// The same release usually comes from several indexers with the same size (The Pirate Bay's differs by a few MB); when
// one of them cut the name off, take the longest sibling whose name starts with the cut one.
// Opens the release card above its title when there is not room for it below (rows near the bottom of the screen).
const relPlace=e=>{const el=e.currentTarget,r=el.getBoundingClientRect();el.classList.toggle('dl-rel--up',innerHeight-r.bottom<300&&r.top>300)};
const relKey=t=>String(t||'').toLowerCase().replace(/(?:\s*(?:\.{3}|…))+\s*$/,'').replace(/[^a-z0-9]+/g,' ').trim();
function relFull(r,list){const k=relKey(r.title);let best=null,bk='';if(!(r.size>0)||k.length<8)return null;
 for(const o of list){if(o===r||!(o.size>0)||Math.abs(o.size-r.size)>r.size*0.002)continue;const ok=relKey(o.title);if(ok.length>k.length&&ok.startsWith(k)&&ok.length>bk.length){best=o;bk=ok}}
 return best}
const sharePath=d=>String(d||'').replace(/^\/mnt\/unraid\/?/,'').split('/').filter(Boolean).join(' / ');
// Last RdtClient list, kept across visits so the Media page doesn't flash a placeholder each time.
const showSeasonKey=(name,season)=>{const base=(release(name)?.title||String(name||'')).replace(/\s*·\s*S\d{1,2}E?\d{0,3}$/,'');return base.toLowerCase()+'|S'+String(season).padStart(2,'0')};
const showSeasonBase=name=>(release(name)?.title||String(name||'')).replace(/\s*·\s*S\d{1,2}E?\d{0,3}$/,'');
function groupFinished(rows){
 const out=[],byKey=new Map();
 for(const r of rows){
  if(!r.key){out.push({single:r});continue}
  let g=byKey.get(r.key);
  if(!g){g=[];byKey.set(r.key,g);out.push({group:g})}
  g.push(r);
 }
 return out.map(slot=>{
  if(slot.single)return slot.single;
  const g=slot.group;
  if(g.length===1)return g[0];
  const all=g.every(r=>r.inlib);
  return {el:<details className="dl-row dl-row--recent dl-row--group" key={'grp'+g[0].key}><summary><div className="dl-row__text"><div className="dl-row__head"><strong>{g[0].title} · S{String(g[0].season).padStart(2,'0')}</strong><Badge state={all?true:null} label={`${g.length} episode${g.length===1?'':'s'} ${all?'in library':'done'}`}/></div></div><Icon name="down" size={20} className="dl-group__chevron"/></summary><div className="dl-row__children">{g.map(r=>r.el)}</div></details>};
 });
}
function DownloadsPanel({notify=()=>{}}){
 const [text,setText]=useState(''),[kind,setKind]=useState('torrent'),[results,setResults]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[sent,setSent]=useState({}),[shown,setShown]=useState(15),[debrid,setDebrid]=useState(null),[stopping,setStopping]=useState(null),[grabs,setGrabs]=useState(null),[srcErr,setSrcErr]=useState({sab:false,debrid:false}),[features,setFeatures]=useState([]),[plan,setPlan]=useState(null),[kindPick,setKindPick]=useState(null),[sortBy,setSortBy]=useState(()=>{try{const v=localStorage.getItem('dlSort');return ['size','popular','new'].includes(v)?v:'size'}catch{return 'size'}}),[only,setOnly]=useState(()=>{try{const v=JSON.parse(localStorage.getItem('dlOnly')||'[]');return Array.isArray(v)?v.filter(t=>typeof t==='string'):[]}catch{return []}});
 const isUrl=/^https?:\/\/\S+$/i.test(text.trim());
 const isMagnet=!isUrl&&/^magnet:\?/i.test(text.trim());
 const poll=useRef(null),seq=useRef(0),ctl=useRef(null);
 // Search grabs land in RdtClient (Prowlarr sends them there), so poll its list: without it a Debrid-tab
 // Get is a black hole - Real-Debrid accepts the torrent and can also refuse it ("Infringing file") with no way to see either.
 const gTimer=useRef(null),gRefresh=useRef(null);
 useEffect(()=>{let alive=true,inflight=false;async function get(){if(inflight)return;inflight=true;try{const r=await fetch('/api/downloads',{cache:'no-store',signal:AbortSignal.timeout(15000)});let d;try{d=await r.json()}catch{d=null}
   const rows=r.ok&&Array.isArray(d?.items)?d.items.filter(t=>t.category==='prowlarr'):null;if(alive){if(rows)setGrabs(rows);setSrcErr(s=>({...s,sab:!rows}))}schedule(rows?.some(t=>(t.progress??1)<1&&!t.error)?6000:20000)}
  catch{if(alive)setSrcErr(s=>({...s,sab:true}));schedule(20000)}finally{inflight=false}}
 // Paused while the tab is hidden (Spec C, Part D); the visibilitychange listener refreshes on return.
 function schedule(ms){clearTimeout(gTimer.current);if(alive&&!document.hidden)gTimer.current=setTimeout(get,ms)}
 const gVis=()=>{if(!document.hidden)gRefresh.current()};document.addEventListener('visibilitychange',gVis);
 gRefresh.current=get;get();return()=>{alive=false;clearTimeout(gTimer.current);document.removeEventListener('visibilitychange',gVis)}},[]);
 // Debrid downloads are tracked by the backend (not RdtClient). Poll their state, faster while one is running.
 const dTimer=useRef(null),dRefresh=useRef(null),dGot=useRef(0),shownBytes=useRef({});
 // Live progress: the worker is sampled every few seconds, so between samples the bar and numbers move on at the
 // measured speed (from when the sample was taken, on the server's clock), up to 15 s ahead and never backwards.
 const [clock,setClock]=useState(()=>Date.now());
 const anyLive=(debrid||[]).some(d=>d.state==='downloading');
 useEffect(()=>{if(!anyLive)return;const iv=setInterval(()=>{if(!document.hidden)setClock(Date.now())},500);return()=>clearInterval(iv)},[anyLive]);
 const liveBytes=d=>{const b=d.bytes||0;if(d.state!=='downloading'||!(d.speed>0)||!valid(d.sampled)||!valid(d.age)||!valid(d.started)){delete shownBytes.current[d.name];return b}
  const ahead=(d.started+d.age-d.sampled)+(clock-dGot.current)/1000,est=b+d.speed*Math.max(0,Math.min(15,ahead)),cap=d.total_bytes>0?d.total_bytes:Infinity;
  const v=Math.min(cap,Math.max(est,shownBytes.current[d.name]||0));shownBytes.current[d.name]=v;return v};
 const leftText=(d,b)=>{if(!(d.speed>0)||!(d.total_bytes>0))return d.eta?etaText(d.eta):null;const s=Math.max(0,(d.total_bytes-b)/d.speed);return etaText(`${Math.floor(s/3600)}h${Math.floor(s%3600/60)}m${Math.round(s%60)}s`)};
 useEffect(()=>{let alive=true,inflight=false;async function get(){if(inflight)return;inflight=true;try{const r=await fetch('/api/debrid',{cache:'no-store',signal:AbortSignal.timeout(15000)});let d;try{d=await r.json()}catch{d=null}
   const rows=r.ok&&Array.isArray(d?.downloads)?d.downloads:null;if(alive){if(rows){dGot.current=Date.now();setDebrid(rows)}setSrcErr(s=>({...s,debrid:!rows}))}if(alive&&Array.isArray(d?.features))setFeatures(d.features);schedule(rows?.some(x=>x.state==='downloading'||x.state==='preparing')?3000:15000)}
  catch{if(alive)setSrcErr(s=>({...s,debrid:true}));schedule(15000)}finally{inflight=false}}
 // Paused while the tab is hidden (Spec C, Part D); the visibilitychange listener refreshes on return.
 function schedule(ms){clearTimeout(dTimer.current);if(alive&&!document.hidden)dTimer.current=setTimeout(get,ms)}
 const dVis=()=>{if(!document.hidden)dRefresh.current()};document.addEventListener('visibilitychange',dVis);
 dRefresh.current=get;get();return()=>{alive=false;clearTimeout(dTimer.current);document.removeEventListener('visibilitychange',dVis)}},[]);
 // Each search cancels the one before it (switching Debrid/Usenet mid-search can't show the other kind's results) and
 // gives up after 45 s, so a hung indexer never locks the panel. Errors are worded for people, not raw browser text.
 async function search(k=kind){const q=text.trim();if(q.length<2)return;const id=++seq.current;ctl.current?.abort();const c=new AbortController();ctl.current=c;const t=setTimeout(()=>c.abort(),45000);
  setBusy(true);setError('');setShown(15);
  try{const r=await fetch('/api/downloads/search?'+new URLSearchParams({q,kind:k}),{cache:'no-store',signal:c.signal});let d;try{d=await r.json()}catch{throw Error(r.ok?'The search came back unreadable. Try again.':'The search service did not answer properly. Try again in a minute.')}
   if(!r.ok)throw Error(d?.error||'Search failed.');if(id===seq.current)setResults({q,kind:k,list:Array.isArray(d?.results)?d.results:[]})}
  catch(e){if(id!==seq.current)return;setError(c.signal.aborted?'The search took too long. Try again.':e instanceof TypeError?'Could not reach the dashboard.':e.message||'Search failed.');setResults(null)}
  finally{clearTimeout(t);if(id===seq.current)setBusy(false)}}
 async function addUrl(){setBusy(true);setError('');const d=await postAction('/api/action/download',{url:text.trim(),...(canPreview&&kindPick?{kind:kindPick}:{})}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));setBusy(false);
  if(d.ok){notify(`Downloading ${d.title} to ${d.kind==='movie'?'Movies':d.kind==='show'?d.title:'Downloads'}.`);setText('');setTimeout(()=>dRefresh.current?.(),1500)}else setError(d.error||'The download could not be started.')}
 async function grab(r){setSent(m=>({...m,[r.id]:'busy'}));const d=await postAction('/api/action/download',{result:r.id}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));
  setSent(m=>({...m,[r.id]:d.ok?'done':undefined}));if(d.ok){notify(results?.kind==='usenet'?'Sent to SABnzbd.':d.via==='debrid'?'Sent to debrid. It shows under Downloads.':'Sent to RdtClient.');setTimeout(()=>{gRefresh.current?.();dRefresh.current?.()},2500)}else notify(d.error||'Could not send it.')}
 // Stop asks the download worker on the n100 to end that job. The partial file stays, so the same link resumes it.
 async function stopDebrid(d){setStopping(d.name);const r=await postAction('/api/debrid',{stop:d.name}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));setStopping(null);
  if(r.ok){notify(`Stopped ${d.title}. The partial file is kept: paste the same link to resume.`);dRefresh.current?.()}else notify(sentence(r.error)||'The download worker did not confirm the stop.')}
 // Clear empties the finished list. It never touches the files on the share, nor the worker's job
 // records and logs on the n100, and the dashboard refuses while a download is still running.
 async function clearDebrid(){const r=await postAction('/api/debrid',{clear:true}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));
   if(r.ok){const n=r.cleared||0,k=r.kept||0;notify(!n?'Nothing to clear yet.':k?`Cleared ${n} download${n===1?'':'s'}. Kept ${k} still downloading or waiting for Jellyfin.`:`Cleared ${n} download${n===1?'':'s'}. The files stay on the share.`);dRefresh.current?.()}else notify(sentence(r.error)||'The list was not cleared.')}
 // The backend lists what it can do in /api/debrid 'features'. Nothing below is ever sent to a backend that does not
 // list it: an older backend would treat a preview request as a real download.
 const canPreview=features.includes('preview'),canDismiss=features.includes('dismiss'),canSpace=features.includes('space'),canCached=features.includes('cached');
 const canHistory=features.includes('history'),[hist,setHist]=useState(null),[histOpen,setHistOpen]=useState(false);
 // durShort: how long a download took, the way the History sheet repeats it back (5 min 33 s).
 const durShort=v=>!valid(v)?'':v<60?`${Math.round(v)} s`:v<3600?`${Math.floor(v/60)} min${v%60?` ${v%60} s`:''}`:`${Math.floor(v/3600)} h${Math.round((v%3600)/60)?` ${Math.round((v%3600)/60)} min`:''}`;
 const SPACE_WARN_BYTES=100*1024**3;   // the panel colours the room line amber under this; the backend keeps its own 50 GB reserve
 useEffect(()=>{setKindPick(null)},[text]);
 useEffect(()=>{setPlan(null);if(!isUrl||!canPreview)return;const u=text.trim();let alive=true;
  const t=setTimeout(async()=>{setPlan({loading:true});const d=await postAction('/api/action/download',{url:u,preview:true,...(kindPick?{kind:kindPick}:{})}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));
   if(alive)setPlan(d.ok&&d.preview===true?d:{error:d.error||'The link could not be checked.'})},500);
  return()=>{alive=false;clearTimeout(t)}},[text,kindPick,canPreview]);
 async function retryDebrid(d){setStopping(d.name);const r=await postAction('/api/debrid',{retry:d.name}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));setStopping(null);
  if(r.ok){notify(`Resuming ${d.title}.`);dRefresh.current?.()}else notify(sentence(r.error)||'The download could not be restarted.')}
 async function cancelPrep(d){setStopping(d.name);const r=await postAction('/api/debrid',{cancel:d.name}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));setStopping(null);
  if(r.ok){notify(`Cancelled ${d.title}.`);dRefresh.current?.()}else notify(sentence(r.error)||'It could not be cancelled.')}
 async function dismissGrab(t){const r=await postAction('/api/downloads',{dismiss:t.id}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));
  if(r.ok){notify('Removed from the list.');gRefresh.current?.()}else notify(sentence(r.error)||'It could not be removed.')}
 // The history rows format finished (epoch seconds) here; the ago/when helpers of the other panels are not in scope.
 const when=t=>valid(t)?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'';
 async function toggleHistory(){if(histOpen){setHistOpen(false);return}
  setHistOpen(true);
  if(hist===null){const r=await fetch('/api/debrid?history=1',{cache:'no-store',signal:AbortSignal.timeout(8000)}).catch(()=>null);
   let d=null;try{d=await r?.json()}catch{}
   setHist(r&&r.ok&&Array.isArray(d?.history)?d.history:false)}}
 async function addMagnet(){setBusy(true);setError('');const d=await postAction('/api/action/download',{magnet:text.trim()}).catch(()=>({ok:false,error:'Could not reach the dashboard.'}));setBusy(false);
  if(d.ok){notify('Sent to RdtClient. It shows under Downloads.');setText('');setTimeout(()=>{gRefresh.current?.();dRefresh.current?.()},2500)}else setError(d.error||'The download could not be started.')}
 function submit(e){e.preventDefault();if(busy)return;isUrl?addUrl():isMagnet?addMagnet():search()}
 const list=results?.list||[];
 // A start the backend says will not fit is disabled here, and says why: the panel never sends a
 // request it would only have to refuse (canSpace keeps an older backend, which knows nothing of it).
 const noRoom=canSpace&&!!plan&&!plan.error&&plan.fits===false;
 // Sorting and quality filters for the results. Both are remembered: the usual pick here is the largest file (a remux).
 const tagged=list.map(r=>{const from=relFull(r,list),name=from?from.title:r.title;return {r,from,name,rel:release(name),det:relDetails(name)}}),FILTERS=['4K','1080p','Remux','DV'];
 const offered=FILTERS.filter(t=>only.includes(t)||tagged.some(x=>x.rel?.tags.includes(t)));
 const pickSort=v=>{setSortBy(v);setShown(15);try{localStorage.setItem('dlSort',v)}catch{}};
 const RES=['4K','1080p','720p'],toggleOnly=t=>{const next=only.includes(t)?only.filter(x=>x!==t):[...only.filter(x=>!(RES.includes(t)&&RES.includes(x))),t];setOnly(next);setShown(15);try{localStorage.setItem('dlOnly',JSON.stringify(next))}catch{}};
 const sortKey=x=>sortBy==='size'?(x.r.size||0):sortBy==='popular'?(results?.kind==='usenet'?(x.r.grabs||0):(x.r.seeders||0)):(Date.parse(x.r.published)||0);
 // The suggested pick (Task 3) leads the list however it sorts otherwise; it is a hint from TorBox, so
// it only gets that place when the backend says it checked.
const view=tagged.filter(x=>only.every(t=>x.rel?.tags.includes(t))).sort((a,b)=>(canCached?((b.r?.suggested?1:0)-(a.r?.suggested?1:0)):0)||sortKey(b)-sortKey(a));
 return <section className="downloads-section" aria-labelledby="dl-h"><div className="section-heading dl-head"><h2 id="dl-h">Add a download</h2>{canHistory&&<Button type="button" variant="text" icon={histOpen?'close':'clock'} onClick={toggleHistory} aria-label="Open the download history" aria-expanded={histOpen}>History</Button>}</div>
  {srcErr.sab&&srcErr.debrid&&<p className="source-note warning" role="status">Both download sources are unreachable right now (indexer history and the debrid worker) — the lists below are stale. Both retry on their own.</p>}
  <article className="m3-card m3-card--outlined panel downloads-panel">
   <form className="dl-form" onSubmit={submit}><TextField icon={isUrl||isMagnet?'download':'search'} aria-label="Search indexers, or paste a download link" placeholder="Search, or paste a download link" value={text} onChange={e=>setText(e.target.value)} onClear={()=>{setText('');setResults(null);setError('')}} clearLabel="Clear" enterKeyHint={isUrl||isMagnet?'send':'search'} autoComplete="off" spellCheck="false"/>
    <div className="dl-controls">{!isUrl&&!isMagnet&&<Segmented label="Source" value={kind} onChange={k=>{setKind(k);if(results||busy)search(k)}} options={[['torrent','Debrid'],['usenet','Usenet']]}/>}
     <Button type="submit" variant="filled" icon={isUrl||isMagnet?'download':'search'} disabled={noRoom||(!isUrl&&!isMagnet&&text.trim().length<2)} aria-disabled={busy===true} onClick={ev=>{if(busy)ev.preventDefault()}}>{busy?(isUrl||isMagnet?'Sending…':'Searching…'):isUrl||isMagnet?(noRoom?'No room':'Add download'):'Search'}</Button></div></form>
   {isUrl&&plan&&!error&&<div className="dl-plan" aria-live="polite">{plan.loading?<span className="dl-plan__where">Checking the link…</span>:plan.error?<span className="dl-plan__where dl-plan__bad">{sentence(plan.error)}</span>:
    <><span className="dl-plan__where"><Icon name="folder" size={18}/><span>Saves to <strong>{sharePath(plan.dest)}</strong>{plan.kind==='show'&&plan.season!=null&&<> · S{String(plan.season).padStart(2,'0')}{plan.episode!=null&&<>E{String(plan.episode).padStart(2,'0')}</>}</>}<small>{plan.name}</small></span></span>
     {canSpace&&<span className={'dl-plan__space'+(noRoom?' dl-plan__no':valid(plan.free_after_bytes)&&plan.free_after_bytes<SPACE_WARN_BYTES?' dl-plan__warn':'')}>{valid(plan.size_bytes)?<>{bytes(plan.size_bytes)} · leaves {bytes(plan.free_after_bytes)} free</>:plan.free_bytes==null?<>No room reading yet</>:<>Size not known · {bytes(plan.free_bytes)} free</>}</span>}
     {noRoom&&<span className="dl-plan__where dl-plan__bad">{plan.space_note||'Not enough room on the share'}</span>}
     <Segmented label="Kind" value={plan.kind} onChange={k=>setKindPick(k)} options={[['movie','Film'],['show','Series'],['other','Other']]}/></>}</div>}
   {error&&<div className="notice warning" role="alert">{error}</div>}
   {busy&&!isUrl&&<IndeterminateProgress label="Searching indexers"/>}
   {results&&!isUrl&&<div className="dl-results" aria-live="polite"><h3 className="dl-subhead">{!list.length?`Nothing found for “${results.q}”`:view.length===list.length?`${list.length} results for “${results.q}”`:`${view.length} of ${list.length} results for “${results.q}”`}</h3>
    {list.length>1&&<div className="dl-filters"><MenuSelect value={sortBy} onChange={pickSort} aria-label="Sort results" options={[{value:'size',label:'Largest first'},{value:'popular',label:results.kind==='usenet'?'Most grabbed':'Most seeders'},{value:'new',label:'Newest'}]}/>
     {offered.map(t=>{const on=only.includes(t);return <button type="button" key={t} className={'m3-chip m3-state dl-filter'+(on?' has-icon':'')} aria-pressed={on} onClick={()=>toggleOnly(t)}>{on&&<Icon name="check" size={18}/>}{t}</button>})}</div>}
    {list.length>0&&!view.length&&<p className="dl-nomatch">None of these match the filters. <button type="button" className="m3-btn m3-btn--text m3-state text-button" onClick={()=>{setOnly([]);try{localStorage.setItem('dlOnly','[]')}catch{};requestAnimationFrame(()=>document.querySelector('.dl-filters button')?.focus())}}>Clear filters</button></p>}
    {view.slice(0,shown).map(({r,from,name,rel,det},ri)=>{const st=sent[r.id],cid=`dl-rel-${ri}`,rows=[['Group',det.group&&(det.group+(det.tag.length?` · tagged ${det.tag.join(', ')}`:''))],['Source',det.source],['Video',det.video],['Audio',det.audio],['Languages',det.languages],['Edition',det.edition],['Indexer',r.indexer]].filter(x=>x[1]);return <div className="dl-row dl-row--result" key={r.id}><div className="dl-row__text"><span className="dl-rel" tabIndex={0} aria-describedby={cid} onMouseEnter={relPlace} onFocus={relPlace} onKeyDown={e=>{if(e.key==='Escape'){e.stopPropagation();e.currentTarget.blur()}}}><strong>{rel?rel.title:r.title}</strong><span className="dl-rel__card" role="tooltip" id={cid}><span className="dl-rel__name">{det.cut&&!from?name.replace(/[\s.…-]+$/,'')+'…':name}</span>{from?<span className="dl-rel__note">{r.indexer} cut this name off; the full name is from {from.indexer} (same size).</span>:det.cut&&<span className="dl-rel__note">{r.indexer} cut this name off.</span>}{rows.length>0&&<dl className="dl-rel__facts">{rows.map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{v}</dd></React.Fragment>)}</dl>}</span></span>{rel&&rel.tags.length>0&&<span className="dl-tags">{rel.tags.map(t=><span className="dl-tag" key={t}>{t}</span>)}</span>}<small><span className="nowrap"><strong className="ov-num">{bytes(r.size)}</strong></span>{det.group&&<span className="nowrap dl-group">{det.group}</span>}{canSpace&&r.fits===false&&<span className="dl-room dl-room--no" title={r.space_note||''}>No room</span>}{canSpace&&r.fits!==false&&valid(r.free_after_bytes)&&r.free_after_bytes<SPACE_WARN_BYTES&&<span className="dl-room dl-room--warn" title={`After this one: ${bytes(r.free_after_bytes)} free on the share`}>{bytes(r.free_after_bytes)} left after</span>}{canCached&&r.cached===true&&<span className="dl-ready" title="Already at TorBox; usually instant.">Ready now</span>}{canCached&&r.suggested&&<span className="dl-pick" title="The pick: best quality and seeders of what is ready now.">Suggested</span>}{results.kind==='torrent'?<span className="nowrap"><strong className="ov-num">{num(r.seeders)}</strong> seeders</span>:valid(r.grabs)&&<span className="nowrap"><strong className="ov-num">{num(r.grabs)}</strong> grabs</span>}<span className="nowrap dl-indexer">{r.indexer}</span>{r.published&&<span className="nowrap">{ago(r.published)}</span>}</small></div>
     <Button variant={st==='done'?'text':'tonal'} icon={st==='done'?'check':'download'} disabled={!!st||(canSpace&&r.fits===false)} onClick={()=>grab(r)} aria-label={`${canSpace&&r.fits===false?'No room for ':`Download `}${r.title}`}><span className="dl-get-label">{st==='done'?'Sent':st==='busy'?'Sending…':canSpace&&r.fits===false?'No room':'Get'}</span></Button></div>})}
    {view.length>shown&&<button className="m3-btn m3-btn--text m3-state text-button" onClick={()=>setShown(n=>n+15)}>Show {Math.min(15,view.length-shown)} more</button>}</div>}
   {/* One list for everything on its way in: pasted links (the n100 worker) and search grabs (RdtClient). Running rows
       come first. The status badge sits on the title line, so on a phone the size, speed and time left fit on one line. */}
   {(()=>{const rows=[],line={};(debrid||[]).filter(d=>d.state==='queued').forEach((d,k)=>line[d.name]=k+1);
    (debrid||[]).forEach(d=>{const st=DL_STATE[d.state]||DL_STATE.unknown,inlib=d.done&&d.scanned,waiting=d.done&&!d.scanned&&!d.scan_error,prep=d.state==='preparing',ready=prep&&d.prep?.progress>=1,started=ready?Number(d.prep.started)||0:0,packTotal=ready?started+(Number(d.prep.files)||0):0,label=inlib?'In library':waiting?'Adding to library':ready?'Starting files':d.state==='queued'&&line[d.name]?`Waiting \u00b7 ${ordN(line[d.name])}`:st[0],tone=inlib?true:st[1],nowB=liveBytes(d),pct=ready?(packTotal>0?Math.round(started/packTotal*1000)/10:null):prep?(valid(d.prep?.progress)?Math.min(100,Math.floor(d.prep.progress*1000)/10):null):valid(d.total_bytes)&&d.total_bytes>0?Math.min(100,Math.round(nowB/d.total_bytes*1000)/10):null,live=d.state==='downloading',whole=d.state==='finished'||d.state==='present',parts=[prep&&d.season!=null?`Season ${d.season}`:d.kind==='show'&&d.season!=null?`S${String(d.season).padStart(2,'0')}${d.episode!=null?`E${String(d.episode).padStart(2,'0')}`:''}`:d.kind==='movie'?'Movie':d.kind==='show'?'Show':d.kind==='other'?'Other':null,ready?<>{d.prep?.provider||'Debrid'} ready · <strong className="ov-num">{num(started)}</strong> of {num(packTotal)} files started</>:prep&&pct!==null?<>{d.prep?.provider||'Debrid'} <strong className="ov-num">{pct}%</strong></>:null,prep&&!ready&&valid(d.prep?.seeds)?`${num(d.prep.seeds)} seeders`:null,prep&&!ready&&(d.prep?.files>1||d.files_cut>0)?`${num(d.prep.files)} files${d.files_cut>0?` (${num(d.files_cut)} more left out)`:''}`:null,prep?null:whole?(valid(d.total_bytes)&&d.total_bytes>0?bytes(d.total_bytes):(valid(d.bytes)&&d.bytes>0?bytes(d.bytes):null)):pct!==null?<><strong className="ov-num">{bytes(nowB)}</strong> of {bytes(d.total_bytes)}</>:null,live&&valid(d.speed)&&d.speed>0?<><strong className="ov-num">{rate(d.speed)}</strong> MB/s</>:null,live?leftText(d,nowB):null].filter(Boolean);
     rows.push({live:live||prep,key:whole&&d.kind==='show'&&d.season!=null?showSeasonKey(d.title,d.season):null,title:whole&&d.kind==='show'&&d.season!=null?showSeasonBase(d.title):null,season:whole&&d.kind==='show'&&d.season!=null?d.season:null,inlib:inlib?1:0,el:<div className="dl-row dl-row--recent" key={'d'+d.name}><div className="dl-row__text"><div className="dl-row__head"><strong>{d.title}</strong><Badge state={tone} label={label}/></div><div className="dl-row__meta"><small>{parts.map((x,k)=><span className="nowrap" key={k}>{x}</span>)}{d.scan_error&&<span>Jellyfin has not picked it up yet</span>}{d.error&&!d.scan_error&&<span title={d.error}>{dlProblem(d)}</span>}</small>{live&&<Button variant="text" disabled={stopping===d.name} onClick={()=>stopDebrid(d)} aria-label={`Stop downloading ${d.title}`}>{stopping===d.name?'Stopping…':'Stop'}</Button>}{prep&&features.includes('search')&&<Button variant="text" disabled={stopping===d.name} onClick={()=>cancelPrep(d)} aria-label={`Cancel ${d.title}`}>{stopping===d.name?'Cancelling…':'Cancel'}</Button>}{d.state==='queued'&&features.includes('queue')&&<Button variant="text" disabled={stopping===d.name} onClick={()=>cancelPrep(d)} aria-label={`Cancel ${d.title} before it starts`}>{stopping===d.name?'Cancelling…':'Cancel'}</Button>}{!live&&d.can_retry===true&&<Button variant="text" disabled={stopping===d.name} onClick={()=>retryDebrid(d)} aria-label={`Retry downloading ${d.title}`}>{stopping===d.name?'Starting…':'Retry'}</Button>}</div>{pct!==null&&(live||prep)&&<LinearProgress value={pct} label={`${d.title} progress`}/>}</div></div>})});
    (grabs||[]).forEach((t,i)=>{const [label,tone]=dlState(t),gm=tone===true?String(t.name||'').match(/(?:^|[\s._])S(\d{1,2})(?:E\d{1,3})?(?=$|[\s._])/i):null,gk=gm?showSeasonKey(t.name,+gm[1]):null,pct=Math.floor((t.progress||0)*1000)/10,live=tone===null&&label!=='Done',when=t.added_on?ago(new Date(t.added_on*1000).toISOString()):'';
     rows.push({live,key:gk,title:gk?showSeasonBase(t.name):null,season:gk?+gm[1]:null,inlib:tone===true?1:0,el:<div className="dl-row dl-row--recent" key={'g'+i}><div className="dl-row__text"><div className="dl-row__head"><strong title={t.name||undefined}>{t.name?(release(t.name)?.title||t.name):'Search result that did not start'}</strong><Badge state={tone} label={label}/></div><div className="dl-row__meta"><small>{t.size>0&&<span className="nowrap"><strong className="ov-num">{bytes(t.size)}</strong></span>}{live&&<span className="nowrap">{t.stage==='unpacking'?<>Unpacking…</>:<>{t.stage==='debrid'?'Debrid ':t.stage==='local'?'To disk ':t.stage==='finishing'?'Finishing ':''}<strong className="ov-num">{pct}%</strong>{t.dlspeed>0&&<> · {rate(t.dlspeed)} MB/s</>}{t.stage==='debrid'&&valid(t.seeders)&&<> · {num(t.seeders)} seeders</>}</>}</span>}{t.error&&<span>{sentence(t.error)}</span>}{!t.error&&t.status_text&&<span>{sentence(t.status_text)}</span>}{!t.name&&!t.error&&!t.status_text&&<span>It failed before it got a name{when?`, ${when}`:''}. Try another result.</span>}</small>{canDismiss&&tone===false&&t.id&&<Button variant="text" onClick={()=>dismissGrab(t)} aria-label={`Remove ${t.name||'this failed search result'} from the list`}>Dismiss</Button>}</div>{live&&label!=='Queued'&&(t.stage==='unpacking'?<IndeterminateProgress label={`${t.name||'grab'} unpacking`}/>:<LinearProgress value={pct} label={`${t.name||'grab'} progress`}/>)}</div></div>})});
    if(!rows.length)return null;rows.sort((x,y)=>y.live-x.live);const shown=groupFinished(rows);
    return <div className="dl-recent"><div className="dl-subhead-row"><h3 className="dl-subhead">Downloads</h3>{(debrid||[]).some(d=>d.state!=='downloading'&&d.state!=='preparing'&&d.state!=='queued'&&!(d.done&&!d.scanned))&&<Button variant="text" onClick={clearDebrid} aria-label="Clear finished downloads from this list">Clear</Button>}</div>{shown.map(r=>r.el)}</div>})()}
  {histOpen&&<div className="dl-history" aria-live="polite"><div className="dl-subhead-row"><h3 className="dl-subhead">History</h3></div>{hist===false&&<div className="dl-history__none">History is not available yet.</div>}{hist&&hist.length>0&&hist.map((h,k)=>{const parts=[h.title,h.files>1?`${h.files} files`:null,valid(h.size_bytes)?bytes(h.size_bytes):null,h.seconds?durShort(h.seconds):null,valid(h.avg_bps)?`${rate(h.avg_bps)} MB/s`:null,h.provider,when(h.finished)].filter(Boolean);return <div className={'dl-history__line'+(h.reason?' dl-history__bad':'')} key={'h'+k}><span>{parts.join(' \u00b7 ')}</span>{h.reason&&<span className="dl-history__why">{sentence(h.reason)}</span>}</div>})}{hist&&hist.length===0&&<div className="dl-history__none">Nothing has finished yet.</div>}</div>}
</article></section>}
// Last /api/updates answer, shared by the sidebar badge poll and the Updates page, so returning to the page shows the
// list at once and refreshes it quietly instead of flashing placeholders.
let lastUpdates=null;
// Reads the app-level /api/updates poll (Spec C, Part D): the nav badge, this page and the "run now" busy state
// all share one 3 s/20 s/60 s loop, so the badge updates right after a run instead of lagging up to 60 s.
function UpdatesPanel({notify=()=>{},data,refresh,pollError,staged}){
 const state=data??lastUpdates;
 const [error,setError]=useState(''),[confirm,setConfirm]=useState(false),[busy,setBusy]=useState(false),[retrying,setRetrying]=useState(false),[note,setNote]=useState('');
 const running=state?.job?.status==='running';
 async function retryPoll(){if(retrying||!refresh?.current)return;setRetrying(true);const ok=await refresh.current();setRetrying(false);if(ok===false)notify('Update service still unreachable.')}
 async function confirmUpdates(){const r=await __biometricGate('Install updates','Updates restart services on each guest and proceed one at a time.');if(!r.ok){setConfirm(false);notify(r.reason==='cancelled'?'Biometric check cancelled.':'Biometric check did not complete.');return}send('start')}
 async function send(action){setBusy(true);setNote('');try{const r=await fetch('/api/updates',{method:'POST',headers:{'Content-Type':'application/json','X-Dashboard-Action':'1'},body:JSON.stringify({action})});const d=await r.json();if(!r.ok||!d.ok){setNote(d.error||'The request was not accepted.');notify(d.error||'The request was not accepted.')}else notify(action==='check'?'Checking for updates.':'Update run started. Guests update one at a time.')}catch{setNote('Could not confirm the request. Check status before retrying.');notify('Could not confirm the request. Check status before retrying.')}finally{setBusy(false);setConfirm(false);setTimeout(()=>refresh?.current?.(),800)}}
 const items=state?.items||[],pending=items.filter(i=>i.state==='pending'),job=state?.job;
 const checkedAge=state?.checked_at?Date.now()/1000-state.checked_at:null;
 // Staged / not deployed (fleet.staged from the Proxmox probe): repo commits past the last recorded
 // deploy SHA, plus live homelab-update / homelab-alerts that differ from the repo. Hidden when 0,
 // when unavailable, and when everything matches — the pill must never sit there saying "0 staged".
 const stagedN=staged?.available?(staged.count||0)+(staged.drift||[]).length:0;
 const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'Never';
 const tone={done:true,current:true,failed:false,pending:'warn',outdated:'warn',queued:null,skipped:null,unknown:null,'not started':null};
 const label={done:'Updated',current:'Up to date',failed:'Failed',pending:'Update available',outdated:'Newer version',queued:'Queued',snapshot:'Snapshot',updating:'Updating',verifying:'Checking',checking:'Checking',skipped:'Skipped',unknown:'Unknown','not started':'Not started'};
 const jobText=!job?'No checks yet':job.status==='running'?(job.kind==='check'?'Checking for updates…':'Updating one guest at a time…'):job.status==='complete'?(job.kind==='check'?`Checked ${when(job.finished_at)}`:`Update run finished ${when(job.finished_at)}`):job.status==='refused'?job.error:`${job.kind==='check'?'Check':'Update run'} failed: ${job.error||'unknown error'}`;
 return <section className="updates-section">
  {stagedN>0&&<div className="notice staged-deploy" role="status"><Icon name="upload_file" size={18}/><span><strong>{stagedN} staged · not deployed</strong>{(staged.commits||[]).length>0&&<span className="staged-deploy__subjects"> — {staged.commits.slice(0,3).map(c=>c.subject).join('; ')}{(staged.count||0)>3?' …':''}</span>}{(staged.drift||[]).length>0&&<span className="staged-deploy__drift"> · live {staged.drift.join(' / ')} differ{(staged.drift||[]).length===1?'s':''} from repo</span>}</span></div>}
  {!state&&error&&<p className="source-note error">Update status is unknown until the update service answers. Checking runs again automatically every 20 seconds.</p>}
  {/* The poll itself failed (audit #2 B2): say so and give a retry, instead of showing a skeleton forever. */}
  {!state&&pollError&&!error&&<div className="notice warning" role="alert"><Icon name="sync_problem" size={18}/><span>Update status is unknown: the update service did not answer. It asks again automatically, or <button className="m3-btn m3-btn--text m3-state text-button" aria-disabled={retrying||undefined} onClick={retryPoll}>{retrying?'Checking…':'Try again'}</button> right now.</span></div>}
  <article className="m3-card m3-card--outlined panel updates-panel"><header className="panel-header"><div className="panel-title"><span className="icon-tile"><Icon name="refresh"/></span><div><div className="updates-title-line"><h3>Containers and Docker apps</h3><Chip compact tone={state?.checked_at?(pending.length?'warning':'success'):'neutral'} icon="refresh">{state?.checked_at?(pending.length?`${pending.length} pending`:'Up to date'):'Unknown'}</Chip></div><p role="status" aria-live="polite">{state?<>{jobText}{pending.length>0&&checkedAge>3600&&!running&&' · over an hour old, check again before updating'}</>:error||pollError?'Status unknown':<Skeleton w={150} h={14} className="m3-skeleton--inline"/>}</p></div></div>
   <div className="updates-actions"><button className="m3-btn m3-btn--tonal m3-state secondary-button" disabled={!state} aria-disabled={running||busy} onClick={()=>{if(running||busy)return;send('check')}}>Check for updates</button><button className="m3-btn m3-btn--filled m3-state primary-button" disabled={running||busy||!pending.length||checkedAge===null||checkedAge>3600} onClick={()=>setConfirm(true)}>Update {pending.length||''}</button></div></header>
   {error&&<div className="notice warning">{error}</div>}{note&&<div className="notice warning">{note}</div>}
   <p className="source-note">Each Proxmox container gets a snapshot first. Guests update one at a time, and the run stops at the first failure. Nothing reboots on its own. Runs wait while a backup, parity check, mover or Qwen is busy.</p>
   {(()=>{const row=i=><div className={'update-row '+i.state} key={i.id}><span className="fleet-name"><span className="icon-tile"><Icon name={i.kind==='Docker'?'layers':'server'} size={17}/></span><strong>{i.name}<small>{i.kind==='LXC'?`LXC ${i.vmid}`:i.kind==='Pi'?'Orange Pi · DNS replica':i.kind==='App'?'App version':i.kind==='Host'?'Proxmox host':'Unraid Docker'}</small></strong></span><span className="update-detail">{i.detail}{i.rollback&&<small>{i.rollback}</small>}{i.kind==='Docker'&&i.state==='unknown'&&/by hand/.test(i.detail||'')&&<a className="update-detail__link" href={`${serviceUrl('unraid')||'https://nas.lan'}/Docker`} target="_blank" rel="noreferrer">Open Unraid Docker <Icon name="external" size={14}/></a>}</span><Badge state={tone[i.state]??null} label={label[i.state]||i.state}/></div>;
    // Needs you first (pending, failed, in progress), then checking/unknown; up-to-date and skipped fold away.
    const groups=[['Needs attention',['pending','failed','queued','snapshot','updating','verifying'],true],['App & OS versions',['outdated'],false],['Checking or unknown',['checking','unknown','not started'],true],['Up to date',['current','done'],false],['Skipped',['skipped'],false]];
    const known=groups.flatMap(g=>g[1]);const other=items.filter(i=>!known.includes(i.state));
    return <div className="update-list">{groups.map(([title,states,open])=>{const list=items.filter(i=>states.includes(i.state)).concat(title==='Checking or unknown'?other:[]);if(!list.length)return null;
     return open?<div className="update-group" key={title}><h4 className="update-group__title">{title} <span className="count">{list.length}</span></h4>{list.map(row)}</div>
      :<details className="update-group" key={title}><summary className="update-group__title">{title} <span className="count">{list.length}</span><Icon name="down" size={20} className="ai-others__chevron"/></summary>{list.map(row)}</details>})}
    {!state&&!error&&!pollError?<div aria-busy="true" className="update-group"><h4 className="update-group__title"><Skeleton w={130} h={14}/></h4>{[0,1,2,3,4].map(i=><div className="update-row update-row--skeleton" key={i}><Skeleton h={36} radius={12}/></div>)}</div>:!items.length&&!pollError&&<div className="empty">Run a check to list what can be updated.</div>}</div>})()}
   {job?.log&&<footer className="host-footer"><span>Run log on Proxmox: {job.log}</span></footer>}</article>
  {confirm&&<ConfirmDialog dialog={{type:'updates',title:`Update ${pending.length} ${pending.length===1?'guest':'guests'}?`,text:`${pending.map(i=>i.name).join(', ')}. Services restart while they update.`,confirmLabel:`Update ${pending.length} ${pending.length===1?'guest':'guests'}`}} busy={busy} close={()=>setConfirm(false)} confirm={confirmUpdates}/>}</section>}
function ConfirmDialog({dialog,busy,close,confirm}){return <Dialog headline={dialog.title} icon={dialog.icon||(dialog.type==='dns'?'shield':'bell')} labelId="confirm-title" onClose={close} actions={<><Button variant="text" onClick={close} disabled={busy}>Cancel</Button>{dialog.choices?dialog.choices.map(c=><Button key={c.label} variant="text" onClick={()=>confirm(c)} disabled={busy}>{c.label}</Button>):<Button variant="text" onClick={()=>confirm()} disabled={busy}>{busy?'Working…':(dialog.confirmLabel||'Confirm')}</Button>}</>}><p style={{margin:0}}>{dialog.text}</p></Dialog>}
// One malformed telemetry field used to take down the whole app. The page body now has its own boundary, keyed by
// page: a crash replaces only that page's content, the header and navigation keep working, and switching pages resets it.
// Shaped like the page it stands in for, so nothing shifts much when the data arrives.
function PageSkeleton({view}){const card=h=><div className="m3-card skeleton-card" style={{minHeight:h}}><Skeleton w="40%" h={18}/><Skeleton w="70%" h={14}/><Skeleton h={h-90} radius={12}/></div>;
 const rows=view==='storage'?[card(140),card(140),card(140),card(140),card(260)]:view==='fleet'?[card(220),card(220),card(160)]:[card(200),card(200),card(160),card(160)];
 return <div className="skeleton-page" aria-busy="true" aria-label="Loading">{rows.map((r,i)=><React.Fragment key={i}>{r}</React.Fragment>)}</div>}
class SectionBoundary extends React.Component{constructor(p){super(p);this.state={failed:false}}static getDerivedStateFromError(){return {failed:true}}componentDidCatch(e){console.error('Section failed to render',e)}render(){return this.state.failed?<div className="notice warning" role="alert"><Icon name="clock" size={18}/><span>This page couldn’t show its data. The rest of the dashboard still works; try another page or reload.</span></div>:this.props.children}}
class ErrorBoundary extends React.Component{constructor(p){super(p);this.state={failed:false}}static getDerivedStateFromError(){return {failed:true}}render(){return this.state.failed?<main className="fatal"><h1>The dashboard couldn’t render.</h1><p>Your services are still running. Reload to reconnect.</p><button className="m3-btn m3-btn--filled m3-state primary-button" onClick={()=>location.reload()}>Reload dashboard</button></main>:this.props.children}}
ReactDOM.createRoot(document.getElementById('root')).render(<ErrorBoundary><App/></ErrorBoundary>);
