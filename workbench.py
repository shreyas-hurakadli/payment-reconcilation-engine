#!/usr/bin/env python3
"""Exception workbench for Task 9 (step 5). A local web page, stdlib only.

Dashboard-styled UI (soft salmon backdrop, cream sidebar, serif headings):
  * overview: matched / exceptions / resolved stats, a per-day activity
    curve, the largest breaks ("top exceptions"), and per-currency
    money-at-risk cards;
  * every exception from output/exceptions.jsonl, filterable by type and
    status (open / resolved);
  * a detail view for each exception (both sides, amounts, dates, why it
    was flagged);
  * "mark resolved with a reason" and "reopen", with a full per-exception
    history;
  * a view of rows REJECTED by ingestion, with the full raw row data and
    the exact rejection reason (output/rejected_rows.jsonl);
  * the daily report.

State: resolutions are append-only events in output/workbench_state.json,
keyed by the matcher's stable exception_id. Rerunning the matcher never
touches this file, and because exception ids are derived from the data,
resolutions survive reruns (task step 7). No database.

Usage:
  python3 workbench.py            # serve on http://127.0.0.1:8765
  python3 workbench.py --port 9000
"""

import argparse
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROJECT = Path(__file__).resolve().parent
MAX_BODY = 64 * 1024

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Reconciliation Dashboard</title>
<style>
 :root{
  --bg:#f1f3f6; --frame:#ffffff; --side:#f8efe3; --ink:#221d18;
  --muted:#9b948b; --line:#efe9e0; --red:#e8503a; --gold:#f4b63f;
  --mint:#dcefe7; --teal:#5fbdb0; --cream:#f6ecdd;
 }
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--ink);
  font-family:"Nunito Sans","Segoe UI",system-ui,sans-serif;
  padding:0;min-height:100vh}
 .serif{font-family:Georgia,"Times New Roman",serif;font-weight:700;
  letter-spacing:.2px}
 .frame{width:100%;max-width:none;margin:0;background:var(--frame);
  border-radius:0;box-shadow:none;
  display:flex;overflow:hidden;min-height:100vh}
 /* ---------------- sidebar ---------------- */
 aside{width:232px;flex:none;background:var(--side);padding:26px 18px;
  display:flex;flex-direction:column}
 .logo{display:flex;align-items:center;gap:8px;font-weight:800;font-size:17px}
 .logo .dots{display:grid;grid-template-columns:6px 6px;gap:2px}
 .logo .dots i{width:6px;height:6px;border-radius:50%}
 .who{text-align:center;margin:34px 0 8px}
 .avatar{width:64px;height:64px;border-radius:50%;margin:0 auto 10px;
  background:linear-gradient(135deg,#f4b63f,#e8503a);color:#fff;
  display:flex;align-items:center;justify-content:center;
  font-weight:800;font-size:22px;border:3px solid #fff;
  box-shadow:0 4px 10px rgba(0,0,0,.15)}
 .who .name{font-weight:800;font-size:14px}
 .who .role{color:var(--muted);font-size:11px;margin-top:2px}
 nav{margin-top:30px;display:flex;flex-direction:column;gap:4px}
 nav button{display:flex;align-items:center;gap:8px;border:0;background:none;
  text-align:left;padding:9px 12px;border-radius:9px;cursor:pointer;
  font-size:13px;color:#6d675f;font-weight:600}
 nav button.active{color:var(--ink);font-weight:800}
 nav button:hover{background:#f1e5d2}
 .nbadge{margin-left:auto;background:var(--red);color:#fff;font-size:10px;
  font-weight:800;min-width:17px;height:17px;border-radius:9px;
  display:flex;align-items:center;justify-content:center;padding:0 5px}
 .nbadge.gray{background:#c9c2b8}
 aside .foot{margin-top:auto;display:flex;align-items:center;gap:8px;
  color:var(--muted);font-size:11px;padding:0 12px}
 .dot{width:9px;height:9px;border-radius:50%;background:#3fa66a;flex:none}
 .dot.bad{background:var(--red)}
 /* ---------------- main ---------------- */
 main{flex:1;padding:30px 38px 34px;min-width:0;display:flex;
  flex-direction:column}
 section[hidden]{display:none !important}
 #view-dash,#view-exc{display:flex;flex-direction:column;flex:1;min-height:0}
 h1.serif{font-size:34px;margin:0 0 18px}
 h2.serif{font-size:20px;margin:0}
 .headrow{display:flex;gap:26px;align-items:flex-start}
 .headleft{flex:1;min-width:0}
 .stats{display:flex;gap:44px;margin-top:6px}
 .stat .lab{display:flex;align-items:center;gap:7px;color:var(--muted);
  font-size:12px;font-weight:700}
 .stat .lab .pip{width:15px;height:15px;border-radius:50%;color:#fff;
  font-size:9px;display:flex;align-items:center;justify-content:center}
 .stat .num{font-size:26px;font-weight:800;margin-top:6px;letter-spacing:.3px}
 .promo{flex:none;width:270px;background:var(--cream);border-radius:16px;
  padding:16px 18px;position:relative;overflow:hidden;min-height:118px}
 .promo .arc{position:absolute;right:-16px;top:-30px;width:150px;height:104px}
 .promo h3{margin:0 0 4px;font-size:15px;font-weight:800;color:#8a4a2f}
 .promo p{margin:0;color:#a08a72;font-size:11px;max-width:150px}
 .now{position:absolute;right:22px;bottom:20px;width:52px;height:52px;
  border-radius:50%;background:var(--red);color:#fff;border:0;cursor:pointer;
  font-weight:800;font-size:11px;box-shadow:0 6px 14px rgba(232,80,58,.4)}
 .midrow{display:flex;gap:34px;margin-top:30px;flex:1;min-height:280px}
 .activity{flex:1.55;min-width:0;display:flex;flex-direction:column}
 .acthead{display:flex;align-items:baseline;gap:14px}
 .acthead .muted{font-size:11px}
 .range{margin-left:auto;border:1px solid var(--line);border-radius:8px;
  background:#fff;padding:5px 10px;font-size:11px;color:#6d675f;font-weight:700}
 .chartwrap{position:relative;margin-top:10px;flex:1;min-height:220px}
 .chartwrap svg{position:absolute;inset:0;width:100%;height:100%;display:block}
 .tip{position:absolute;background:#fff;border-radius:8px;padding:7px 11px;
  box-shadow:0 6px 18px rgba(0,0,0,.14);font-size:11px;pointer-events:none;
  transform:translate(-50%,-115%);white-space:nowrap}
 .tip b{display:block;font-size:13px}
 .tip span{color:var(--muted)}
 .performers{flex:1;min-width:0}
 .plist{margin-top:14px;display:flex;flex-direction:column;gap:13px}
 .prow{display:flex;align-items:center;gap:11px}
 .pava{width:34px;height:34px;border-radius:50%;flex:none;color:#fff;
  display:flex;align-items:center;justify-content:center;font-weight:800;
  font-size:13px}
 .prow .pn{font-weight:800;font-size:13px}
 .prow .ps{color:var(--muted);font-size:11px}
 .prow .pv{margin-left:auto;font-weight:800;font-size:13px;text-align:right}
 .prow .pv small{display:block;color:var(--muted);font-weight:600;font-size:10px}
 .more{margin-top:16px;border:0;background:none;color:#6d675f;cursor:pointer;
  font-size:12px;font-weight:700;padding:0}
 .more:hover{color:var(--ink)}
 .channels{margin-top:30px;background:var(--mint);border-radius:18px;
  padding:22px 24px;display:flex;gap:18px;align-items:stretch}
 .channels .intro{flex:none;width:170px}
 .channels .intro p{color:#7d948c;font-size:11px;margin:8px 0 0}
 .ccards{display:flex;gap:14px;flex:1;min-width:0}
 .ccard{background:#fff;border-radius:14px;padding:14px 12px;flex:1;
  text-align:center;box-shadow:0 3px 10px rgba(70,110,95,.10);min-width:0}
 .ccard .ci{width:30px;height:30px;border-radius:50%;margin:0 auto 8px;
  color:#fff;display:flex;align-items:center;justify-content:center;
  font-size:13px;font-weight:800}
 .ccard .cn{font-weight:800;font-size:13px}
 .ccard .cs{color:var(--muted);font-size:10px;margin:2px 0 8px}
 .ccard .cv{font-size:17px;font-weight:800}
 .ccard .cl{color:var(--muted);font-size:10px}
 .fullstats{flex:none;width:96px;background:var(--teal);border-radius:14px;
  color:#fff;border:0;cursor:pointer;font-weight:800;font-size:14px;
  display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:12px;box-shadow:0 6px 16px rgba(95,189,176,.4)}
 .fullstats .arr{width:26px;height:26px;border-radius:50%;background:#fff;
  color:var(--teal);display:flex;align-items:center;justify-content:center;
  font-size:13px}
 /* ---------------- other views ---------------- */
 .panel{background:#fff;border:1px solid var(--line);border-radius:16px;
  padding:18px;margin-top:6px}
 #view-exc .panel{flex:1;display:flex;flex-direction:column;min-height:0}
 .filters{display:flex;gap:10px;align-items:center;margin-bottom:12px;
  flex-wrap:wrap}
 select,input[type=text]{padding:7px 10px;border:1px solid #e3dccf;
  border-radius:9px;font-size:13px;background:#fffdf9;color:var(--ink)}
 table{border-collapse:collapse;width:100%;font-size:13px}
 th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);
  vertical-align:top}
 th{color:var(--muted);font-size:11px;text-transform:uppercase;
  letter-spacing:.4px}
 tr.click{cursor:pointer} tr.click:hover{background:#fdf6ec}
 .tag{display:inline-block;padding:2px 9px;border-radius:10px;font-size:11px;
  font-weight:700}
 .t-missing{background:#fde2e2;color:#9b1c1c}
 .t-duplicate{background:#fef3c7;color:#92400e}
 .t-amount_mismatch{background:#ffe4d5;color:#9a3412}
 .t-late{background:#e0ecff;color:#1e40af}
 .t-reference_mismatch{background:#ede9fe;color:#5b21b6}
 .t-unmatched_settlement,.t-date_mismatch{background:#e5e7eb;color:#374151}
 .s-open{background:#fde2e2;color:#9b1c1c}
 .s-resolved{background:#dcfce7;color:#166534}
 .detail{background:#fbf7f0;border:1px solid #eee4d4;border-radius:14px;
  padding:16px;margin-top:14px;font-size:13px}
 .detail h3{margin:0 0 8px;font-size:15px}
 .kv{display:grid;grid-template-columns:180px 1fr;gap:4px 12px}
 .kv .k{color:var(--muted)}
 .hist{margin-top:12px;border-top:1px dashed #ddd2bf;padding-top:9px}
 .hist .ev{padding:4px 0;font-size:12px;color:#57534e}
 button.act{border:0;border-radius:9px;padding:8px 15px;cursor:pointer;
  font-size:13px;font-weight:700}
 .resolve{background:#166534;color:#fff} .reopen{background:#9b1c1c;color:#fff}
 .mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
 .raw{white-space:pre-wrap;word-break:break-all;background:#f4efe6;
  padding:7px;border-radius:6px;font-size:12px}
 .muted{color:var(--muted);font-size:12px}
 .rejcard{background:#fbf7f0;border:1px solid #eee4d4;border-radius:14px;
  padding:14px 16px;margin-bottom:12px;font-size:13px}
 .rejcard h3{margin:0 0 8px;font-size:14px}
 .scroll{flex:1;min-height:220px;overflow:auto}
</style></head><body>
<div class="frame">
 <aside>
  <div class="logo"><span class="dots">
   <i style="background:#e8503a"></i><i style="background:#f4b63f"></i>
   <i style="background:#5fbdb0"></i><i style="background:#4a7fd4"></i>
  </span></div>
  <div class="who">
   <div class="avatar">RD</div>
   <div class="name">Reconciliation Desk</div>
   <div class="role">Payments Operations</div>
  </div>
  <nav>
   <button data-view="dash" class="active">Dashboard</button>
   <button data-view="exc">Exceptions <span class="nbadge" id="badge-open"></span></button>
   <button data-view="rej">Rejected rows <span class="nbadge gray" id="badge-rej"></span></button>
   <button data-view="rep">Daily report</button>
  </nav>
  <div class="foot"><span class="dot" id="health-dot"></span><span id="health-text"></span></div>
 </aside>
 <main>
  <section id="view-dash">
   <div class="headrow">
    <div class="headleft">
     <h1 class="serif">Dashboard</h1>
     <div class="stats">
      <div class="stat"><div class="lab">Matched
       <span class="pip" style="background:#5fbdb0">&#8599;</span></div>
       <div class="num" id="st-matched"></div></div>
      <div class="stat"><div class="lab">Exceptions
       <span class="pip" style="background:#e8503a">&#8595;</span></div>
       <div class="num" id="st-exc"></div></div>
      <div class="stat"><div class="lab">Resolved
       <span class="pip" style="background:#f4b63f">&#8599;</span></div>
       <div class="num" id="st-res"></div></div>
     </div>
    </div>
    <div class="promo">
     <svg class="arc" viewBox="0 0 150 110">
      <g fill="none" stroke-linecap="round">
       <path d="M20 105 A95 95 0 0 1 145 60" stroke="#5fbdb0" stroke-width="11"/>
       <path d="M38 108 A78 78 0 0 1 142 74" stroke="#8a5a3b" stroke-width="11"/>
       <path d="M56 111 A61 61 0 0 1 139 88" stroke="#f4b63f" stroke-width="11"/>
       <path d="M74 114 A44 44 0 0 1 136 102" stroke="#4a7fd4" stroke-width="11"/>
      </g>
     </svg>
     <h3>Clear the queue</h3>
     <p id="promo-text"></p>
     <button class="now" data-goto="exc">NOW</button>
    </div>
   </div>
   <div class="midrow">
    <div class="activity">
     <div class="acthead"><h2 class="serif">Activity</h2>
      <span class="muted">matched settlements per expected date</span>
      <span class="range" id="act-range"></span></div>
     <div class="chartwrap" id="chartwrap"></div>
    </div>
    <div class="performers">
     <h2 class="serif">Top exceptions</h2>
     <div class="plist" id="plist"></div>
     <button class="more" data-goto="exc">View More &#8250;</button>
    </div>
   </div>
   <div class="channels">
    <div class="intro"><h2 class="serif">Currencies</h2>
     <p>Money at risk per currency for <b>this run</b>. Never summed across codes.</p></div>
    <div class="ccards" id="ccards"></div>
    <button class="fullstats" data-goto="rep">Full<br>Stats<span class="arr">&#8594;</span></button>
   </div>
  </section>
  <section id="view-exc" hidden>
   <h1 class="serif">Exceptions</h1>
   <div class="panel">
    <div class="filters">
     <select id="f-type" onchange="renderExc()"><option value="">all types</option></select>
     <select id="f-status" onchange="renderExc()">
      <option value="">all statuses</option><option value="open">open</option>
      <option value="resolved">resolved</option></select>
     <input type="text" id="f-q" placeholder="search txn / reference / id"
      oninput="renderExc()" style="width:250px">
     <span class="muted" id="exc-count"></span>
    </div>
    <div class="scroll">
    <table><thead><tr><th>Exception</th><th>Type</th><th>Txn</th>
     <th>Currency</th><th>At risk</th><th>Status</th></tr></thead>
     <tbody id="exc-body"></tbody></table></div>
    <div id="exc-detail"></div>
   </div>
  </section>
  <section id="view-rej" hidden>
   <h1 class="serif">Rejected rows</h1>
   <p class="muted">Rows the ingestion pipeline could not read, quarantined with
    full raw data and the exact reason. They never reached the matcher.</p>
   <div id="rej-body"></div>
  </section>
  <section id="view-rep" hidden>
   <h1 class="serif">Daily report</h1>
   <div class="panel" id="rep-body"></div>
  </section>
 </main>
</div>
<script>
let DATA=__INITIAL_DATA__, SEL=null;
const esc=s=>String(s??'').replace(/[&<>"']/g,
 c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const amt=(minor,dec)=>{if(minor==null)return'-';const neg=minor<0;
 minor=Math.abs(minor);const f=10**dec;
 return (neg?'-':'')+Math.floor(minor/f)+(dec?'.'+String(minor%f).padStart(dec,'0'):'');};
/* compact label from integer minor units only (no float money math) */
const compact=(minor,dec)=>{const f=10**dec;const maj=Math.floor(Math.abs(minor)/f);
 const sign=minor<0?'-':'';
 if(maj>=1000000)return sign+Math.floor(maj/1000000)+'.'+String(Math.floor(maj%1000000/10000)).padStart(2,'0')+'M';
 if(maj>=1000)return sign+Math.floor(maj/1000)+'.'+String(Math.floor(maj%1000/10)).padStart(2,'0')+'k';
 return sign+amt(minor,dec);};
const SYM={INR:'\\u20B9',USD:'$',EUR:'\\u20AC',GBP:'\\u00A3',AED:'\\u062F',
 JPY:'\\u00A5',KWD:'\\u062F',BHD:'\\u0628',JOD:'\\u062F'};
const CCOL=['#e8503a','#4a7fd4','#f4b63f','#e07b39','#5fbdb0','#8a5a3b'];
const MONTHS=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct',
 'Nov','Dec'];
const mon=d=>MONTHS[+d.slice(5,7)-1];
const TCOL={missing:'#9b1c1c',duplicate:'#92400e',amount_mismatch:'#9a3412',
 late:'#1e40af',reference_mismatch:'#5b21b6',unmatched_settlement:'#374151',
 date_mismatch:'#374151'};
function showView(v){for(const k of ['dash','exc','rej','rep'])
  document.getElementById('view-'+k).hidden=k!==v;
 document.querySelectorAll('nav button').forEach(b=>
  b.classList.toggle('active',b.dataset.view===v));
 history.replaceState(null,'','#'+v);
 if(v==='exc')renderExc();
 if(v==='dash')renderChart();}
let resizeTimer=null;
window.addEventListener('resize',()=>{clearTimeout(resizeTimer);
 resizeTimer=setTimeout(()=>{
  if(!document.getElementById('view-dash').hidden)renderChart();},150);});
document.querySelectorAll('nav button').forEach(b=>
 b.addEventListener('click',()=>showView(b.dataset.view)));
document.addEventListener('click',ev=>{
 const g=ev.target.closest('[data-goto]');if(g)showView(g.dataset.goto);});
async function load(){const r=await fetch('/api/data');DATA=await r.json();
 renderHealth();renderDash();renderFilters();renderExc();renderRej();renderRep();}
function renderHealth(){const ok=DATA.pipeline_status.state==='completed'
  &&DATA.matcher_status.state==='completed';
 document.getElementById('health-dot').classList.toggle('bad',!ok);
 document.getElementById('health-text').textContent=ok?
  'Ingestion + matcher OK':'Pipeline needs attention';}
function renderDash(){const s=DATA.summary;
 const open=DATA.exceptions.filter(e=>e.status==='open').length;
 const res=DATA.exceptions.length-open;
 document.getElementById('st-matched').textContent=(s.matched?.total??0).toLocaleString();
 document.getElementById('st-exc').textContent=(s.exceptions_total??0).toLocaleString();
 document.getElementById('st-res').textContent=res.toLocaleString();
 document.getElementById('badge-open').textContent=open;
 document.getElementById('badge-rej').textContent=DATA.rejected.length;
 document.getElementById('promo-text').textContent=
  `${open} open exception(s) and ${DATA.rejected.length} rejected row(s) need review.`;
 renderChart();renderPerformers();renderCurrencies();}
/* ---- activity curve ---- */
function renderChart(){const act=DATA.activity||[];
 const wrap=document.getElementById('chartwrap');
 if(!act.length){wrap.innerHTML='<p class="muted">no activity data</p>';return;}
 /* viewBox matches the box's real pixel size: the curve fills the space
    available (full-width layout) without distorting strokes or labels. */
 const W=Math.max(wrap.clientWidth,320),H=Math.max(wrap.clientHeight,200);
 const L=42,R=14,T=16,B=30;
 const max=Math.max(...act.map(a=>a.matched),1);
 const nice=Math.ceil(max/100)*100||1;
 const x=i=>L+i*(W-L-R)/Math.max(act.length-1,1);
 const y=v=>T+(1-v/nice)*(H-T-B);
 const pts=act.map((a,i)=>[x(i),y(a.matched)]);
 /* catmull-rom -> cubic bezier for a smooth curve */
 let d=`M${pts[0][0]} ${pts[0][1]}`;
 for(let i=0;i<pts.length-1;i++){
  const p0=pts[i-1]||pts[i],p1=pts[i],p2=pts[i+1],p3=pts[i+2]||p2;
  const c1=[p1[0]+(p2[0]-p0[0])/6,p1[1]+(p2[1]-p0[1])/6];
  const c2=[p2[0]-(p3[0]-p1[0])/6,p2[1]-(p3[1]-p1[1])/6];
  d+=`C${c1[0]} ${c1[1]} ${c2[0]} ${c2[1]} ${p2[0]} ${p2[1]}`;}
 let grid='';
 for(let g=0;g<=4;g++){const v=nice*g/4;
  grid+=`<line x1="${L}" y1="${y(v)}" x2="${W-R}" y2="${y(v)}"
   stroke="#efe9e0" stroke-width="1"/>
   <text x="${L-8}" y="${y(v)+4}" text-anchor="end" font-size="10"
   fill="#9b948b">${v>=1000?(v/1000)+'k':v}</text>`;}
 let xl='';act.forEach((a,i)=>{if(i%5===0||i===act.length-1)
  xl+=`<text x="${x(i)}" y="${H-8}" text-anchor="middle" font-size="10"
   fill="#9b948b">${a.date.slice(8)}</text>`;});
 const dots=pts.map((p,i)=>
  `<circle cx="${p[0]}" cy="${p[1]}" r="3.4" fill="#f4b63f" stroke="#fff"
   stroke-width="1.6" data-i="${i}" style="cursor:pointer"/>`).join('');
 wrap.innerHTML=`<svg viewBox="0 0 ${W} ${H}">${grid}
  <path d="${d}" fill="none" stroke="#f4b63f" stroke-width="3"
   stroke-linecap="round"/>${dots}${xl}</svg><div class="tip" id="tip"></div>`;
 document.getElementById('act-range').textContent=
  act[0].date.slice(8)+'\\u2013'+act[act.length-1].date.slice(8)+' '+
  mon(act[0].date);
 const tip=document.getElementById('tip');
 const place=i=>{const a=act[i];
  tip.innerHTML=`<b>${a.matched.toLocaleString()}</b>
   <span>${a.date.slice(8)} ${mon(a.date)} ${a.date.slice(0,4)}</span>`;
  tip.style.left=(pts[i][0]/W*100)+'%';
  tip.style.top=(pts[i][1]/H*100)+'%';};
 wrap.querySelectorAll('circle').forEach(c=>{
  c.addEventListener('mouseenter',()=>place(+c.dataset.i));});
 let peak=0;act.forEach((a,i)=>{if(a.matched>act[peak].matched)peak=i;});
 place(peak);}
/* ---- top exceptions by money at risk ---- */
function renderPerformers(){const top=[...DATA.exceptions]
  .sort((a,b)=>b.money_at_risk_minor-a.money_at_risk_minor
   ||a.exception_id.localeCompare(b.exception_id)).slice(0,4);
 document.getElementById('plist').innerHTML=top.map(e=>
  `<div class="prow">
   <span class="pava" style="background:${TCOL[e.exception_type]||'#374151'}">
    ${esc(e.exception_type[0].toUpperCase())}</span>
   <span><span class="pn">${esc(e.txn_id||e.settlement_ids[0]||'-')}</span><br>
    <span class="ps">${esc(e.exception_type)} \\u00B7 ${esc(e.currency)}</span></span>
   <span class="pv">${compact(e.money_at_risk_minor,e.decimals)}
    <small>at risk</small></span></div>`).join('')
  ||'<p class="muted">no exceptions</p>';}
/* ---- currency cards ---- */
function renderCurrencies(){const pc=DATA.summary.per_currency||{};
 const top=Object.entries(pc).sort((a,b)=>
  b[1].money_at_risk_minor-a[1].money_at_risk_minor).slice(0,4);
 document.getElementById('ccards').innerHTML=top.map(([code,c],i)=>
  `<div class="ccard">
   <div class="ci" style="background:${CCOL[i%CCOL.length]}">${SYM[code]||code[0]}</div>
   <div class="cn">${code}</div>
   <div class="cs">${c.matched_count.toLocaleString()} / ${c.ledger_count.toLocaleString()} matched</div>
   <div class="cv">${compact(c.money_at_risk_minor,c.decimals)}</div>
   <div class="cl">at risk</div></div>`).join('');}
/* ---- exceptions view ---- */
function renderFilters(){const sel=document.getElementById('f-type');
 const cur=sel.value;const types=[...new Set(DATA.exceptions.map(e=>e.exception_type))].sort();
 sel.innerHTML='<option value="">all types</option>'+
  types.map(t=>`<option ${t===cur?'selected':''}>${t}</option>`).join('');}
function filtered(){const t=document.getElementById('f-type').value;
 const s=document.getElementById('f-status').value;
 const q=document.getElementById('f-q').value.trim().toLowerCase();
 return DATA.exceptions.filter(e=>(!t||e.exception_type===t)
  &&(!s||e.status===s)
  &&(!q||[e.exception_id,e.txn_id,e.reference,e.settled_reference]
     .some(v=>(v||'').toLowerCase().includes(q))));}
function renderExc(){const rows=filtered();
 document.getElementById('exc-count').textContent=` ${rows.length} shown`;
 document.getElementById('exc-body').innerHTML=rows.map(e=>
  `<tr class="click" data-id="${esc(e.exception_id)}">
   <td class="mono">${esc(e.exception_id)}</td>
   <td><span class="tag t-${esc(e.exception_type)}">${esc(e.exception_type)}</span></td>
   <td class="mono">${esc(e.txn_id||'-')}</td><td>${esc(e.currency)}</td>
   <td>${amt(e.money_at_risk_minor,e.decimals)}</td>
   <td><span class="tag s-${e.status}">${e.status}</span></td></tr>`).join('');
 if(SEL)select(SEL,true);}
/* Event delegation: ids live in data attributes (HTML-escaped, read back via
   dataset), never inside inline JS strings — no JS-context injection. */
document.getElementById('exc-body').addEventListener('click',ev=>{
 const tr=ev.target.closest('tr[data-id]');if(tr)select(tr.dataset.id);});
document.getElementById('exc-detail').addEventListener('click',ev=>{
 const b=ev.target.closest('button[data-action]');
 if(b)act(b.dataset.id,b.dataset.action);});
function select(id,keep){SEL=id;const e=DATA.exceptions.find(x=>x.exception_id===id);
 if(!e){document.getElementById('exc-detail').innerHTML='';return;}
 const kv=[['Customer',e.customer_name],['Channel',e.channel],
  ['Invoice',e.invoice_ref],['Ledger reference',e.reference],
  ['Settled reference',e.settled_reference],
  ['Expected amount',e.expected_minor!=null?amt(e.expected_minor,e.decimals)+' '+e.currency:null],
  ['Settled amount',e.settled_minor!=null?amt(e.settled_minor,e.decimals)+' '+e.currency:null],
  ['Expected date',e.expected_date],['Settlement date',e.settlement_date],
  ['Settlement ids',(e.settlement_ids||[]).join(', ')],
  ['Similarity',e.reference_similarity]];
 const hist=(e.history||[]).map(h=>
  `<div class="ev"><b>${esc(h.action)}</b> \\u00B7 ${esc(h.at)}
   \\u00B7 reason: ${esc(h.reason||'-')}</div>`).join('')||
  '<div class="ev muted">no actions yet</div>';
 const btn=e.status==='open'
  ?`<input type="text" id="reason" placeholder="resolution reason (required)" style="width:320px">
    <button class="act resolve" data-id="${esc(id)}" data-action="resolve">Mark resolved</button>`
  :`<button class="act reopen" data-id="${esc(id)}" data-action="reopen">Reopen</button>`;
 document.getElementById('exc-detail').innerHTML=
  `<div class="detail"><h3>${esc(e.exception_id)}
    <span class="tag t-${esc(e.exception_type)}">${esc(e.exception_type)}</span>
    <span class="tag s-${e.status}">${e.status}</span></h3>
   <p>${esc(e.detail)}</p>
   <div class="kv">${kv.filter(([k,v])=>v!=null&&v!=='')
     .map(([k,v])=>`<div class="k">${k}</div><div class="mono">${esc(v)}</div>`).join('')}</div>
   <div style="margin-top:10px">${btn}</div>
   <div class="hist"><b>History</b>${hist}</div></div>`;
 if(!keep)document.getElementById('exc-detail').scrollIntoView({behavior:'smooth'});}
async function act(id,action){let reason='';
 if(action==='resolve'){reason=document.getElementById('reason').value.trim();
  if(!reason){alert('A reason is required to resolve an exception.');return;}}
 const r=await fetch('/api/event',{method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({exception_id:id,action,reason})});
 if(!r.ok){alert('Failed: '+(await r.text()));return;}
 await load();}
function renderRej(){document.getElementById('rej-body').innerHTML=
 DATA.rejected.map(r=>
  `<div class="rejcard"><h3>${esc(r.file)} \\u00B7 line ${r.line_number}
    \\u00B7 <span class="tag t-missing">${esc(r.rule_failed)}</span></h3>
   <div class="kv"><div class="k">Record id</div><div class="mono">${esc(r.record_id||'<none>')}</div>
   <div class="k">Reason</div><div>${esc(r.reason)}</div></div>
   <div class="k muted" style="margin-top:6px">Full raw row</div>
   <div class="raw mono">${esc(JSON.stringify(r.raw_row))}</div></div>`).join('')
 ||'<p class="muted">No rejected rows.</p>';}
function renderRep(){const s=DATA.summary;
 let h=`<h2 class="serif">Matched ${(s.matched?.total??0).toLocaleString()}
  (exact ${(s.matched?.exact??0).toLocaleString()}, fuzzy ${s.matched?.fuzzy??0})</h2>
  <table style="margin-top:12px"><thead><tr><th>Currency</th><th>Expected</th>
  <th>Settled gross</th><th>Matched value</th><th>Unmatched value</th>
  <th>Money at risk</th><th>Delayed (late)</th></tr></thead><tbody>`;
 for(const [code,c] of Object.entries(s.per_currency||{})){
  h+=`<tr><td>${code}</td><td>${amt(c.ledger_expected_minor,c.decimals)}</td>
   <td>${amt(c.settled_gross_minor,c.decimals)}</td>
   <td>${amt(c.matched_expected_minor,c.decimals)}</td>
   <td>${amt(c.unmatched_ledger_minor,c.decimals)}</td>
   <td><b>${amt(c.money_at_risk_minor,c.decimals)}</b></td>
   <td>${amt(c.late_delayed_minor,c.decimals)}</td></tr>`;}
 h+='</tbody></table><p class="muted">Full report: output/daily_report.md</p>';
 document.getElementById('rep-body').innerHTML=h;}
function boot(){if(DATA){renderHealth();renderDash();renderFilters();
 renderExc();renderRej();renderRep();}else load();
 const h=location.hash.slice(1);
 if(['dash','exc','rej','rep'].includes(h))showView(h);}
boot();
</script></body></html>"""


class Workbench:
    """Loads current results on every request; state is append-only events."""

    def __init__(self, outdir: Path):
        self.outdir = outdir
        self.state_path = outdir / "workbench_state.json"
        self.lock = threading.Lock()

    def _read_json(self, name, default):
        path = self.outdir / name
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return default

    def _read_jsonl(self, name):
        path = self.outdir / name
        if not path.exists():
            return []
        with path.open(encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def _events(self):
        return self._read_json("workbench_state.json", {}).get("events", [])

    def _activity(self) -> list:
        """Per-day matched counts for the dashboard curve (deterministic)."""
        days = {}
        for m in self._read_jsonl("matches.jsonl"):
            d = m["expected_date"]
            days.setdefault(d, {"date": d, "matched": 0})["matched"] += 1
        return [days[d] for d in sorted(days)]

    def snapshot(self) -> dict:
        exceptions = self._read_jsonl("exceptions.jsonl")
        events = self._events()
        by_id = {}
        for ev in events:                      # replay history in order
            by_id.setdefault(ev["exception_id"], []).append(ev)
        merged = []
        for e in exceptions:
            hist = by_id.get(e["exception_id"], [])
            status = "open"
            for ev in hist:
                if ev["action"] in ("resolve", "reopen"):
                    status = ("resolved" if ev["action"] == "resolve"
                              else "open")
            merged.append({**e, "status": status, "history": hist})
        return {
            "summary": self._read_json("daily_report.json", {}),
            "exceptions": merged,
            "rejected": self._read_jsonl("rejected_rows.jsonl"),
            "activity": self._activity(),
            "matcher_status": self._read_json("matcher_status.json", {}),
            "pipeline_status": self._read_json("status.json", {}),
        }

    def add_event(self, exception_id: str, action: str, reason: str) -> None:
        if action not in ("resolve", "reopen"):
            raise ValueError("action must be 'resolve' or 'reopen'")
        known = {e["exception_id"]
                 for e in self._read_jsonl("exceptions.jsonl")}
        if exception_id not in known:
            raise ValueError(f"unknown exception_id: {exception_id!r}")
        if action == "resolve" and not reason.strip():
            raise ValueError("a reason is required to resolve")
        event = {"exception_id": exception_id, "action": action,
                 "reason": reason.strip(),
                 "at": datetime.now().isoformat(timespec="seconds")}
        with self.lock:
            state = self._read_json("workbench_state.json", {})
            state.setdefault("events", []).append(event)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2) + "\n",
                           encoding="utf-8")
            tmp.replace(self.state_path)       # atomic: no half-written state


def make_handler(bench: Workbench):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):     # keep the console quiet
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                # Inline the first snapshot so the page is complete on first
                # paint (no flash of empty dashboard); /api/data stays live.
                initial = json.dumps(bench.snapshot()).replace("</", "<\\/")
                self._send(200, PAGE.replace("__INITIAL_DATA__", initial),
                           "text/html")
            elif path == "/api/data":
                self._send(200, json.dumps(bench.snapshot()))
            else:
                self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            if urlparse(self.path).path != "/api/event":
                self._send(404, json.dumps({"error": "not found"}))
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length <= 0 or length > MAX_BODY:
                    raise ValueError("bad body size")
                req = json.loads(self.rfile.read(length))
                if not isinstance(req, dict):
                    raise ValueError("body must be a JSON object")
                for field in ("exception_id", "action", "reason"):
                    if not isinstance(req.get(field, ""), str):
                        raise ValueError(f"{field} must be a string")
                bench.add_event(req.get("exception_id", ""),
                                req.get("action", ""),
                                req.get("reason", ""))
                self._send(200, json.dumps({"ok": True}))
            except (ValueError, TypeError, AttributeError,
                    json.JSONDecodeError) as exc:
                self._send(400, json.dumps({"error": str(exc)}))

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outdir", type=Path, default=PROJECT / "output")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    bench = Workbench(args.outdir)
    server = ThreadingHTTPServer(("127.0.0.1", args.port),
                                 make_handler(bench))
    print(f"Workbench: http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    print(f"Reading results from {args.outdir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()