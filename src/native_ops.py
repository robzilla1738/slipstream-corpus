import json
import random
import subprocess
import time
import traceback
from pathlib import Path

from native_textedit import capture_screen, osascript, require_osascript
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic

APP_SOURCE = PROJECT_ROOT / "fixtures" / "native" / "NativeOps.swift"
APP_BINARY = PROJECT_ROOT / "state" / "native-ops-bin" / "NativeOps"
GLOBAL_CONTROL_CACHE = {}

ASSETS = ["Pump P-101", "Air handler AHU-4", "Generator G-2", "Boiler B-7", "Lift L-12", "Compressor C-3"]
TECHS = ["A. Rivera", "M. Chen", "S. Patel", "J. Okafor", "L. Brooks"]
LOCATIONS = ["Level B1", "Level 1", "Level 2", "Roof", "Yard", "Warehouse"]
EMPLOYEES = ["E. Brooks", "J. Smith", "N. Garcia", "R. Patel", "S. Wong"]
ACCOUNTS = ["100-Operations", "210-Capital", "305-Maintenance", "420-Project", "510-Contingency"]
VENDORS = ["Northstar Electric", "Beacon Plumbing", "Summit HVAC", "Ironclad Supply", "Canyon Materials"]


def ensure_ops_binary():
    APP_BINARY.parent.mkdir(parents=True, exist_ok=True)
    if APP_BINARY.exists() and APP_BINARY.stat().st_mtime >= APP_SOURCE.stat().st_mtime:
        return APP_BINARY
    proc = subprocess.run(["swiftc", str(APP_SOURCE), "-o", str(APP_BINARY), "-framework", "Cocoa"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError("NativeOps compile failed: " + proc.stderr.decode("utf-8", "replace")[-1000:])
    return APP_BINARY


def slug(value):
    return "".join(c.lower() if c.isalnum() else "-" for c in str(value)).strip("-")


def fld(key, label, typ, options=None, initial="", initial_bool=False):
    return {"key": key, "label": label, "type": typ, "options": options or [], "initial": initial, "initial_bool": initial_bool}


WORKFLOWS = {
    "native_maintenance_window": {
        "title": "Native Maintenance Planner", "submit": "Create maintenance window",
        "fields": [fld("asset", "Asset", "text"), fld("technician", "Technician", "text"), fld("date", "Start date", "text"), fld("priority", "Priority", "radio", ["Routine", "Urgent", "Critical"]), fld("access_note", "Access note", "text")],
    },
    "native_inventory_adjustment": {
        "title": "Native Inventory Adjustment", "submit": "Post adjustment",
        "fields": [fld("item", "Item", "text"), fld("counted", "Counted quantity", "text"), fld("reason", "Variance reason", "radio", ["Miscount", "Damage", "Transfer"]), fld("note", "Inventory note", "text")],
    },
    "native_safety_permit": {
        "title": "Native Safety Permit", "submit": "Issue permit",
        "fields": [fld("location", "Location", "text"), fld("crew", "Crew lead", "text"), fld("date", "Permit date", "text"), fld("risk", "Risk level", "radio", ["Low", "Medium", "High"]), fld("barricaded", "Area barricaded", "checkbox")],
    },
    "native_equipment_checkout": {
        "title": "Native Equipment Checkout", "submit": "Record checkout",
        "fields": [fld("equipment", "Equipment", "text"), fld("borrower", "Borrower", "text"), fld("return_date", "Return date", "text"), fld("condition", "Condition", "radio", ["Good", "Worn", "Inspect"]), fld("accessories", "Accessories complete", "checkbox")],
    },
    "native_budget_transfer": {
        "title": "Native Budget Transfer", "submit": "Approve transfer",
        "fields": [fld("from_account", "From account", "text"), fld("to_account", "To account", "text"), fld("amount", "Amount", "text"), fld("effective_date", "Effective date", "text"), fld("justification", "Justification", "text")],
    },
    "native_access_review": {
        "title": "Native Access Review", "submit": "Record access review",
        "fields": [fld("user", "User", "text"), fld("system", "System", "text"), fld("review_date", "Review date", "text"), fld("decision", "Decision", "radio", ["Approve", "Modify", "Revoke"]), fld("notes", "Review note", "text")],
    },
    "native_quality_checklist": {
        "title": "Native Quality Checklist", "submit": "Submit inspection",
        "fields": [fld("area", "Area", "text"), fld("inspector", "Inspector", "text"), fld("result", "Result", "radio", ["Pass", "Notes", "Fail"]), fld("measurements", "Measurements checked", "checkbox"), fld("photos", "Photos attached", "checkbox"), fld("notes", "Inspection note", "text")],
    },
    "native_purchase_request": {
        "title": "Native Purchase Request", "submit": "Submit purchase request",
        "fields": [fld("vendor", "Vendor", "text"), fld("item", "Item", "text"), fld("quantity", "Quantity", "text"), fld("account", "Budget account", "text"), fld("urgency", "Urgency", "radio", ["Standard", "Expedite", "Emergency"]), fld("needed", "Needed date", "text")],
    },
}


def choose(seq, seed, offset=0):
    return seq[(seed + offset) % len(seq)]


def generate_native_ops_task(workflow, seed, episode_id=None):
    rng = random.Random(seed + 77)
    spec_template = WORKFLOWS[workflow]
    episode_id = episode_id or f"nativeops-{workflow.replace('native_','').replace('_','')}-{seed:08x}"
    date = f"2026-{1 + seed % 12:02d}-{1 + (seed * 7) % 28:02d}"
    later = f"2026-{1 + (seed + 2) % 12:02d}-{1 + (seed * 5 + 4) % 28:02d}"
    if workflow == "native_maintenance_window":
        values = {"asset": choose(ASSETS, seed, 1), "technician": choose(TECHS, seed, 2), "date": date, "priority": ["Routine", "Urgent", "Critical"][(seed//3)%3], "access_note": rng.choice(["Coordinate roof access.", "Use lockout tagout.", "Security escort required."])}
        instruction = f"In the native maintenance planner, create a window for {values['asset']} on {date}. Assign {values['technician']}, set {values['priority'].lower()} priority, and enter the access note: {values['access_note']}"
    elif workflow == "native_inventory_adjustment":
        values = {"item": rng.choice(["copper fittings", "anchor bolts", "filter media", "junction boxes"]), "counted": str(5+(seed*7)%150), "reason": ["Miscount", "Damage", "Transfer"][(seed//4)%3], "note": rng.choice(["Count verified twice.", "Damaged units segregated.", "Transfer posted late."])}
        instruction = f"In the native inventory app, post an adjustment for {values['item']} with counted quantity {values['counted']}, reason {values['reason'].lower()}, and note: {values['note']}"
    elif workflow == "native_safety_permit":
        values = {"location": choose(LOCATIONS, seed, 2), "crew": choose(TECHS, seed, 3), "date": date, "risk": ["Low", "Medium", "High"][(seed//3)%3], "barricaded": True}
        instruction = f"In the native safety permit app, issue a {values['risk'].lower()}-risk permit for {values['location']} on {date}. Crew lead {values['crew']}; confirm the area is barricaded."
    elif workflow == "native_equipment_checkout":
        values = {"equipment": rng.choice(["rotary laser", "torque wrench", "core drill", "inspection camera"]), "borrower": choose(EMPLOYEES, seed, 1), "return_date": later, "condition": ["Good", "Worn", "Inspect"][(seed//4)%3], "accessories": True}
        instruction = f"In the native equipment checkout app, record checkout of the {values['equipment']} to {values['borrower']} returning {later}; condition {values['condition'].lower()} and accessories complete."
    elif workflow == "native_budget_transfer":
        values = {"from_account": choose(ACCOUNTS, seed, 1), "to_account": choose(ACCOUNTS, seed, 3), "amount": str(500+(seed*37)%45000), "effective_date": date, "justification": rng.choice(["Cover approved scope transfer.", "Align revised procurement plan.", "Move unused contingency."])}
        if values["to_account"] == values["from_account"]: values["to_account"] = choose(ACCOUNTS, seed, 4)
        instruction = f"In the native budget transfer app, approve ${values['amount']} from {values['from_account']} to {values['to_account']} effective {date}. Justification: {values['justification']}"
    elif workflow == "native_access_review":
        values = {"user": choose(EMPLOYEES, seed, 2), "system": rng.choice(["project controls", "document vault", "procurement portal"]), "review_date": date, "decision": ["Approve", "Modify", "Revoke"][(seed//3)%3], "notes": rng.choice(["Access matches assignment.", "Reduced after role change.", "Project access no longer needed."])}
        instruction = f"In the native access review app, record {values['decision'].lower()} for {values['user']} on {values['system']}, dated {date}. Note: {values['notes']}"
    elif workflow == "native_quality_checklist":
        values = {"area": choose(LOCATIONS, seed, 3), "inspector": choose(TECHS, seed, 1), "result": ["Pass", "Notes", "Fail"][(seed//5)%3], "measurements": True, "photos": True, "notes": rng.choice(["No open deficiencies.", "Sealant touch-up required.", "Fastener spacing correction needed."])}
        instruction = f"In the native quality checklist, inspect {values['area']} with inspector {values['inspector']}; check measurements and photos, result {values['result'].lower()}, note: {values['notes']}"
    elif workflow == "native_purchase_request":
        values = {"vendor": choose(VENDORS, seed, 2), "item": rng.choice(["fire-rated access panels", "pipe insulation", "LED retrofit kits", "high-efficiency filters"]), "quantity": str(2+(seed*3)%80), "account": choose(ACCOUNTS, seed, 4), "urgency": ["Standard", "Expedite", "Emergency"][(seed//5)%3], "needed": date}
        instruction = f"In the native purchase request app, request {values['quantity']} units of {values['item']} from {values['vendor']}. Charge {values['account']}, urgency {values['urgency'].lower()}, needed {date}."
    else:
        raise ValueError(workflow)
    fields = []
    for f in spec_template["fields"]:
        item = dict(f)
        desired = values.get(f["key"])
        if f["type"] == "radio":
            wrong = next((x for x in f["options"] if x != desired), f["options"][0])
            item["initial"] = wrong
        elif f["type"] == "checkbox":
            item["initial_bool"] = not bool(desired)
        else:
            item["initial"] = ""
        fields.append(item)
    return {"schema_version": "task.native_ops.v1", "episode_id": episode_id, "seed": seed, "workflow": workflow, "family": workflow, "primary_origin": "native_mac", "instruction": instruction, "title": spec_template["title"], "submit_label": spec_template["submit"], "fields": fields, "values": values, "leakage_group": f"{workflow}-seedgroup-{seed % 31}", "split_group": f"{workflow}-seed-{seed % 31}"}


def ax_eval(expr, timeout=5):
    return require_osascript('tell application "System Events" to tell process "NativeOps" to get ' + expr, timeout=timeout).strip()


def ax_exists(expr):
    try:
        return ax_eval("exists " + expr) == "true"
    except Exception:
        return False


def ax_click(expr):
    require_osascript('tell application "System Events" to tell process "NativeOps" to click ' + expr, timeout=5)


def ax_type(text):
    require_osascript('tell application "System Events" to keystroke ' + json.dumps(text), timeout=8)


def physical_click_expr(expr):
    pos = parse_pair(ax_eval("position of " + expr))
    size = parse_pair(ax_eval("size of " + expr))
    if not pos or not size:
        raise RuntimeError("cannot resolve click geometry")
    import Quartz
    point = Quartz.CGPointMake(pos[0] + size[0] / 2.0, pos[1] + size[1] / 2.0)
    for event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        event = Quartz.CGEventCreateMouseEvent(None, event_type, point, Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.035)


def parse_pair(text):
    try:
        a, b = [float(x.strip()) for x in text.split(",")[:2]]
        return a, b
    except Exception:
        return None


def control_exprs(task):
    mapping = {}
    text_index = 1
    radio_index = 1
    checkbox_index = 1
    for f in task["fields"]:
        if f["type"] == "text":
            mapping[f["key"]] = (f"text field {text_index} of window 1", "text field", f["label"])
            text_index += 1
        elif f["type"] == "radio":
            for opt in f["options"]:
                key = f["key"] + "-" + slug(opt)
                mapping[key] = (f"radio button {radio_index} of window 1", "radio button", opt)
                radio_index += 1
        elif f["type"] == "checkbox":
            mapping[f["key"]] = (f"checkbox {checkbox_index} of window 1", "checkbox", f["label"])
            checkbox_index += 1
    mapping["validate-button"] = (f'button "Validate entries" of window 1', "button", "Validate entries")
    mapping["submit-button"] = (f'button "{task["submit_label"]}" of window 1', "button", task["submit_label"])
    if ax_exists('window "Confirm native submission"'):
        mapping["confirm-button"] = ('button "Confirm submission" of window "Confirm native submission"', "button", "Confirm submission")
    return mapping


def control_box(expr, obs, cache_key):
    pair = GLOBAL_CONTROL_CACHE.get(cache_key)
    if pair is None:
        pos = parse_pair(ax_eval("position of " + expr))
        size = parse_pair(ax_eval("size of " + expr))
        pair = (pos, size)
        if pos and size:
            GLOBAL_CONTROL_CACHE[cache_key] = pair
    else:
        pos, size = pair
    if not pos or not size:
        return None
    sw, sh = obs.get("source_size_px") or obs["size_px"]
    ow, oh = obs["size_px"]
    sx, sy = ow / sw, oh / sh
    left, top = pos[0] * sx, pos[1] * sy
    width, height = size[0] * sx, size[1] * sy
    return [round(left, 3), round(top, 3), round(left + width, 3), round(top + height, 3)]


def native_ops_controls(obs, task):
    controls = []
    for key, (expr, role, label) in control_exprs(task).items():
        try:
            box = control_box(expr, obs, (task["workflow"], expr))
        except Exception:
            box = None
        if box:
            controls.append({"key": key, "ref": "no" + stable_hash(key)[:5], "role": role, "label": label, "box": box, "ax": expr})
    return controls


def read_state(state_dir):
    path = state_dir / "state.json"
    if not path.exists():
        return {"values": {}, "focused": "", "confirm_open": False}
    try:
        return json.loads(path.read_text())
    except Exception:
        return {"values": {}, "focused": "", "confirm_open": False}


def read_events(state_dir):
    path = state_dir / "events.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try: out.append(json.loads(line))
        except Exception: pass
    return out


def read_submission(state_dir):
    path = state_dir / "submission.json"
    if not path.exists():
        return None
    try: return json.loads(path.read_text())
    except Exception: return None


def planned_native_ops_actions(task):
    actions = []
    first_text = True
    for f in task["fields"]:
        desired = task["values"][f["key"]]
        if f["type"] == "text":
            if first_text:
                first_text = False
            else:
                actions.append({"op": "press_key", "key": "tab", "control": f["key"], "field": f["key"]})
            actions.append({"op": "type", "control": f["key"], "field": f["key"], "text": str(desired)})
        elif f["type"] == "radio":
            actions.append({"op": "click", "control": f["key"] + "-" + slug(desired), "field": f["key"], "value": desired})
        elif f["type"] == "checkbox":
            actions.append({"op": "click", "control": f["key"], "field": f["key"], "value": desired})
    actions.extend([{"op": "click", "control": "validate-button"}, {"op": "click", "control": "submit-button"}, {"op": "click", "control": "confirm-button"}, {"op": "report_result", "result": "submitted"}])
    return actions


def verify_native_ops(task, action, state, events, submission, focused_key=None):
    expected = observed = None; ok = False
    values = state.get("values") or {}
    if action["op"] == "press_key" and action.get("key") == "tab":
        key = action["field"]; expected = {"focused": key}; observed = {"focused": focused_key}; ok = focused_key == key
    elif action.get("field") and action["op"] == "click" and action["control"] == action.get("field") and not action.get("value"):
        key = action["field"]; expected = {"focused": key}; observed = {"focused": state.get("focused")}; ok = observed == expected
    elif action.get("field") and action["op"] == "type":
        key = action["field"]; expected = {key: action["text"]}; observed = {key: values.get(key)}; ok = observed == expected
    elif action.get("field"):
        key = action["field"]; expected = {key: action.get("value")}; observed = {key: values.get(key)}; ok = observed == expected
    elif action.get("control") == "validate-button":
        validates = [e for e in events if e.get("kind") == "validate"]
        expected = {"valid": True}; observed = {"valid": validates[-1].get("valid") if validates else None}; ok = observed == expected
    elif action.get("control") == "submit-button":
        expected = {"confirm_open": True}; observed = {"confirm_open": state.get("confirm_open")}; ok = observed == expected
    elif action.get("control") == "confirm-button":
        expected = {"submitted": True, "values": task["values"]}; observed = {"submission": submission}; ok = bool(submission) and submission.get("values") == task["values"]
    elif action["op"] == "report_result":
        expected = {"values": task["values"]}; observed = {"values": (submission or {}).get("values")}; ok = observed == expected
    return {"check": "native_ops_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"fixture_process": True}}


def collect_native_ops_episode(workflow, seed, episode_id=None):
    binary = ensure_ops_binary()
    task = generate_native_ops_task(workflow, seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / workflow / episode_id
    state_dir = PROJECT_ROOT / "state" / "native_ops" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    if state_dir.exists():
        import shutil; shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    spec = {"title": task["title"], "episode": episode_id, "state_dir": str(state_dir), "submit_label": task["submit_label"], "validate_label": "Validate entries", "fields": task["fields"]}
    spec_path = state_dir / "fixture-spec.json"
    write_json_atomic(spec_path, spec)
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False; proc = None
    try:
        proc = subprocess.Popen([str(binary), "--spec", str(spec_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.time() + 8
        while time.time() < deadline and not (state_dir / "state.json").exists():
            time.sleep(0.15)
        require_osascript('tell application "System Events" to tell process "NativeOps" to set frontmost to true', timeout=5)
        planned = planned_native_ops_actions(task)
        recent = []
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step)
            obs["controls"] = native_ops_controls(obs, task)
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            control_map = {c["key"]: c for c in obs["controls"]}
            if action.get("control") and action["control"] not in control_map:
                raise RuntimeError(f"missing control {action['control']}")
            dispatch_start = monotonic_ms()
            if action["op"] == "press_key" and action.get("key") == "tab":
                require_osascript('tell application "System Events" to key code 48', timeout=5)
            elif action.get("control"):
                ax_click(control_map[action["control"]]["ax"])
            if action["op"] == "type":
                ax_type(action["text"])
            time.sleep(0.16)
            dispatch_ms = monotonic_ms() - dispatch_start
            state = read_state(state_dir); events = read_events(state_dir); submission = read_submission(state_dir)
            focused_key = None
            if action["op"] == "press_key" and action.get("key") == "tab":
                try:
                    if ax_eval("focused of " + control_map[action["control"]]["ax"]) == "true":
                        focused_key = action["field"]
                except Exception:
                    pass
            check = verify_native_ops(task, action, state, events, submission, focused_key=focused_key)
            for _ in range(14):
                if check["step_verified"]:
                    break
                time.sleep(0.12)
                state = read_state(state_dir); events = read_events(state_dir); submission = read_submission(state_dir)
                check = verify_native_ops(task, action, state, events, submission, focused_key=focused_key)
            target = dict(action)
            if action.get("control"):
                target["ref"] = control_map[action["control"]]["ref"]
                target["control_key"] = action["control"]
            target.pop("control", None); target.pop("field", None)
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs},
                "target": target,
                "provenance": {"source_id": "generated:native_ops_fixture", "source_revision": "native_ops.v1", "primary_origin": "native_mac", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "workflow": workflow, "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "coverage": {"app_family": "native_operations_app", "skill": workflow, "difficulty": 3, "modality": "native_gui", "loading_behavior": "modal_confirmation", "correction_type": "incorrect_initial_control_state", "language": "en"}},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
            }
            decisions.append(rec)
            recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "key", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not check["step_verified"]: break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok: rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=2)
            except Exception: proc.kill()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {"family": task["family"], "workflow": workflow, "seed": seed, "instruction": task["instruction"], "leakage_group": task["leakage_group"], "split_group": task["split_group"]}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_native_ops_batch(workflow, episodes=3, start_seed=500000):
    results = []
    for i in range(episodes):
        seed = start_seed + i * 47
        try:
            results.append(collect_native_ops_episode(workflow, seed))
        except Exception as exc:
            results.append({"episode_id": f"nativeops-{workflow}-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    return {"workflow": workflow, "episodes": len(results), "ok_episodes": sum(1 for r in results if r.get("ok")), "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")), "results": results}
