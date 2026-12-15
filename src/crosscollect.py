import json
import random
import subprocess
import time
import traceback

from fixture_server import FixtureState, start_server
from native_textedit import capture_screen, close_textedit_document, document_text, osascript, require_osascript, textedit_ax_state
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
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
}


def generate_cross_task(seed, episode_id=None, workflow="browser_textedit_reference_update"):
    spec = CROSS_VARIANTS[workflow]
    prefix = "crossapp" if workflow == "browser_textedit_reference_update" else "crossapp-" + workflow.replace("browser_textedit_", "").replace("_", "")
    episode_id = episode_id or f"{prefix}-{seed:08x}"
    reference = f"RF-{seed % 1000:03d}-{chr(65 + seed % 20)}{seed % 89:02d}"
    owner = ["A. Rivera", "M. Chen", "S. Patel", "J. Okafor", "L. Brooks"][(seed + 2) % 5]
    distractors = [f"RF-{(seed + 37 * (i + 1)) % 1000:03d}-{chr(65 + (seed + i) % 20)}{(seed + 11 * i) % 89:02d}" for i in range(3)]
    wrong = distractors[0]
    closing = f"Do not alter the closing line {seed}.\n"
    if spec["kind"] == "correction":
        initial = f"Synthetic handoff note {seed}.\nReference code: {wrong}\n" + closing
        find_text = wrong
        replacement = reference
    elif spec["kind"] == "status":
        initial = f"Synthetic status note {seed}.\nStatus: PENDING-STATUS\n" + closing
        find_text = "PENDING-STATUS"
        replacement = f"{reference} verified with {owner}"
    elif spec["kind"] == "closeout":
        initial = f"Synthetic closeout note {seed}.\nCloseout: PENDING-CLOSEOUT\n" + closing
        find_text = "PENDING-CLOSEOUT"
        replacement = f"{reference} closed by {owner}"
    elif spec["kind"] == "pair":
        initial = f"Synthetic tracking note {seed}.\nTracking pair: PENDING-PAIR\n" + closing
        find_text = "PENDING-PAIR"
        replacement = f"{reference} / {owner}"
    else:
        initial = f"Synthetic handoff note {seed}.\nReference code: PENDING-CODE\n" + closing
        find_text = "PENDING-CODE"
        replacement = reference
    expected = initial.replace(find_text, replacement)
    instruction = spec["instruction"].format(seed=seed)
    return {
        "schema_version": "task.cross_app_handoff.v2", "episode_id": episode_id, "seed": seed, "workflow": workflow, "family": spec["family"], "primary_origin": "cross_app",
        "instruction": instruction, "reference_code": reference, "owner": owner, "distractors": distractors, "initial_content": initial, "expected_content": expected,
        "find_text": find_text, "replacement_text": replacement,
        "leakage_group": f"{spec['family']}-seedgroup-{seed % 17}", "split_group": f"{spec['family']}-seed-{seed % 17}",
    }


def frontmost_process(name):
    out = require_osascript(f'tell application "System Events" to tell process "{name}" to get frontmost', timeout=5).strip()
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
        subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
        time.sleep(0.8)
        try:
            osascript('tell application "TextEdit" to set bounds of window 1 to {550, 70, 1145, 730}', timeout=5)
        except Exception:
            pass
        context = runtime["browser"].new_context(viewport={"width": 480, "height": 700}, device_scale_factor=1)
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/cross?episode={episode_id}", wait_until="networkidle")
        time.sleep(0.25)
        planned = [
            {"op": "focus_window", "app": "TextEdit"},
            {"op": "shortcut", "keys": ["cmd", "f"]},
            {"op": "type", "text": task["find_text"], "context": "find_field"},
            {"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "press_key", "key": "escape"}]},
            {"op": "type", "text": task["replacement_text"], "context": "document_selection"},
            {"op": "shortcut", "keys": ["cmd", "s"]},
            {"op": "report_result", "result": "saved"},
        ]
        recent = []
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step)
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "focus_window":
                require_osascript('tell application "TextEdit" to activate', timeout=5)
                ok = until_true(lambda: frontmost_process("TextEdit"), timeout=1.0)
                step_ok = ok; expected = {"frontmost": "TextEdit"}; observed = {"frontmost": "TextEdit" if ok else "other"}
            elif action["op"] == "shortcut" and action["keys"] == ["cmd", "f"]:
                require_osascript('tell application "System Events" to keystroke "f" using command down', timeout=5)
                until_true(lambda: textedit_ax_state().get("find_open") is True, timeout=1.0)
                ax = textedit_ax_state(); step_ok = ax["find_open"] is True
                expected = {"find_open": True}; observed = {"find_open": ax["find_open"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "find_field":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=8)
                until_true(lambda: textedit_ax_state().get("find_value") == action["text"], timeout=1.0)
                ax = textedit_ax_state(); step_ok = ax["find_value"] == action["text"]
                expected = {"find_value": ax["find_value"], "ax": ax}
            elif action["op"] == "batch":
                require_osascript('tell application "System Events" to key code 36\ndelay 0.3\ntell application "System Events" to key code 53', timeout=8)
                until_true(lambda: textedit_ax_state().get("selected_text") == task["find_text"], timeout=1.0)
                ax = textedit_ax_state(); step_ok = ax["selected_text"] == task["find_text"]
                expected = {"selected_text": task["find_text"]}; observed = {"selected_text": ax["selected_text"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "document_selection":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=8)
                until_true(lambda: document_text() == task["expected_content"], timeout=1.0)
                text = document_text(); step_ok = text == task["expected_content"]
                expected = {"document_text": task["expected_content"]}; observed = {"document_text": text}
            elif action["op"] == "shortcut" and action["keys"] == ["cmd", "s"]:
                require_osascript('tell application "System Events" to keystroke "s" using command down', timeout=5)
                step_ok = until_true(lambda: target.read_text() == task["expected_content"], timeout=1.2)
                expected = {"saved_bytes_sha256": sha256_bytes(task["expected_content"].encode())}; observed = {"saved_bytes_sha256": sha256_bytes(target.read_bytes())}
            else:
                close_textedit_document(target.name); time.sleep(0.35)
                neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                step_ok = target.read_text() == task["expected_content"] and neighbor_ok
                expected = {"saved_sha256": sha256_bytes(task["expected_content"].encode()), "neighbor_sha256": neighbor_hash}
                observed = {"saved_sha256": sha256_bytes(target.read_bytes()), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
            dispatch_ms = monotonic_ms() - dispatch_start
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs}, "target": dict(action),
                "provenance": {"source_id": "generated:cross_browser_textedit_fixture", "source_revision": "cross_handoff.v2", "primary_origin": "cross_app", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "workflow": workflow, "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "coverage": {"app_family": "cross_app_browser_native", "skill": workflow, "difficulty": 4, "modality": "mixed_gui", "loading_behavior": "multi_app_live", "correction_type": "incorrect_initial_reference" if workflow == "browser_textedit_reference_correction" else "none", "language": "en"}},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": "cross_handoff_state_v1", "expected": expected, "observed": observed, "invariants": {"neighbor_sha256_before": neighbor_hash}, "step_verified": bool(step_ok), "episode_verified": None, "grade": "A" if step_ok else "C", "timings": {"dispatch_ms": dispatch_ms}},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": action, "step": step})},
            }
            decisions.append(rec); recent.append({k: v for k, v in action.items() if k in ("op", "keys", "app", "result")})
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
