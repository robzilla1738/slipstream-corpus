import json
import random
import subprocess
import time
import traceback

from fixture_server import FixtureState, start_server
from native_textedit import capture_screen, close_textedit_document, document_text, osascript, require_osascript, textedit_ax_state
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from feedback import execution_feedback, step_outcome
from webcollect import chrome_executable


CROSS_VARIANTS = {
    "browser_textedit_reference_update": {
        "family": "cross_app_browser_textedit_handoff",
        "kind": "placeholder",
        "instruction": "Copy the reference code shown in the browser into the TextEdit handoff note, save it, and leave the other lines unchanged. Cross-app bundle {seed}.",
    },
    "browser_textedit_reference_correction": {
        "family": "cross_app_browser_textedit_reference_correction",
        "kind": "correction",
        "instruction": "The TextEdit handoff note contains the wrong reference code. Replace it with the correct reference shown in the browser, save the note, and leave the other lines unchanged. Cross-app correction {seed}.",
    },
    "browser_textedit_status_completion": {
        "family": "cross_app_browser_textedit_status_completion",
        "kind": "status",
        "instruction": "Complete the TextEdit status line using both the reference code and owner shown in the browser, save the note, and leave the other lines unchanged. Cross-app status {seed}.",
    },
    "browser_textedit_closeout_note": {
        "family": "cross_app_browser_textedit_closeout_note",
        "kind": "closeout",
        "instruction": "Complete the TextEdit closeout note from the browser reference and owner, save it, and leave the other lines unchanged. Cross-app closeout {seed}.",
    },
    "browser_textedit_pair_transfer": {
        "family": "cross_app_browser_textedit_pair_transfer",
        "kind": "pair",
        "instruction": "Copy the browser reference code and owner as a pair into the TextEdit tracking note, save it, and leave the other lines unchanged. Cross-app pair transfer {seed}.",
    },
    "browser_textedit_multi_field_transfer": {
        "family": "cross_app_browser_textedit_multi_field_transfer",
        "kind": "multi_field",
        "instruction": "Copy the browser reference code, owner, and review date into the matching TextEdit placeholders, save the note, and leave the other lines unchanged. Cross-app multi-field transfer {seed}.",
    },
}


