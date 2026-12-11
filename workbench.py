#!/usr/bin/env python3
"""Exception workbench for Task 9 (step 5). A local web page, stdlib only.

Shows:
  * every exception from output/exceptions.jsonl, filterable by type and
    status (open / resolved);
  * a detail view for each exception (both sides, amounts, dates, why it
    was flagged);
  * "mark resolved with a reason" and "reopen", with a full per-exception
    history;
  * a notification banner for rows REJECTED by ingestion, with the full
    raw row data and the exact rejection reason (output/rejected_rows.jsonl);
  * the daily report summary.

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
<html><head><meta charset="utf-8"><title>Reconciliation Workbench</title>
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1c2733}
 header{background:#10243e;color:#fff;padding:14px 24px}
 header h1{margin:0;font-size:20px} header .sub{color:#9fb3cc;font-size:13px}
 main{max-width:1100px;margin:0 auto;padding:20px}
 .banner{background:#fff4e5;border:1px solid #e0a96d;border-radius:8px;
   padding:12px 16px;margin-bottom:16px;font-size:14px}
 .banner a{color:#8a5a00;font-weight:600;cursor:pointer}
 .cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}
 .card{background:#fff;border-radius:8px;padding:12px 18px;min-width:130px;
   box-shadow:0 1px 3px rgba(0,0,0,.08)}
 .card .n{font-size:22px;font-weight:700} .card .l{font-size:12px;color:#5a6b7f}
 .tabs{margin-bottom:12px} .tabs button{border:0;background:#dde4ec;
   padding:8px 16px;border-radius:6px 6px 0 0;cursor:pointer;font-size:14px}
 .tabs button.active{background:#fff;font-weight:600}
 .panel{background:#fff;border-radius:0 8px 8px 8px;padding:16px;
   box-shadow:0 1px 3px rgba(0,0,0,.08)}
 select,input[type=text]{padding:6px 8px;border:1px solid #c3ccd6;
   border-radius:6px;font-size:14px}
 table{border-collapse:collapse;width:100%;font-size:13px}
 th,td{text-align:left;padding:7px 9px;border-bottom:1px solid #e6eaef;
   vertical-align:top}
 th{background:#f0f3f7;position:sticky;top:0}
 tr.click{cursor:pointer} tr.click:hover{background:#f2f7ff}
 .tag{display:inline-block;padding:2px 8px;border-radius:10px;font-size:11px;
   font-weight:600}
 .t-missing{background:#fde2e2;color:#9b1c1c}
 .t-duplicate{background:#fef3c7;color:#92400e}
 .t-amount_mismatch{background:#ffe4d5;color:#9a3412}
 .t-late{background:#e0ecff;color:#1e40af}
 .t-reference_mismatch{background:#ede9fe;color:#5b21b6}
 .t-unmatched_settlement,.t-date_mismatch{background:#e5e7eb;color:#374151}
 .s-open{background:#fde2e2;color:#9b1c1c}
 .s-resolved{background:#dcfce7;color:#166534}
 .detail{background:#f8fafc;border:1px solid #dbe3ec;border-radius:8px;
   padding:14px;margin-top:12px;font-size:13px}
 .detail h3{margin:0 0 8px} .kv{display:grid;grid-template-columns:180px 1fr;
   gap:3px 10px} .kv .k{color:#5a6b7f}
 .hist{margin-top:10px;border-top:1px dashed #cbd5e1;padding-top:8px}
 .hist .ev{padding:4px 0;font-size:12px;color:#334155}
 button.act{border:0;border-radius:6px;padding:7px 14px;cursor:pointer;
   font-size:13px;font-weight:600}
 .resolve{background:#166534;color:#fff} .reopen{background:#9b1c1c;color:#fff}
 .mono{font-family:ui-monospace,monospace}
 .raw{white-space:pre-wrap;word-break:break-all;background:#f1f5f9;
   padding:6px;border-radius:4px;font-size:12px}
 .muted{color:#5a6b7f;font-size:12px}
</style></head><body>
<header><h1>Payment Reconciliation &mdash; Exception Workbench</h1>
<div class="sub">Task 9 &middot; local only &middot; resolutions persist across reruns</div>
</header><main>
<div id="banner"></div>
<div class="cards" id="cards"></div>
<div class="tabs">
 <button id="tab-exc" class="active" onclick="showTab('exc')">Exceptions</button>
 <button id="tab-rej" onclick="showTab('rej')">Rejected rows (ingestion)</button>
 <button id="tab-rep" onclick="showTab('rep')">Daily report</button>
</div>
<div class="panel" id="panel-exc">
 <div style="margin-bottom:10px">
  <select id="f-type" onchange="renderExc()"><option value="">all types</option></select>
  <select id="f-status" onchange="renderExc()">
   <option value="">all statuses</option><option value="open">open</option>
   <option value="resolved">resolved</option></select>
  <input type="text" id="f-q" placeholder="search txn / reference / id"
   oninput="renderExc()" style="width:240px">
  <span class="muted" id="exc-count"></span>
 </div>
 <div style="max-height:420px;overflow:auto">
 <table><thead><tr><th>Exception</th><th>Type</th><th>Txn</th>
  <th>Currency</th><th>At risk</th><th>Status</th></tr></thead>
  <tbody id="exc-body"></tbody></table></div>
 <div id="exc-detail"></div>
</div>
<div class="panel" id="panel-rej" style="display:none">
 <p class="muted">Rows the ingestion pipeline could not read. Each is shown
 with its full raw data and the exact reason it was rejected. These rows
 never reached the matcher.</p>
 <div id="rej-body"></div>
</div>
<div class="panel" id="panel-rep" style="display:none"><div id="rep-body"></div></div>
</main>
<script>
let DATA=null, SEL=null;
const esc=s=>String(s??'').replace(/[&<>"']/g,
 c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const amt=(minor,dec)=>{if(minor==null)return'-';const neg=minor<0;
 minor=Math.abs(minor);const f=10**dec;
 return (neg?'-':'')+Math.floor(minor/f)+(dec?'.'+String(minor%f).padStart(dec,'0'):'');};
function showTab(t){for(const k of ['exc','rej','rep']){
 document.getElementById('panel-'+k).style.display=k===t?'':'none';
 document.getElementById('tab-'+k).classList.toggle('active',k===t);}}
async function load(){const r=await fetch('/api/data');DATA=await r.json();
 renderBanner();renderCards();renderFilters();renderExc();renderRej();renderRep();}
function renderBanner(){const n=DATA.rejected.length;
 document.getElementById('banner').innerHTML=n?
 `<div class="banner">&#9888;&#65039; <b>${n} row(s) rejected by ingestion.</b>
  They were quarantined with full raw data and a reason &mdash;
  <a onclick="showTab('rej')">review rejected rows</a>.</div>`:'';}
function renderCards(){const s=DATA.summary,c=document.getElementById('cards');
 const items=[['Ledger rows',s.inputs.ledger_rows],
  ['Matched',s.matched.total],['Fuzzy matches',s.matched.fuzzy],
  ['Exceptions',s.exceptions_total],
  ['Open',DATA.exceptions.filter(e=>e.status==='open').length],
  ['Resolved',DATA.exceptions.filter(e=>e.status==='resolved').length]];
 c.innerHTML=items.map(([l,n])=>
  `<div class="card"><div class="n">${Number(n).toLocaleString()}</div>
   <div class="l">${l}</div></div>`).join('');}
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
// Event delegation: ids live in data attributes (HTML-escaped, read back via
// dataset), never inside inline JS strings — no JS-context injection.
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
  `<div class="ev"><b>${esc(h.action)}</b> &middot; ${esc(h.at)}
   &middot; reason: ${esc(h.reason||'-')}</div>`).join('')||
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
  `<div class="detail"><h3>${esc(r.file)} &middot; line ${r.line_number}
    &middot; <span class="tag t-missing">${esc(r.rule_failed)}</span></h3>
   <div class="kv"><div class="k">Record id</div><div class="mono">${esc(r.record_id||'<none>')}</div>
   <div class="k">Reason</div><div>${esc(r.reason)}</div></div>
   <div class="k muted" style="margin-top:6px">Full raw row</div>
   <div class="raw mono">${esc(JSON.stringify(r.raw_row))}</div></div>`).join('')
 ||'<p class="muted">No rejected rows.</p>';}
function renderRep(){const s=DATA.summary;
 let h=`<h3>Matched ${s.matched.total.toLocaleString()}
  (exact ${s.matched.exact.toLocaleString()}, fuzzy ${s.matched.fuzzy})</h3>
  <table><thead><tr><th>Currency</th><th>Expected</th><th>Settled gross</th>
  <th>Matched value</th><th>Unmatched value</th><th>Money at risk</th>
  <th>Delayed (late)</th></tr></thead><tbody>`;
 for(const [code,c] of Object.entries(s.per_currency)){
  h+=`<tr><td>${code}</td><td>${amt(c.ledger_expected_minor,c.decimals)}</td>
   <td>${amt(c.settled_gross_minor,c.decimals)}</td>
   <td>${amt(c.matched_expected_minor,c.decimals)}</td>
   <td>${amt(c.unmatched_ledger_minor,c.decimals)}</td>
   <td><b>${amt(c.money_at_risk_minor,c.decimals)}</b></td>
   <td>${amt(c.late_delayed_minor,c.decimals)}</td></tr>`;}
 h+='</tbody></table><p class="muted">Full report: output/daily_report.md</p>';
 document.getElementById('rep-body').innerHTML=h;}
load();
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
                self._send(200, PAGE, "text/html")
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