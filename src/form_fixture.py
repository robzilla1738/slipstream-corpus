import json

FORM_PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Slipstream Change Order Intake</title>
<style>
:root{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#202936;background:#f2f4f8}body{margin:0;padding:26px}.app{max-width:820px;margin:auto;background:white;border:1px solid #cbd4df;border-radius:12px;padding:24px;box-shadow:0 8px 24px #7d899933}h1{font-size:22px;margin:0 0 4px}.sub{color:#687589;font-size:13px;margin-bottom:20px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}label{display:flex;flex-direction:column;font-size:12px;font-weight:650;color:#4d5a70;gap:6px}input,select,textarea{font:inherit;font-size:14px;padding:8px;border:1px solid #aab6c7;border-radius:6px;background:white}textarea{grid-column:1/3;min-height:92px}.prio{grid-column:1/3;display:flex;gap:12px;align-items:center}.prio span{font-size:12px;font-weight:650;color:#4d5a70}.prio label{display:flex;flex-direction:row;align-items:center;gap:5px;font-weight:500}.actions{grid-column:1/3;display:flex;gap:10px;justify-content:flex-end}button{font-size:14px;border:1px solid #1c63b7;background:#2174d4;color:white;border-radius:7px;padding:8px 14px}button.secondary{background:white;color:#24557f;border-color:#8fa7c3}.error{grid-column:1/3;min-height:20px;color:#a12626;font-weight:650}.modal-back{position:fixed;inset:0;background:#14202b88;display:none;align-items:center;justify-content:center}.modal{width:430px;background:white;border-radius:10px;padding:20px;box-shadow:0 15px 40px #0008}.modal h2{font-size:18px;margin:0 0 10px}.modal p{font-size:14px;color:#49566b}.modal .buttons{display:flex;justify-content:flex-end;gap:10px}.small{font-size:11px;color:#778397;margin-top:14px}</style>
</head><body><div class="app">
<h1>Change Order Intake</h1><div class="sub">Synthetic project-management form fixture</div>
<form id="form" class="grid" onsubmit="return false">
<label>Discipline<select id="co-trade" data-control="co-trade" aria-label="Discipline"><option value="">Choose…</option></select></label>
<label>Amount<input id="co-amount" data-control="co-amount" aria-label="Amount" placeholder="12500"></label>
<div class="prio"><span>Priority</span><label><input type="radio" name="priority" value="Low" data-control="priority-low"> Low</label><label><input type="radio" name="priority" value="Normal" data-control="priority-normal"> Normal</label><label><input type="radio" name="priority" value="High" data-control="priority-high"> High</label><label><input type="radio" name="priority" value="Critical" data-control="priority-critical"> Critical</label></div>
<label>Needed by<input id="co-date" data-control="co-date" aria-label="Needed by" type="date"></label>
<label>Cost code<input id="co-code" data-control="co-code" aria-label="Cost code" placeholder="03-300"></label>
<textarea id="co-description" data-control="co-description" aria-label="Description" placeholder="Describe the scope"></textarea>
<div class="error" id="error" aria-live="polite"></div>
<div class="actions"><button type="button" class="secondary" data-control="draft-button" id="draft">Save draft</button><button type="button" data-control="submit-button" id="submit">Submit change order</button></div>
</form><div class="small">Fixture seed <span id="seed"></span>; all records are synthetic.</div></div>
<div class="modal-back" id="modalback"><div class="modal" role="dialog" aria-label="Confirm submission"><h2>Confirm change order</h2><p id="summary"></p><div class="buttons"><button class="secondary" data-control="cancel-modal" id="cancel">Go back</button><button data-control="confirm-button" id="confirm">Confirm submission</button></div></div></div>
<script>
const BOOT=__BOOT_JSON__;document.getElementById('seed').textContent=BOOT.seed;document.querySelector('.sub').textContent+=' · episode '+BOOT.episode;
for(const x of BOOT.trades) document.getElementById('co-trade').insertAdjacentHTML('beforeend',`<option>${x}</option>`);
const el=id=>document.getElementById(id);const back=el('modalback');if(BOOT.initial){for(const [k,v] of Object.entries(BOOT.initial.values||{})){if(el(k))el(k).value=v}if(BOOT.initial.priority){const r=document.querySelector(`input[name=priority][value="${BOOT.initial.priority}"]`);if(r)r.checked=true}}
function prio(){const x=document.querySelector('input[name=priority]:checked');return x?x.value:''}
function payload(){return {episode:BOOT.episode,seed:BOOT.seed,trade:el('co-trade').value,amount:el('co-amount').value,priority:prio(),date:el('co-date').value,code:el('co-code').value,description:el('co-description').value}}
function valid(p){return p.trade&&p.amount&&p.priority&&p.date&&p.code&&p.description}
el('submit').addEventListener('click',()=>{const p=payload();if(!valid(p)){el('error').textContent='Complete every required field before submitting.';return}el('error').textContent='';el('summary').textContent=`${p.priority} ${p.trade} change order for $${p.amount}, needed by ${p.date}.`;setTimeout(()=>{back.style.display='flex'},120+(BOOT.seed%180))});
el('cancel').addEventListener('click',()=>{back.style.display='none'});
el('confirm').addEventListener('click',async()=>{const res=await fetch('/api/change-order',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload())});const body=await res.json();if(body.ok){back.style.display='none';el('error').style.color='#1b6b39';el('error').textContent=`Submitted ${body.change_order_id}`}});
</script></body></html>"""


def render_form_page(task):
    boot = {"seed": task["seed"], "episode": task["episode_id"], "trades": task["trades"], "initial": task.get("initial") or {}}
    return FORM_PAGE.replace("__BOOT_JSON__", json.dumps(boot, separators=(",", ":"))).encode("utf-8")