MULTI_TEMPLATE_VARIANTS = [
    ("browser_textedit_safety_briefing_transfer", "cross_app_browser_textedit_safety_briefing_transfer", "safety briefing", [("Owner", "PENDING-OWNER", "owner"), ("Reference code", "PENDING-CODE", "reference"), ("Review date", "PENDING-DATE", "review_date")], "Copy the browser owner, reference code, and review date into the TextEdit safety briefing in the shown order, save it, and leave the other lines unchanged. Cross-app safety briefing {seed}."),
    ("browser_textedit_equipment_release_transfer", "cross_app_browser_textedit_equipment_release_transfer", "equipment release", [("Reference code", "PENDING-CODE", "reference"), ("Review date", "PENDING-DATE", "review_date"), ("Owner", "PENDING-OWNER", "owner")], "Copy the browser reference code, review date, and owner into the TextEdit equipment release in the shown order, save it, and leave the other lines unchanged. Cross-app equipment release {seed}."),
    ("browser_textedit_access_review_transfer", "cross_app_browser_textedit_access_review_transfer", "access review", [("Owner", "PENDING-OWNER", "owner"), ("Reference code", "PENDING-CODE", "reference")], "Copy the browser owner and reference code into the TextEdit access review in the shown order, save it, and leave the other lines unchanged. Cross-app access review {seed}."),
    ("browser_textedit_maintenance_closeout_transfer", "cross_app_browser_textedit_maintenance_closeout_transfer", "maintenance closeout", [("Review date", "PENDING-DATE", "review_date"), ("Reference code", "PENDING-CODE", "reference"), ("Owner", "PENDING-OWNER", "owner")], "Copy the browser review date, reference code, and owner into the TextEdit maintenance closeout in the shown order, save it, and leave the other lines unchanged. Cross-app maintenance closeout {seed}."),
    ("browser_textedit_inspection_assignment_transfer", "cross_app_browser_textedit_inspection_assignment_transfer", "inspection assignment", [("Owner", "PENDING-OWNER", "owner"), ("Review date", "PENDING-DATE", "review_date"), ("Reference code", "PENDING-CODE", "reference")], "Copy the browser owner, review date, and reference code into the TextEdit inspection assignment in the shown order, save it, and leave the other lines unchanged. Cross-app inspection assignment {seed}."),
    ("browser_textedit_vendor_reference_transfer", "cross_app_browser_textedit_vendor_reference_transfer", "vendor reference", [("Reference code", "PENDING-CODE", "reference"), ("Owner", "PENDING-OWNER", "owner")], "Copy the browser reference code and owner into the TextEdit vendor reference in the shown order, save it, and leave the other lines unchanged. Cross-app vendor reference {seed}."),
    ("browser_textedit_compliance_review_transfer", "cross_app_browser_textedit_compliance_review_transfer", "compliance review", [("Review date", "PENDING-DATE", "review_date"), ("Owner", "PENDING-OWNER", "owner"), ("Reference code", "PENDING-CODE", "reference")], "Copy the browser review date, owner, and reference code into the TextEdit compliance review in the shown order, save it, and leave the other lines unchanged. Cross-app compliance review {seed}."),
    ("browser_textedit_quality_release_transfer", "cross_app_browser_textedit_quality_release_transfer", "quality release", [("Owner", "PENDING-OWNER", "owner"), ("Reference code", "PENDING-CODE", "reference"), ("Review date", "PENDING-DATE", "review_date")], "Copy the browser owner, reference code, and review date into the TextEdit quality release in the shown order, save it, and leave the other lines unchanged. Cross-app quality release {seed}."),
]
for key, family, doc_name, multi_fields, instruction in MULTI_TEMPLATE_VARIANTS:
    multi_fields = list(multi_fields)
    additions = []
    if len(multi_fields) == 2:
        additions = [("Location", "PENDING-LOCATION", "location"), ("Priority", "PENDING-PRIORITY", "priority")]
    elif len(multi_fields) == 3:
        additions = [("Location", "PENDING-LOCATION", "location")] if sum(key.encode()) % 2 == 0 else [("Priority", "PENDING-PRIORITY", "priority")]
    multi_fields.extend(additions)
    if additions:
        names = " and ".join(label.lower() for label, _, _ in additions)
        instruction += " Copy the browser " + names + " into the matching placeholders as well."
    CROSS_VARIANTS[key] = {"family": family, "kind": "multi_template", "doc_name": doc_name, "multi_fields": multi_fields, "instruction": instruction}


