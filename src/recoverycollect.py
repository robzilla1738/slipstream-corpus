import json
import random
import traceback

from fixture_server import FixtureState, start_server
from formcollect import form_state, form_verify, generate_form_task, read_submission
from feedback import execution_feedback, step_outcome
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

DISTURBANCES = ["wrong_amount_code", "missing_priority_date", "wrong_trade_description", "missing_amount_description"]


def generate_recovery_task(seed, episode_id=None):
    episode_id = episode_id or f"webform-recovery-{seed:08x}"
    base = generate_form_task(seed, episode_id)
    kind = DISTURBANCES[seed % len(DISTURBANCES)]
    correct = {
        "co-trade": base["trade"],
        "co-amount": base["amount"],
        "co-date": base["date"],
        "co-code": base["code"],
        "co-description": base["description"],
    }
    initial_values = dict(correct)
    initial_priority = base["priority"]
    if kind == "wrong_amount_code":
        initial_values["co-amount"] = str(int(base["amount"]) + 5000)
        initial_values["co-code"] = "99-999"
        correction = "correct the amount and cost code"
    elif kind == "missing_priority_date":
        initial_values.pop("co-date")
        initial_priority = None
        correction = "finish the missing priority and need-by date"
    elif kind == "wrong_trade_description":
        trades = [x for x in base["trades"] if x != base["trade"]]
        initial_values["co-trade"] = trades[seed % len(trades)]
        initial_values["co-description"] = "Incorrect placeholder scope copied from another ticket."
        correction = "correct the discipline and description"
    else:
        initial_values.pop("co-amount")
        initial_values.pop("co-description")
        correction = "complete the missing amount and description"
    instruction = (
        f"A partially prefilled change order contains incorrect or missing information; {correction}, "
        f"then submit and confirm it as a {base['priority'].lower()} {base['trade'].lower()} change order for ${base['amount']} needed by {base['date']}. "
        f"Use cost code {base['code']}."
    )
    task = dict(base)
    task.update({
        "schema_version": "task.web_form_recovery.v1",
        "family": "controlled_web_change_order_recovery",
        "instruction": instruction,
        "disturbance": kind,
        "initial": {"values": initial_values, "priority": initial_priority},
        "leakage_group": f"web-form-recovery-seedgroup-{seed % 29}",
        "split_group": f"web-form-recovery-seed-{seed % 29}",
    })
    return task


def recovery_actions(task):
    actions = []
    kind = task["disturbance"]
    if kind in ("wrong_trade_description",):
        actions.append({"op": "select", "control": "co-trade", "value": task["trade"]})
    if kind in ("wrong_amount_code", "missing_amount_description"):
        actions.append({"op": "type", "control": "co-amount", "state_key": "amount", "text": task["amount"]})
    if kind in ("missing_priority_date",):
        actions.append({"op": "click", "control": "priority-" + task["priority"].lower()})
        actions.append({"op": "type", "control": "co-date", "state_key": "date", "text": task["date"]})
    if kind in ("wrong_amount_code",):
        actions.append({"op": "type", "control": "co-code", "state_key": "code", "text": task["code"]})
    if kind in ("wrong_trade_description", "missing_amount_description"):
        actions.append({"op": "type", "control": "co-description", "state_key": "description", "text": task["description"]})
    actions.extend([
        {"op": "click", "control": "submit-button"},
        {"op": "click", "control": "confirm-button"},
        {"op": "report_result", "result": "submitted"},
    ])
    return actions


def collect_recovery_episode(seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright

    task = generate_recovery_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState()
    state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 911)
    viewport = {"width": 1060 + (seed % 4) * 90, "height": 820 + (seed % 3) * 50, "device_scale_factor": 1}
    started = utc_now(); decisions = []; timings = {"launch_ms": None, "actions": []}; error = None; final_ok = False
    try:
        t0 = monotonic_ms()
        with sync_playwright() as p:
            kwargs = {"headless": headless}
            executable = chrome_executable()
            if executable: kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs)
            timings["launch_ms"] = monotonic_ms() - t0
            page = browser.new_context(viewport={"width": viewport["width"], "height": viewport["height"]}, device_scale_factor=1).new_page()
            page.goto(f"http://127.0.0.1:{port}/form?episode={episode_id}", wait_until="networkidle")
            planned = recovery_actions(task)
            submission = None; recent = []
            outcomes = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("select", "type", "click") and action["control"] not in mapping:
                    raise RuntimeError(f"missing control {action['control']}")
                dispatch_start = monotonic_ms()
                if action["op"] == "select":
                    page.select_option(f"[data-control='{action['control']}']", action["value"])
                elif action["op"] == "type":
                    page.fill(f"[data-control='{action['control']}']", action["text"])
                elif action.get("control") == "submit-button":
                    page.click(f"[data-control='{action['control']}']")
                    page.wait_for_selector("#modalback", state="visible", timeout=2500)
                elif action.get("control") == "confirm-button":
                    with page.expect_response(lambda resp: resp.url.endswith("/api/change-order") and resp.request.method == "POST", timeout=5000):
                        page.click(f"[data-control='{action['control']}']")
                    page.wait_for_timeout(120)
                elif action["op"] == "click":
                    page.click(f"[data-control='{action['control']}']")
                page.wait_for_timeout(50)
                dispatch_ms = monotonic_ms() - dispatch_start
                after = form_state(page)
                submission = read_submission(state.export_dir / f"{episode_id}-change-order.json")
                check = form_verify(task, action, after, submission)
                target = dict(action)
                if action["op"] in ("select", "type", "click"):
                    target["ref"] = mapping[action["control"]]
                    target["control_key"] = action["control"]
                target.pop("control", None); target.pop("state_key", None)
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": {k: obs[k] for k in ("frame_id", "image", "image_sha256", "size_px", "pixel_density", "coordinate_space", "controls", "capture_monotonic_ms", "cursor", "held_modifiers", "frame_state", "frame_state_reason")}, "execution_feedback": execution_feedback(outcomes)},
                    "target": target,
                    "provenance": {"source_id": "generated:web_change_order_recovery_fixture", "source_revision": "web_change_order_recovery.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture", "correction_type": task["disturbance"]},
                    "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "correction_type": task["disturbance"]},
                    "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                    "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
                }
                decisions.append(rec)
                outcomes.append(step_outcome(step, target, check["step_verified"], dispatch_ms=dispatch_ms))
                recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "result")})
                timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
                if not check["step_verified"]: break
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
        "task": {k: task[k] for k in ("family", "seed", "instruction", "trade", "priority", "disturbance", "leakage_group", "split_group")},
        "actor": actor, "start": started, "end": ended, "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error,
        "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def _recovery_seed_worker(args):
    seed, headless = args
    return collect_recovery_episode(seed, headless=headless)


def collect_recovery_batch(episodes=20, start_seed=140000, headless=True, workers=1):
    seeds = [start_seed + i * 37 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_recovery_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_recovery_episode(s, headless=headless) for s in seeds]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
