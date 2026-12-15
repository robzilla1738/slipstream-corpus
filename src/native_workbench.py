import json
import random
import shutil
import subprocess
import time
import traceback
from pathlib import Path

from native_textedit import capture_screen, osascript, require_osascript
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic

APP_SOURCE = PROJECT_ROOT / "fixtures" / "native" / "NativeWorkbench.swift"
APP_BINARY = PROJECT_ROOT / "state" / "native-workbench-bin" / "NativeWorkbench"
PRIORITIES = ["Normal", "High", "Critical"]
GLOBAL_CONTROL_CACHE = {}


def ensure_workbench_binary():
    APP_BINARY.parent.mkdir(parents=True, exist_ok=True)
    if APP_BINARY.exists() and APP_BINARY.stat().st_mtime >= APP_SOURCE.stat().st_mtime:
        return APP_BINARY
    proc = subprocess.run(["swiftc", str(APP_SOURCE), "-o", str(APP_BINARY), "-framework", "Cocoa"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError("NativeWorkbench compile failed: " + proc.stderr.decode("utf-8", "replace")[-1000:])
    return APP_BINARY


def generate_workbench_task(seed, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"native-workbench-{seed:08x}"
    project = f"{rng.choice(['Atrium', 'Tower', 'Depot', 'Clinic', 'Lab', 'Garage'])} {rng.choice(['fitout', 'retrofit', 'expansion', 'repair'])} {seed % 89 + 10}"
    amount = str(2400 + ((seed * 313) % 92000))
    priority = PRIORITIES[seed % len(PRIORITIES)]
    review = bool((seed // 3) % 2)
    initial_priority = PRIORITIES[(seed + 1) % len(PRIORITIES)]
    if initial_priority == priority:
        initial_priority = PRIORITIES[(seed + 2) % len(PRIORITIES)]
    initial_review = not review
    review_text = "enable" if review else "clear"
    instruction = (
        f"In Slipstream Native Workbench, enter project {project} and amount {amount}, set priority to {priority}, "
        f"{review_text} senior review, validate the entries, submit the work order, and confirm the submission."
    )
    return {
        "schema_version": "task.native_workbench_form.v1",
        "episode_id": episode_id,
        "seed": seed,
        "family": "native_mac_workbench_work_order",
        "primary_origin": "native_mac",
        "instruction": instruction,
        "project": project,
        "amount": amount,
        "priority": priority,
        "senior_review": review,
        "initial_priority": initial_priority,
        "initial_review": initial_review,
        "leakage_group": f"native-workbench-seedgroup-{seed % 31}",
        "split_group": f"native-workbench-seed-{seed % 31}",
    }


def ax_eval(expr, timeout=5):
    return require_osascript('tell application "System Events" to tell process "NativeWorkbench" to get ' + expr, timeout=timeout).strip()


def ax_exists(expr):
    try:
        return ax_eval("exists " + expr) == "true"
    except Exception:
        return False


def ax_click(expr):
    require_osascript('tell application "System Events" to tell process "NativeWorkbench" to click ' + expr, timeout=5)


def ax_key(code):
    require_osascript(f'tell application "System Events" to key code {code}', timeout=5)


def ax_type(text):
    require_osascript('tell application "System Events" to keystroke ' + json.dumps(text), timeout=8)


def parse_pair(text):
    try:
        a, b = [float(x.strip()) for x in text.split(",")[:2]]
        return a, b
    except Exception:
        return None


def control_box(expr, obs, cache=None):
    try:
        pair = cache.get(expr) if cache is not None else None
        if pair is None:
            pos = parse_pair(ax_eval("position of " + expr))
            size = parse_pair(ax_eval("size of " + expr))
            pair = (pos, size)
            if cache is not None and pos and size:
                cache[expr] = pair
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
    except Exception:
        return None


def native_controls(obs, cache=None):
    specs = [
        ("project-field", "text field 1 of window 1", "text field", "Project name"),
        ("amount-field", "text field 2 of window 1", "text field", "Amount"),
        ("priority-normal", 'radio button "Normal" of window 1', "radio button", "Normal"),
        ("priority-high", 'radio button "High" of window 1', "radio button", "High"),
        ("priority-critical", 'radio button "Critical" of window 1', "radio button", "Critical"),
        ("senior-review-checkbox", 'checkbox "Requires senior review" of window 1', "checkbox", "Requires senior review"),
        ("validate-button", 'button "Validate" of window 1', "button", "Validate"),
        ("submit-button", 'button "Submit work order" of window 1', "button", "Submit work order"),
    ]
    if ax_exists('window "Confirm native submission"'):
        specs.extend([
            ("cancel-confirm-button", 'button "Go back" of window "Confirm native submission"', "button", "Go back"),
            ("confirm-button", 'button "Confirm submission" of window "Confirm native submission"', "button", "Confirm submission"),
        ])
    controls = []
    for key, expr, role, label in specs:
        box = control_box(expr, obs, cache)
        if box:
            controls.append({"key": key, "ref": "nw" + stable_hash(key)[:5], "role": role, "label": label, "box": box, "ax": expr})
    return controls


def empty_workbench_state():
    return {"project": "", "amount": "", "project_focused": False, "amount_focused": False, "normal": False, "high": False, "critical": False, "review": False, "confirm_open": False}


def workbench_state():
    script = """tell application \"System Events\"
  if not (exists process \"NativeWorkbench\") then return \"NO_PROCESS\"
  tell process \"NativeWorkbench\"
    set mainwin to missing value
    repeat with w in windows
      try
        if name of w starts with \"Slipstream Native Workbench\" then set mainwin to w
      end try
    end repeat
    if mainwin is missing value then return \"NO_WINDOW\"
    tell mainwin
      set v1 to value of text field 1
      set v2 to value of text field 2
      set f1 to focused of text field 1
      set f2 to focused of text field 2
      set r1 to value of radio button \"Normal\"
      set r2 to value of radio button \"High\"
      set r3 to value of radio button \"Critical\"
      set c1 to value of checkbox \"Requires senior review\"
    end tell
    set cf to exists window \"Confirm native submission\"
    return (v1 as string) & \"§\" & (v2 as string) & \"§\" & f1 & \"§\" & f2 & \"§\" & r1 & \"§\" & r2 & \"§\" & r3 & \"§\" & c1 & \"§\" & cf
  end tell
end tell"""
    try:
        out = require_osascript(script, timeout=4).strip()
    except Exception:
        return empty_workbench_state()
    parts = out.split("§")
    if len(parts) != 9 or out in ("NO_PROCESS", "NO_WINDOW"):
        return empty_workbench_state()
    truth = lambda x: x.strip() in ("1", "true")
    return {
        "project": parts[0], "amount": parts[1],
        "project_focused": truth(parts[2]), "amount_focused": truth(parts[3]),
        "normal": truth(parts[4]), "high": truth(parts[5]), "critical": truth(parts[6]),
        "review": truth(parts[7]), "confirm_open": truth(parts[8]),
    }


def read_events(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def read_submission(path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def verify_workbench(task, action, before, after, events, submission):
    expected = observed = None
    ok = False
    if action.get("control") == "project-field":
        expected = {"project_focused": True}; observed = {"project_focused": after["project_focused"]}; ok = after["project_focused"]
    elif action.get("control") == "amount-field-tab":
        expected = {"amount_focused": True}; observed = {"amount_focused": after["amount_focused"]}; ok = after["amount_focused"]
    elif action["op"] == "type":
        key = "project" if action.get("context") == "project" else "amount"
        expected = {key: action["text"]}; observed = {key: after[key]}; ok = after[key] == action["text"]
    elif action.get("control", "").startswith("priority-"):
        key = task["priority"].lower()
        expected = {key: True}; observed = {key: after[key]}; ok = after[key] is True
    elif action.get("control") == "senior-review-checkbox":
        expected = {"review": task["senior_review"]}; observed = {"review": after["review"]}; ok = after["review"] == task["senior_review"]
    elif action.get("control") == "validate-button":
        validates = [x for x in events if x.get("kind") == "validate"]
        expected = {"validate_valid": True}; observed = {"validate_events": validates[-2:]}; ok = bool(validates and validates[-1].get("valid") is True)
    elif action.get("control") == "submit-button":
        expected = {"confirm_open": True}; observed = {"confirm_open": after["confirm_open"]}; ok = after["confirm_open"]
    elif action.get("control") == "confirm-button":
        expected = {"episode": task["episode_id"], "project": task["project"], "amount": task["amount"], "priority": task["priority"], "senior_review": task["senior_review"]}
        observed = submission
        ok = bool(submission) and all(submission.get(k) == v for k, v in expected.items())
    elif action["op"] == "report_result":
        expected = {"submission_complete": True}
        observed = {"submission": submission}
        ok = bool(submission and submission.get("ok") is True)
    return {"check": "native_workbench_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"events_written": bool(events)}}


def planned_actions(task):
    return [
        {"op": "click", "control": "project-field"},
        {"op": "type", "text": task["project"], "context": "project"},
        {"op": "press_key", "key": "tab", "control": "amount-field-tab"},
        {"op": "type", "text": task["amount"], "context": "amount"},
        {"op": "click", "control": "priority-" + task["priority"].lower()},
        {"op": "click", "control": "senior-review-checkbox"},
        {"op": "click", "control": "validate-button"},
        {"op": "click", "control": "submit-button"},
        {"op": "click", "control": "confirm-button"},
        {"op": "report_result", "result": "submitted"},
    ]


def close_workbench(process):
    try:
        osascript('tell application "System Events" to tell process "NativeWorkbench" to set frontmost to false', timeout=2)
    except Exception:
        pass
    try:
        process.terminate()
        process.wait(timeout=3)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def collect_workbench_episode(seed=150000, episode_id=None):
    task = generate_workbench_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state_dir = PROJECT_ROOT / "state" / "native_workbench" / episode_id
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    binary = ensure_workbench_binary()
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False
    cmd = [str(binary), "--episode", episode_id, "--seed", str(seed), "--state-dir", str(state_dir), "--initial-priority", task["initial_priority"]]
    if task["initial_review"]:
        cmd.append("--initial-review")
    process = None
    try:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.time() + 8
        while time.time() < deadline and ax_exists("window 1") is False:
            time.sleep(0.15)
        if not ax_exists("window 1"):
            raise RuntimeError("NativeWorkbench window did not appear")
        require_osascript('tell application "System Events" to tell process "NativeWorkbench" to set frontmost to true', timeout=5)
        time.sleep(0.4)
        planned = planned_actions(task)
        recent = []
        control_cache = {}
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, ax_owner="NativeWorkbench")
            obs["controls"] = native_controls(obs, GLOBAL_CONTROL_CACHE)
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            control_map = {c["key"]: c for c in obs["controls"]}
            if action.get("control") in control_map:
                key = action["control"]
                before = workbench_state(); dispatch_start = monotonic_ms()
            else:
                key = action.get("control")
                before = workbench_state(); dispatch_start = monotonic_ms()
            if action.get("control") == "project-field":
                ax_click("text field 1 of window 1")
                time.sleep(0.15)
            elif action["op"] == "type":
                ax_type(action["text"])
                time.sleep(0.25)
            elif action.get("control") == "amount-field-tab":
                ax_key(48)
                time.sleep(0.15)
            elif action.get("control", "").startswith("priority-"):
                ax_click(f'radio button "{task["priority"]}" of window 1')
                time.sleep(0.15)
            elif action.get("control") == "senior-review-checkbox":
                ax_click('checkbox "Requires senior review" of window 1')
                time.sleep(0.15)
            elif action.get("control") == "validate-button":
                ax_click('button "Validate" of window 1')
                time.sleep(0.25)
            elif action.get("control") == "submit-button":
                ax_click('button "Submit work order" of window 1')
                deadline2 = time.time() + 3
                while time.time() < deadline2 and not ax_exists('window "Confirm native submission"'):
                    time.sleep(0.1)
            elif action.get("control") == "confirm-button":
                ax_click('button "Confirm submission" of window "Confirm native submission"')
                time.sleep(0.5)
            page_wait = 0.03
            time.sleep(page_wait)
            dispatch_ms = monotonic_ms() - dispatch_start
            after = workbench_state()
            events = read_events(state_dir / "events.jsonl")
            submission = read_submission(state_dir / "submission.json")
            check = verify_workbench(task, action, before, after, events, submission)
            target = dict(action)
            if key in control_map:
                c = control_map[key]
                target["ref"] = c["ref"]
                target["control_key"] = key
                box = c["box"]
                target["point"] = [round((box[0] + box[2]) / 2, 3), round((box[1] + box[3]) / 2, 3)]
            target.pop("control", None); target.pop("context", None)
            decision_id = f"{episode_id}-d{step:02d}"
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": decision_id, "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs},
                "target": target,
                "provenance": {"source_id": "generated:native_workbench_fixture", "source_revision": "native_workbench_form.v1", "primary_origin": "native_mac", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
            }
            decisions.append(rec)
            recent.append({k: v for k, v in target.items() if k in ("op", "ref", "key", "text", "result", "control_key")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not check["step_verified"]:
                break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok:
                rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        if process is not None:
            close_workbench(process)
    ended = utc_now()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        payload = "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode("utf-8")
        write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
    summary = {
        "schema_version": "slipstream.episode.v1", "episode_id": episode_id,
        "task": {k: task[k] for k in ("family", "seed", "instruction", "project", "amount", "priority", "senior_review", "leakage_group", "split_group")},
        "actor": "scripted_expert", "start": started, "end": ended, "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error,
        "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_workbench_batch(episodes=5, start_seed=150000, workers=1):
    results = [collect_workbench_episode(start_seed + i * 43) for i in range(episodes)]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": 1, "results": results}
