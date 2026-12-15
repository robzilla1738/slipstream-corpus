import json
import subprocess
import time
import traceback

from native_textedit import capture_screen, require_osascript
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic


def generate_finder_task(seed, episode_id=None):
    episode_id = episode_id or f"finder-{seed:08x}"
    target_name = f"zztarget-{seed}.txt"
    new_base = f"verified-rename-{seed}"
    new_name = new_base + ".txt"
    instruction = f"In the synthetic Finder folder, rename {target_name} to {new_name}, close the window, and leave neighbor files unchanged. Finder bundle {seed}."
    return {
        "schema_version": "task.native_finder_rename.v1", "episode_id": episode_id, "seed": seed, "family": "native_finder_file_rename", "primary_origin": "native_mac",
        "instruction": instruction, "target_name": target_name, "selection_text": "zzt", "new_base": new_base, "new_name": new_name,
        "leakage_group": f"finder-seedgroup-{seed % 23}", "split_group": f"finder-seed-{seed % 23}",
    }


def osascript_retry(script, timeout=5, attempts=8, delay=0.5):
    last = None
    for _ in range(attempts):
        try:
            return require_osascript(script, timeout=timeout)
        except RuntimeError as exc:
            last = exc
            if "-15260" not in str(exc) and "busy" not in str(exc).lower():
                raise
            time.sleep(delay)
    raise last


def wait_for_finder_window(name, timeout=8):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if name in finder_window_names():
                return True
        except RuntimeError:
            pass
        time.sleep(0.4)
    return False


def close_finder_window_name(name):
    script = 'tell application "Finder" to close Finder window ' + json.dumps(name)
    return osascript_retry(script, timeout=5)


def finder_selection_name():
    return osascript_retry('tell application "Finder"\nset s to selection\nif (count of s) is 0 then return ""\nreturn name of (item 1 of s)\nend tell', timeout=5).strip()


def finder_window_names():
    out = osascript_retry('tell application "Finder" to get name of every window', timeout=5).strip()
    if not out:
        return []
    return [x.strip() for x in out.split(",") if x.strip()]


def close_fixture_finder_windows():
    for name in finder_window_names():
        if name.startswith("finder-"):
            close_finder_window_name(name)


def collect_finder_episode(seed=120000, episode_id=None):
    task = generate_finder_task(seed, episode_id); episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    fixture_dir = PROJECT_ROOT / "state" / "finder_fixtures" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True); fixture_dir.mkdir(parents=True, exist_ok=True)
    target = fixture_dir / task["target_name"]; renamed = fixture_dir / task["new_name"]; neighbor = fixture_dir / "neighbor.txt"
    write_bytes_atomic(target, f"Finder synthetic target {seed}.\n".encode())
    write_bytes_atomic(neighbor, f"Finder neighbor {seed} must remain unchanged.\n".encode())
    neighbor_hash = sha256_bytes(neighbor.read_bytes())
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False
    try:
        close_fixture_finder_windows()
        subprocess.run(["open", str(fixture_dir)], check=True, timeout=10)
        time.sleep(1.4)
        osascript_retry('tell application "Finder" to activate', timeout=5)
        if not wait_for_finder_window(fixture_dir.name, timeout=8):
            raise RuntimeError(f"finder window did not open for {fixture_dir.name}")
        planned = [
            {"op": "type", "text": task["selection_text"], "context": "finder_file_list"},
            {"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "type", "text": task["new_base"]}, {"op": "press_key", "key": "enter"}]},
            {"op": "shortcut", "keys": ["cmd", "w"], "release": "all"},
            {"op": "report_result", "result": "renamed_closed"},
        ]
        recent = []
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, ax_owner="Finder")
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "type":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=5)
                time.sleep(0.5)
                selection = finder_selection_name()
                step_ok = selection == task["target_name"]
                expected = {"selection": task["target_name"]}; observed = {"selection": selection}
            elif action["op"] == "batch":
                script = 'tell application "System Events" to key code 36\ndelay 0.45\ntell application "System Events" to keystroke ' + json.dumps(task["new_base"]) + '\ndelay 0.35\ntell application "System Events" to key code 36'
                require_osascript(script, timeout=10)
                time.sleep(0.7)
                step_ok = renamed.exists() and not target.exists() and sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                expected = {"renamed_exists": task["new_name"], "old_absent": task["target_name"], "neighbor_sha256": neighbor_hash}
                observed = {"renamed_exists": renamed.exists(), "old_exists": target.exists(), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
            elif action["op"] == "shortcut":
                require_osascript('tell application "System Events" to keystroke "w" using command down', timeout=5)
                time.sleep(0.6)
                names = finder_window_names()
                step_ok = fixture_dir.name not in names
                expected = {"window_absent": fixture_dir.name}; observed = {"windows": names}
            else:
                # Independent proof is the on-disk file state after the visible close;
                # reopening is reset infrastructure, not a training target.
                subprocess.run(["open", str(fixture_dir)], check=True, timeout=10)
                time.sleep(0.8)
                neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                step_ok = renamed.exists() and renamed.read_text() == f"Finder synthetic target {seed}.\n" and not target.exists() and neighbor_ok
                expected = {"final_file_sha256": sha256_bytes(renamed.read_bytes()) if renamed.exists() else None, "neighbor_sha256": neighbor_hash}
                observed = {"final_exists": renamed.exists(), "old_exists": target.exists(), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
                close_finder_window_name(fixture_dir.name)
            dispatch_ms = monotonic_ms() - dispatch_start
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs}, "target": dict(action),
                "provenance": {"source_id": "generated:native_finder_fixture", "source_revision": "native_finder_rename.v1", "primary_origin": "native_mac", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": "finder_rename_state_v1", "expected": expected, "observed": observed, "invariants": {"neighbor_sha256_before": neighbor_hash}, "step_verified": bool(step_ok), "episode_verified": None, "grade": "A" if step_ok else "C", "timings": {"dispatch_ms": dispatch_ms}},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": action, "step": step})},
            }
            decisions.append(rec); recent.append({k: v for k, v in action.items() if k in ("op", "keys", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not step_ok: break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            if i + 1 < len(decisions):
                rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok:
                rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {k: task[k] for k in ("family", "seed", "instruction", "target_name", "new_name", "leakage_group", "split_group")}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings, "fixture": {"folder": str(fixture_dir.relative_to(PROJECT_ROOT))}}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_finder_batch(episodes=3, start_seed=120000):
    results = []
    for i in range(episodes):
        seed = start_seed + i * 41
        try:
            results.append(collect_finder_episode(seed=seed))
        except Exception as exc:
            results.append({"episode_id": f"finder-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    return {"episodes": len(results), "ok_episodes": sum(1 for r in results if r.get("ok")), "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")), "results": results}
