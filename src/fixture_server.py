import csv
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from util import PROJECT_ROOT, write_bytes_atomic, utc_now
from form_fixture import render_form_page
from grid_fixture import render_grid_page
from invoice_fixture import render_invoice_page
from ops_fixture import render_ops_page
from cross_fixture import render_cross_page

TRADES = ["Electrical", "Plumbing", "HVAC", "Framing", "Concrete"]
STATUSES = ["Overdue", "Pending", "Approved", "Draft"]

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Slipstream Project Register</title>
<style>
:root{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#1e2733;background:#eef2f7}
body{margin:0;padding:28px}.app{max-width:1100px;margin:auto;background:white;border:1px solid #ccd5df;border-radius:12px;box-shadow:0 8px 24px #9aa8b533;padding:22px}
h1{font-size:22px;margin:0 0 6px}.sub{color:#637083;font-size:13px;margin-bottom:18px}.toolbar{display:flex;gap:12px;align-items:end;flex-wrap:wrap;padding:12px;background:#f7f9fc;border:1px solid #dce3ec;border-radius:9px}
label{display:flex;flex-direction:column;font-size:12px;font-weight:650;color:#4c5a6d;gap:5px}select,input{font-size:14px;padding:7px 9px;border:1px solid #aeb9c8;border-radius:6px;background:white;min-width:150px}button{font-size:14px;border:1px solid #1c63b7;background:#2174d4;color:white;border-radius:7px;padding:8px 13px;cursor:pointer}button.secondary{background:white;color:#24557f;border-color:#8fa7c3}button:disabled{background:#94a6b8;border-color:#94a6b8;cursor:default}table{border-collapse:collapse;width:100%;margin-top:18px;font-size:13px}th{background:#eaf0f7;text-align:left;color:#3c4b60}th,td{padding:8px;border-bottom:1px solid #e2e7ee}tr.overdue td.status{color:#a72424;font-weight:700}tr.pending td.status{color:#965d00}.meta{margin-left:auto;font-size:12px;color:#6b7787;align-self:center}#toast{min-height:22px;margin-top:12px;color:#1b6b39;font-weight:650}.small{font-size:11px;color:#778397;margin-top:16px}
</style></head><body><div class="app">
<h1>Project Submittal Register</h1><div class="sub">Synthetic construction project control fixture</div>
<div class="toolbar">
<label>Discipline<select id="trade" data-control="trade-filter" aria-label="Discipline"><option value="All">All</option></select></label>
<label>Status<select id="status" data-control="status-filter" aria-label="Status"><option value="All">All</option></select></label>
<label>Search<input id="search" data-control="search-input" aria-label="Search" placeholder="title or ID"></label>
<button id="export" data-control="export-button">Export CSV</button>
<button id="reset" data-control="reset-button" class="secondary">Reset filters</button>
<div class="meta" id="count"></div>
</div>
<table aria-label="Submittals"><thead><tr><th>ID</th><th>Title</th><th>Discipline</th><th>Status</th><th>Updated</th><th>Amount</th></tr></thead><tbody id="rows"></tbody></table>
<div id="toast" aria-live="polite"></div><div class="small">Fixture seed <span id="seed"></span>; all records are synthetic.</div>
</div><script>
const BOOT = __BOOT_JSON__;
const rows = BOOT.rows;
document.getElementById('seed').textContent = BOOT.seed;document.querySelector('.sub').textContent += ' · episode '+BOOT.episode;
for (const x of BOOT.trades) document.getElementById('trade').insertAdjacentHTML('beforeend', `<option>${x}</option>`);
for (const x of BOOT.statuses) document.getElementById('status').insertAdjacentHTML('beforeend', `<option>${x}</option>`);
function visibleRows(){const s=selected();return rows.filter(r=>(s.trade==='All'||r.trade===s.trade)&&(s.status==='All'||r.status===s.status)&&(!s.search||(r.title+' '+r.id).toLowerCase().includes(s.search)))}
function render(){const v=visibleRows();document.getElementById('rows').innerHTML=v.map(r=>`<tr class="${r.status.toLowerCase()}" data-row-id="${r.id}"><td>${r.id}</td><td>${r.title}</td><td>${r.trade}</td><td class="status">${r.status}</td><td>${r.updated}</td><td>${r.amount}</td></tr>`).join('');document.getElementById('count').textContent=`${v.length} of ${rows.length} shown`;}
async function exportCsv(){const s=selected();const ids=visibleRows().map(r=>r.id);const res=await fetch('/api/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({episode:BOOT.episode,seed:BOOT.seed,trade:s.trade,status:s.status,search:s.search,row_ids:ids})});const body=await res.json();document.getElementById('toast').textContent=body.ok?`Exported ${body.count} rows`:'Export failed';}
function resetFilters(){tradeEl.value='All';statusEl.value='All';searchEl.value='';document.getElementById('toast').textContent='';render()}
const tradeEl=document.getElementById('trade'),statusEl=document.getElementById('status'),searchEl=document.getElementById('search'),exportEl=document.getElementById('export'),resetEl=document.getElementById('reset');
function selected(){return {trade:tradeEl.value,status:statusEl.value,search:searchEl.value.trim().toLowerCase()}}
tradeEl.addEventListener('change',render);statusEl.addEventListener('change',render);searchEl.addEventListener('input',render);exportEl.addEventListener('click',exportCsv);resetEl.addEventListener('click',resetFilters);render();
</script></body></html>"""


def render_page(task: dict) -> bytes:
    boot = {
        "seed": task["seed"],
        "episode": task["episode_id"],
        "rows": task["rows"],
        "trades": TRADES,
        "statuses": STATUSES,
    }
    html = PAGE.replace("__BOOT_JSON__", json.dumps(boot, separators=(",", ":")))
    return html.encode("utf-8")


class FixtureState:
    def __init__(self, root=None):
        self.root = Path(root or PROJECT_ROOT / "state" / "fixture_server")
        self.export_dir = self.root / "exports"
        self.journal_path = self.root / "journal.jsonl"
        self.lock = threading.Lock()
        self.tasks = {}
        self.export_dir.mkdir(parents=True, exist_ok=True)

    def register_task(self, task: dict):
        self.tasks[task["episode_id"]] = task

    def write_change_order(self, payload: dict):
        episode = payload["episode"]
        if episode not in self.tasks:
            return {"ok": False, "error": "unknown_episode"}
        path = self.export_dir / f"{episode}-change-order.json"
        body = json.dumps(payload, sort_keys=True, indent=2).encode("utf-8")
        write_bytes_atomic(path, body)
        rec = {"ts": utc_now(), "episode": episode, "path": str(path), "request": payload, "kind": "change_order"}
        with self.lock, open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return {"ok": True, "change_order_id": f"CO-{payload.get('seed', 0):06d}", "path": str(path)}

    def write_ops_submission(self, payload: dict):
        episode = payload["episode"]
        if episode not in self.tasks:
            return {"ok": False, "error": "unknown_episode"}
        path = self.export_dir / f"{episode}-ops-submission.json"
        write_bytes_atomic(path, json.dumps(payload, sort_keys=True, indent=2).encode("utf-8"))
        rec = {"ts": utc_now(), "episode": episode, "path": str(path), "request": payload, "kind": "ops_submission"}
        with self.lock, open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return {"ok": True, "receipt_id": f"OP-{payload.get('seed', 0):06d}", "path": str(path)}

    def write_invoice_approval(self, payload: dict):
        episode = payload["episode"]
        if episode not in self.tasks:
            return {"ok": False, "error": "unknown_episode"}
        path = self.export_dir / f"{episode}-invoice-approval.json"
        write_bytes_atomic(path, json.dumps(payload, sort_keys=True, indent=2).encode("utf-8"))
        rec = {"ts": utc_now(), "episode": episode, "path": str(path), "request": payload, "kind": "invoice_approval"}
        with self.lock, open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return {"ok": True, "approval_id": f"AP-{payload.get('seed', 0):06d}", "path": str(path)}

    def write_grid_save(self, payload: dict):
        episode = payload["episode"]
        if episode not in self.tasks:
            return {"ok": False, "error": "unknown_episode"}
        path = self.export_dir / f"{episode}-grid-save.json"
        row_path = self.export_dir / f"{episode}-{payload.get('row_id', 'unknown')}-grid-save.json"
        body = json.dumps(payload, sort_keys=True, indent=2).encode("utf-8")
        write_bytes_atomic(path, body)
        write_bytes_atomic(row_path, body)
        rec = {"ts": utc_now(), "episode": episode, "path": str(path), "row_path": str(row_path), "request": payload, "kind": "grid_save"}
        with self.lock, open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return {"ok": True, "path": str(path)}

    def write_export(self, payload: dict):
        episode = payload["episode"]
        task = self.tasks.get(episode)
        if not task:
            return {"ok": False, "error": "unknown_episode"}
        rows_by_id = {r["id"]: r for r in task["rows"]}
        rows = [rows_by_id[x] for x in payload.get("row_ids", []) if x in rows_by_id]
        path = self.export_dir / f"{episode}.csv"
        import io
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=["id", "title", "trade", "status", "updated", "amount"])
        writer.writeheader()
        writer.writerows(rows)
        write_bytes_atomic(path, buf.getvalue().encode("utf-8"))
        rec = {"ts": utc_now(), "episode": episode, "path": str(path), "count": len(rows), "request": payload}
        with self.lock, open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return {"ok": True, "count": len(rows), "path": str(path)}


def make_handler(state: FixtureState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, body: bytes, status=200, ctype="text/html; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/health":
                self._send(b'{"ok":true}', ctype="application/json")
                return
            if parsed.path == "/":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_page(task))
                return
            if parsed.path == "/form":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_form_page(task))
                return
            if parsed.path == "/ops":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_ops_page(task))
                return
            if parsed.path == "/invoice":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_invoice_page(task))
                return
            if parsed.path == "/grid":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_grid_page(task))
                return
            if parsed.path == "/cross":
                episode = qs.get("episode", [""])[0]
                task = state.tasks.get(episode)
                if not task:
                    self._send(b"unknown episode", status=404, ctype="text/plain")
                    return
                self._send(render_cross_page(task))
                return
            self._send(b"not found", status=404, ctype="text/plain")

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path not in ("/api/export", "/api/change-order", "/api/grid-save", "/api/invoice-approval", "/api/ops-submit"):
                self._send(b"not found", status=404, ctype="text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if parsed.path == "/api/export":
                    result = state.write_export(payload)
                elif parsed.path == "/api/change-order":
                    result = state.write_change_order(payload)
                elif parsed.path == "/api/grid-save":
                    result = state.write_grid_save(payload)
                elif parsed.path == "/api/invoice-approval":
                    result = state.write_invoice_approval(payload)
                else:
                    result = state.write_ops_submission(payload)
                self._send(json.dumps(result).encode("utf-8"), status=200 if result.get("ok") else 400, ctype="application/json")
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"), status=500, ctype="application/json")

    return Handler


def start_server(state: FixtureState = None, port: int = 0):
    state = state or FixtureState()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, name="slipstream-fixture", daemon=True)
    thread.start()
    return server, state, server.server_address[1]