def generate_cross_task(seed, episode_id=None, workflow="browser_textedit_reference_update"):
    spec = CROSS_VARIANTS[workflow]
    prefix = "crossapp" if workflow == "browser_textedit_reference_update" else "crossapp-" + workflow.replace("browser_textedit_", "").replace("_", "")
    episode_id = episode_id or f"{prefix}-{seed:08x}"
    reference = f"RF-{seed % 1000:03d}-{chr(65 + seed % 20)}{seed % 89:02d}"
    owner = ["A. Rivera", "M. Chen", "S. Patel", "J. Okafor", "L. Brooks"][(seed + 2) % 5]
    distractors = [f"RF-{(seed + 37 * (i + 1)) % 1000:03d}-{chr(65 + (seed + i) % 20)}{(seed + 11 * i) % 89:02d}" for i in range(3)]
    wrong = distractors[0]
    review_date = f"2026-{1 + seed % 12:02d}-{1 + (seed * 3) % 28:02d}"
    location = ["North clinic", "Depot 4", "Plant 2", "Civic center", "Warehouse 7"][(seed + 1) % 5]
    priority = ["Routine", "High", "Critical"][(seed + 2) % 3]
    closing = f"Do not alter the closing line {seed}.\n"
    if spec["kind"] == "correction":
        initial = f"Synthetic handoff note {seed}.\nReference code: {wrong}\n" + closing
        find_text = wrong
        replacement = reference
        replacement_pairs = [(reference, wrong)]
    elif spec["kind"] == "status":
        initial = f"Synthetic status note {seed}.\nStatus reference: PENDING-CODE\nStatus owner: PENDING-OWNER\n" + closing
        find_text = "PENDING-CODE"
        replacement = reference
        replacement_pairs = [(reference, "PENDING-CODE"), (owner, "PENDING-OWNER")]
    elif spec["kind"] == "closeout":
        initial = f"Synthetic closeout note {seed}.\nCloseout reference: PENDING-CODE\nCloseout owner: PENDING-OWNER\n" + closing
        find_text = "PENDING-CODE"
        replacement = reference
        replacement_pairs = [(reference, "PENDING-CODE"), (owner, "PENDING-OWNER")]
    elif spec["kind"] == "multi_template":
        labels = []
        replacement_pairs = []
        source_values = {"reference": reference, "owner": owner, "review_date": review_date, "location": location, "priority": priority}
        for label, placeholder, source in spec["multi_fields"]:
            labels.append(f"{label}: {placeholder}")
            replacement_pairs.append((source_values[source], placeholder))
        initial = f"Synthetic {spec['doc_name']} note {seed}.\n" + "\n".join(labels) + "\n" + closing
        find_text = replacement_pairs[0][1]
        replacement = replacement_pairs[0][0]
    elif spec["kind"] == "multi_field":
        initial = f"Synthetic multi-field note {seed}.\nReference code: PENDING-CODE\nOwner: PENDING-OWNER\nReview date: PENDING-DATE\n" + closing
        replacement_pairs = [(reference, "PENDING-CODE"), (owner, "PENDING-OWNER"), (review_date, "PENDING-DATE")]
        find_text = replacement_pairs[0][1]
        replacement = replacement_pairs[0][0]
    elif spec["kind"] == "pair":
        initial = f"Synthetic tracking note {seed}.\nTracking reference: PENDING-CODE\nTracking owner: PENDING-OWNER\n" + closing
        find_text = "PENDING-CODE"
        replacement = reference
        replacement_pairs = [(reference, "PENDING-CODE"), (owner, "PENDING-OWNER")]
    else:
        initial = f"Synthetic handoff note {seed}.\nReference code: PENDING-CODE\n" + closing
        find_text = "PENDING-CODE"
        replacement = reference
        replacement_pairs = [(reference, "PENDING-CODE")]
    edits = []
    current = initial
    for replacement_value, placeholder in replacement_pairs:
        current = current.replace(placeholder, replacement_value)
        edits.append({"find_text": placeholder, "replacement_text": replacement_value, "expected_after": current})
    expected = current
    instruction = spec["instruction"].format(seed=seed)
    return {
        "schema_version": "task.cross_app_handoff.v2", "episode_id": episode_id, "seed": seed, "workflow": workflow, "family": spec["family"], "primary_origin": "cross_app",
        "instruction": instruction, "reference_code": reference, "owner": owner, "review_date": review_date, "location": location, "priority": priority, "distractors": distractors, "initial_content": initial, "expected_content": expected,
        "find_text": find_text, "replacement_text": replacement, "edits": edits,
        "leakage_group": f"{spec['family']}-seedgroup-{seed % 17}", "split_group": f"{spec['family']}-seed-{seed % 17}",
    }


def frontmost_process(name):
    out = require_osascript(f'tell application "System Events" to tell process "{name}" to get frontmost', timeout=25).strip()
    return out == "true"


def until_true(check, timeout=1.2, interval=0.05):
    deadline = time.time() + timeout
    value = check()
    while not value and time.time() < deadline:
        time.sleep(interval)
        value = check()
    return value


def start_cross_runtime():
    from playwright.sync_api import sync_playwright
    state = FixtureState()
    server, state, port = start_server(state)
    playwright = sync_playwright().start()
    kwargs = {"headless": False, "args": ["--window-size=510,760", "--window-position=20,60"]}
    executable = chrome_executable()
    if executable:
        kwargs["executable_path"] = executable
    browser = playwright.chromium.launch(**kwargs)
    return {"state": state, "server": server, "port": port, "playwright": playwright, "browser": browser}


