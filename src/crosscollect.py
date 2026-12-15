import json
import random
import subprocess
import time
import traceback

from fixture_server import FixtureState, start_server
from native_textedit import capture_screen, close_textedit_document, document_text, osascript, require_osascript, textedit_ax_state
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import chrome_executable


def generate_cross_task(seed, episode_id=None):
    episode_id = episode_id or f"crossapp-{seed:08x}"
    reference = f"RF-{seed % 1000:03d}-{chr(65 + seed % 20)}{seed % 89:02d}"
    distractors = [f"RF-{(seed + 37 * (i + 1)) % 1000:03d}-{chr(65 + (seed + i) % 20)}{(seed + 11 * i) % 89:02d}" for i in range(3)]
    initial = f"Synthetic handoff note {seed}.\nReference code: PENDING-CODE\nDo not alter the closing line {seed}.\n"
    expected = initial.replace("PENDING-CODE", reference)
    instruction = f"Copy the reference code shown in the browser into the TextEdit handoff note, save it, and leave the other lines unchanged. Cross-app bundle {seed}."
    return {
        "schema_version": "task.cross_app_handoff.v1", "episode_id": episode_id, "seed": seed, "family": "cross_app_browser_textedit_handoff", "primary_origin": "cross_app",
        "instruction": instruction, "reference_code": reference, "distractors": distractors, "initial_content": initial, "expected_content": expected,
        "leakage_group": f"cross-handoff-seedgroup-{seed % 17}", "split_group": f"cross-handoff-seed-{seed % 17}",
    }


def frontmost_process(name):
    out = require_osascript(f'tell application "System Events" to tell process "{name}" to get frontmost', timeout=5).strip()
    return out == "true"


def collect_cross_episode(seed=100000, episode_id=None):
    from playwright.sync_api import sync_playwright
    task = generate_cross_task(seed, episode_id); episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    fixture_dir = PROJECT_ROOT / "state" / "cross_fixtures" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True); fixture_dir.mkdir(parents=True, exist_ok=True)
    target = fixture_dir / "handoff.txt"; neighbor = fixture_dir / "neighbor.txt"
    write_bytes_atomic(target, task["initial_content"].encode())
    neighbor_content = f"Cross-app neighbor {seed} must remain unchanged.\n"
    write_bytes_atomic(neighbor, neighbor_content.encode())
    neighbor_hash = sha256_bytes(neighbor.read_bytes())
    state = FixtureState(); state.register_task(task); server, state, port = start_server(state)
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False
    try:
        subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
        time.sleep(1.0)
        with sync_playwright() as p:
            kwargs = {"headless": False, "args": ["--window-size=980,760", "--window-position=80,60"]}
            executable = chrome_executable()
            if executable: kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs)
            page = browser.new_context(viewport={"width": 940, "height": 700}, device_scale_factor=1).new_page()
            page.goto(f"http://127.0.0.1:{port}/cross?episode={episode_id}", wait_until="networkidle")
            time.sleep(0.8)
            planned = [
                {"op": "focus_window", "app": "TextEdit"},
                {"op": "shortcut", "keys": ["cmd", "f"]},
                {"op": "type", "text": "PENDING-CODE", "context": "find_field"},
                {"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "press_key", "key": "escape"}]},
                {"op": "type", "text": task["reference_code"], "context": "document_selection"},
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
                    time.sleep(0.5)
                    ok = frontmost_process("TextEdit")
                    step_ok = ok; expected = {"frontmost": "TextEdit"}; observed = {"frontmost": "TextEdit" if ok else "other"}
                elif action["op"] == "shortcut" and action["keys"] == ["cmd", "f"]:
                    require_osascript('tell application "System Events" to keystroke "f" using command down', timeout=5)
                    time.sleep(0.4)
                    ax = textedit_ax_state(); step_ok = ax["find_open"] is True
                    expected = {"find_open": True}; observed = {"find_open": ax["find_open"], "ax": ax}
                elif action["op"] == "type" and action.get("context") == "find_field":
                    require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=8)
                    time.sleep(0.3)
                    ax = textedit_ax_state(); step_ok = ax["find_value"] == action["text"]
                    expected = {"find_value": action["text"]}; observed = {"find_value": ax["find_value"], "ax": ax}
                elif action["op"] == "batch":
                    require_osascript('tell application "System Events" to key code 36\ndelay 0.3\ntell application "System Events" to key code 53', timeout=8)
                    time.sleep(0.4)
                    ax = textedit_ax_state(); step_ok = ax["selected_text"] == "PENDING-CODE"
                    expected = {"selected_text": "PENDING-CODE"}; observed = {"selected_text": ax["selected_text"], "ax": ax}
                elif action["op"] == "type" and action.get("context") == "document_selection":
                    require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=8)
                    time.sleep(0.4)
                    text = document_text(); step_ok = text == task["expected_content"]
                    expected = {"document_text": task["expected_content"]}; observed = {"document_text": text}
                elif action["op"] == "shortcut" and action["keys"] == ["cmd", "s"]:
                    require_osascript('tell application "System Events" to keystroke "s" using command down', timeout=5)
                    time.sleep(0.7)
                    step_ok = target.read_text() == task["expected_content"]
                    expected = {"saved_bytes_sha256": sha256_bytes(task["expected_content"].encode())}; observed = {"saved_bytes_sha256": sha256_bytes(target.read_bytes())}
                else:
                    close_textedit_document(target.name); time.sleep(0.5)
                    subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10); time.sleep(0.7)
                    neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                    step_ok = target.read_text() == task["expected_content"] and neighbor_ok
                    expected = {"reopened_sha256": sha256_bytes(task["expected_content"].encode()), "neighbor_sha256": neighbor_hash}
                    observed = {"reopened_sha256": sha256_bytes(target.read_bytes()), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
                    close_textedit_document(target.name)
                dispatch_ms = monotonic_ms() - dispatch_start
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs}, "target": dict(action),
                    "provenance": {"source_id": "generated:cross_browser_textedit_fixture", "source_revision": "cross_handoff.v1", "primary_origin": "cross_app", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                    "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1},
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
            browser.close()
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        server.shutdown(); server.server_close()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {k: task[k] for k in ("family", "seed", "instruction", "leakage_group", "split_group")}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings, "fixture": {"target": str(target.relative_to(PROJECT_ROOT)), "neighbor": str(neighbor.relative_to(PROJECT_ROOT))}}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_cross_batch(episodes=1, start_seed=100000):
    results = []
    for i in range(episodes):
        seed = start_seed + i * 37
        try:
            results.append(collect_cross_episode(seed=seed))
        except Exception as exc:
            results.append({"episode_id": f"crossapp-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    return {
        "episodes": len(results),
        "ok_episodes": sum(1 for r in results if r.get("ok")),
        "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")),
        "results": results,
    }
