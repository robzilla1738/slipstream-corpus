import json

GRID_PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Slipstream RFI Grid</title>
<style>
:root{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#202936;background:#f4f6f9}body{margin:0;padding:24px}.app{max-width:1080px;margin:auto;background:white;border:1px solid #ccd5df;border-radius:12px;padding:22px;box-shadow:0 8px 24px #7d899933}h1{font-size:22px;margin:0 0 4px}.sub{color:#687589;font-size:13px;margin-bottom:18px}.bar{display:flex;align-items:end;gap:12px;background:#f7f9fc;border:1px solid #dce3ec;border-radius:9px;padding:12px;margin-bottom:14px}label{display:flex;flex-direction:column;font-size:12px;font-weight:650;color:#4d5a70;gap:5px}input,select{font:inherit;font-size:13px;padding:7px;border:1px solid #aab6c7;border-radius:6px;background:white}button{font-size:13px;border:1px solid #1c63b7;background:#2174d4;color:white;border-radius:6px;padding:7px 11px}table{border-collapse:collapse;width:100%;font-size:13px}th{background:#eaf0f7;text-align:left;color:#3c4b60}th,td{padding:7px;border-bottom:1px solid #e2e7ee}.note{width:190px}.status{width:105px}#toast{min-height:22px;margin-top:12px;color:#1b6b39;font-weight:650}.small{font-size:11px;color:#778397;margin-top:12px}.meta{margin-left:auto;font-size:12px;color:#6b7787}</style>
</head><body><div class="app"><h1>RFI Coordination Grid</h1><div class="sub">Synthetic editable register fixture</div>
<div class="bar"><label>Find row<input id="grid-search" data-control="grid-search" aria-label="Find row" placeholder="RFI id or title"></label><div class="meta" id="count"></div></div>
<table aria-label="RFI rows"><thead><tr><th>ID</th><th>Title</th><th>Discipline</th><th>Status</th><th>Note</th><th></th></tr></thead><tbody id="rows"></tbody></table><div id="toast" aria-live="polite"></div><div class="small">Fixture seed <span id="seed"></span>; all rows are synthetic.</div></div>
<script>
const BOOT=__BOOT_JSON__;document.getElementById('seed').textContent=BOOT.seed;document.querySelector('.sub').textContent+=' · episode '+BOOT.episode;const tbody=document.getElementById('rows');
for(const r of BOOT.rows){const opts=BOOT.statuses.map(s=>'<option '+(s===r.status?'selected':'')+'>'+s+'</option>').join('');tbody.insertAdjacentHTML('beforeend',`<tr data-row-id="${r.id}" data-title="${r.title.toLowerCase()}"><td>${r.id}</td><td>${r.title}</td><td>${r.trade}</td><td><select class="status" data-control="status-${r.id}" aria-label="Status ${r.id}">${opts}</select></td><td><input class="note" data-control="note-${r.id}" aria-label="Note ${r.id}" value="${r.note}"></td><td><button data-control="save-${r.id}" data-row="${r.id}">Save</button></td></tr>`)}
const search=document.getElementById('grid-search');function render(){const q=search.value.trim().toLowerCase();let n=0;for(const tr of document.querySelectorAll('#rows tr')){const show=!q||tr.dataset.rowId.toLowerCase().includes(q)||tr.dataset.title.includes(q);tr.style.display=show?'':'none';if(show)n++}document.getElementById('count').textContent=`${n} of ${BOOT.rows.length} shown`}search.addEventListener('input',render);render();
for(const b of document.querySelectorAll('button[data-row]'))b.addEventListener('click',async()=>{const id=b.dataset.row;const payload={episode:BOOT.episode,seed:BOOT.seed,row_id:id,status:document.querySelector(`[data-control='status-${id}']`).value,note:document.querySelector(`[data-control='note-${id}']`).value};const res=await fetch('/api/grid-save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const body=await res.json();document.getElementById('toast').textContent=body.ok?`Saved ${id}`:'Save failed'});
</script></body></html>"""


def render_grid_page(task):
    boot = {"seed": task["seed"], "episode": task["episode_id"], "rows": task["rows"], "statuses": task["statuses"]}
    return GRID_PAGE.replace("__BOOT_JSON__", json.dumps(boot, separators=(",", ":"))).encode("utf-8")