def stop_cross_runtime(runtime):
    for name in ("browser", "playwright", "server"):
        obj = runtime.get(name)
        if not obj:
            continue
        try:
            if name == "server":
                obj.shutdown(); obj.server_close()
            elif name == "playwright":
                obj.stop()
            else:
                obj.close()
        except Exception:
            pass


def collect_cross_episode(seed=100000, episode_id=None, workflow="browser_textedit_reference_update", runtime=None):
    task = generate_cross_task(seed, episode_id, workflow=workflow); episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    fixture_dir = PROJECT_ROOT / "state" / "cross_fixtures" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True); fixture_dir.mkdir(parents=True, exist_ok=True)
    target = fixture_dir / "handoff.txt"; neighbor = fixture_dir / "neighbor.txt"
    write_bytes_atomic(target, task["initial_content"].encode())
    neighbor_content = f"Cross-app neighbor {seed} must remain unchanged.\n"
    write_bytes_atomic(neighbor, neighbor_content.encode())
    neighbor_hash = sha256_bytes(neighbor.read_bytes())
    owns_runtime = runtime is None
    runtime = runtime or start_cross_runtime()
    runtime["state"].register_task(task)
    port = runtime["port"]
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False
    context = None
    try:
        osascript('tell application "TextEdit"' + chr(10) + 'repeat with d in documents' + chr(10) + 'set n to name of d' + chr(10) + 'if n is "target.txt" or n is "neighbor.txt" or n is "handoff.txt" or n starts with "textedit-" then close d saving no' + chr(10) + 'end if' + chr(10) + 'end repeat' + chr(10) + 'end tell', timeout=25)
        time.sleep(0.4)
        subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
        until_true(lambda: frontmost_process("TextEdit"), timeout=1.2) or time.sleep(0.2)
        try:
            osascript('tell application "TextEdit" to set bounds of window 1 to {550, 70, 1145, 730}', timeout=25)
        except Exception:
            pass
        context = runtime["browser"].new_context(viewport={"width": 480, "height": 700}, device_scale_factor=1)
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/cross?episode={episode_id}", wait_until="networkidle")
        time.sleep(0.25)
        planned = [{"op": "focus_window", "app": "TextEdit"}]
        for edit_index, edit in enumerate(task["edits"]):
            planned.extend([
                {"op": "shortcut", "keys": ["cmd", "f"], "edit_index": edit_index},
                {"op": "type", "text": edit["find_text"], "context": "find_field", "edit_index": edit_index},
                {"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "press_key", "key": "escape"}], "edit_index": edit_index},
                {"op": "type", "text": edit["replacement_text"], "context": "document_selection", "edit_index": edit_index},
            ])
        planned.extend([
            {"op": "shortcut", "keys": ["cmd", "s"], "release": "all"},
            {"op": "report_result", "result": "saved"},
        ])
        recent = []
        outcomes = []
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, ax_owner="TextEdit")
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "focus_window":
                require_osascript('tell application "TextEdit" to activate', timeout=25)
                ok = until_true(lambda: frontmost_process("TextEdit"), timeout=2.5)
                step_ok = ok; expected = {"frontmost": "TextEdit"}; observed = {"frontmost": "TextEdit" if ok else "other"}
            elif action["op"] == "shortcut" and action["keys"] == ["cmd", "f"]:
                require_osascript('tell application "System Events" to keystroke "f" using command down', timeout=25)
                until_true(lambda: textedit_ax_state().get("find_open") is True, timeout=2.5)
                ax = textedit_ax_state(); step_ok = ax["find_open"] is True
                expected = {"find_open": True}; observed = {"find_open": ax["find_open"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "find_field":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=30)
                edit = task["edits"][action.get("edit_index", 0)]
                until_true(lambda: textedit_ax_state().get("find_value") == edit["find_text"], timeout=2.5)
                ax = textedit_ax_state(); step_ok = ax["find_value"] == edit["find_text"]
                expected = {"find_value": edit["find_text"]}; observed = {"find_value": ax["find_value"], "ax": ax}
            elif action["op"] == "batch":
                require_osascript('tell application "System Events" to key code 36\ndelay 0.3\ntell application "System Events" to key code 53', timeout=30)
                edit = task["edits"][action.get("edit_index", 0)]
                until_true(lambda: textedit_ax_state().get("selected_text") == edit["find_text"], timeout=2.5)
                ax = textedit_ax_state(); step_ok = ax["selected_text"] == edit["find_text"]
                expected = {"selected_text": edit["find_text"]}; observed = {"selected_text": ax["selected_text"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "document_selection":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=30)
                edit = task["edits"][action.get("edit_index", 0)]
                until_true(lambda: document_text() == edit["expected_after"], timeout=2.5)
                text = document_text(); step_ok = text == edit["expected_after"]
                expected = {"document_text": edit["expected_after"]}; observed = {"document_text": text}
            elif action["op"] == "shortcut" and action["keys"] == ["cmd", "s"]:
                require_osascript('tell application "System Events" to keystroke "s" using command down', timeout=25)
                step_ok = until_true(lambda: target.read_text() == task["expected_content"], timeout=1.2)
                expected = {"saved_bytes_sha256": sha256_bytes(task["expected_content"].encode())}; observed = {"saved_bytes_sha256": sha256_bytes(target.read_bytes())}
            else:
                close_textedit_document(target.name); time.sleep(0.2)
                neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                step_ok = target.read_text() == task["expected_content"] and neighbor_ok
                expected = {"saved_sha256": sha256_bytes(task["expected_content"].encode()), "neighbor_sha256": neighbor_hash}
                observed = {"saved_sha256": sha256_bytes(target.read_bytes()), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
            dispatch_ms = monotonic_ms() - dispatch_start
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs, "execution_feedback": execution_feedback(outcomes)}, "target": dict(action),
                "provenance": {"source_id": "generated:cross_browser_textedit_fixture", "source_revision": "cross_handoff.v2", "primary_origin": "cross_app", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "workflow": workflow, "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "coverage": {"app_family": "cross_app_browser_native", "skill": workflow, "difficulty": 4, "modality": "mixed_gui", "loading_behavior": "multi_app_live", "correction_type": "incorrect_initial_reference" if workflow == "browser_textedit_reference_correction" else "none", "language": "en"}},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": "cross_handoff_state_v1", "expected": expected, "observed": observed, "invariants": {"neighbor_sha256_before": neighbor_hash}, "step_verified": bool(step_ok), "episode_verified": None, "grade": "A" if step_ok else "C", "timings": {"dispatch_ms": dispatch_ms}},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": action, "step": step})},
            }
            decisions.append(rec)
            outcomes.append(step_outcome(step, action, step_ok, dispatch_ms=dispatch_ms))
            recent.append({k: v for k, v in action.items() if k in ("op", "keys", "app", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not step_ok: break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok:
                rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        if context:
            try: context.close()
            except Exception: pass
        if owns_runtime:
            stop_cross_runtime(runtime)
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {k: task[k] for k in ("family", "seed", "instruction", "leakage_group", "split_group")}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings, "fixture": {"target": str(target.relative_to(PROJECT_ROOT)), "neighbor": str(neighbor.relative_to(PROJECT_ROOT))}}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_cross_batch(episodes=1, start_seed=100000, workflow="browser_textedit_reference_update"):
    results = []
    runtime = start_cross_runtime()
    try:
        for i in range(episodes):
            seed = start_seed + i * 37
            try:
                results.append(collect_cross_episode(seed=seed, workflow=workflow, runtime=runtime))
            except Exception as exc:
                results.append({"episode_id": f"crossapp-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    finally:
        stop_cross_runtime(runtime)
    return {
        "episodes": len(results),
        "ok_episodes": sum(1 for r in results if r.get("ok")),
        "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")),
        "results": results,
    }
