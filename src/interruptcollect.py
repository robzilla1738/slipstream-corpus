import json
import random
import traceback

from feedback import execution_feedback, step_outcome
from fixture_server import FixtureState, start_server
from formcollect import form_state, form_verify, generate_form_task, read_submission
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

KINDS = ["mid_batch_revision", "focus_loss", "stale_frame"]
PRIORITIES = ["Low", "Normal", "High", "Critical"]


def generate_interruption_task(seed, episode_id=None):
    episode_id = episode_id or f"webform-interrupt-{seed:08x}"
    base = generate_form_task(seed, episode_id)
    kind = KINDS[seed % len(KINDS)]
    task = dict(base)
    task.update({
        "schema_version": "task.web_interruption_recovery.v1",
        "family": "controlled_web_interruption_recovery",
        "disturbance": kind,
        "leakage_group": f"web-interrupt-seedgroup-{seed % 31}",
        "split_group": f"web-interrupt-seed-{seed % 31}",
    })
    if kind == "mid_batch_revision":
        revised_priority = PRIORITIES[(PRIORITIES.index(base["priority"]) + 1 + seed % 2) % len(PRIORITIES)]
        revised_code = "07-" + str(100 + seed % 800)
        task["revision"] = {"priority": revised_priority, "code": revised_code, "instruction_revision": 2}
        task["original_instruction"] = base["instruction"]
        task["revised_instruction"] = (
            f"Revision during entry: submit a {revised_priority.lower()} {base['trade'].lower()} change order for ${base['amount']} needed by {base['date']}. "
            f"Use revised cost code {revised_code}. Description: {base['description']}"
        )
    return task


def interruption_actions(task):
    effective = effective_task(task)
    actions = [{"op": "type", "control": "co-amount", "state_key": "amount", "text": task["amount"]}]
    if task["disturbance"] == "focus_loss":
        actions.append({"op": "click", "control": "cancel-modal", "recovery_role": "restore_focus"})
    elif task["disturbance"] == "stale_frame":
        actions.append({"op": "observe", "reason": "stale_frame_reobservation"})
    actions.extend([
        {"op": "select", "control": "co-trade", "value": task["trade"]},
        {"op": "click", "control": "priority-" + effective["priority"].lower()},
        {"op": "type", "control": "co-date", "state_key": "date", "text": effective["date"]},
        {"op": "type", "control": "co-code", "state_key": "code", "text": effective["code"]},
        {"op": "type", "control": "co-description", "state_key": "description", "text": effective["description"]},
        {"op": "click", "control": "submit-button"},
        {"op": "click", "control": "confirm-button"},
        {"op": "report_result", "result": "submitted"},
    ])
    return actions


def effective_task(task):
    effective = dict(task)
    if task["disturbance"] == "mid_batch_revision":
        effective["priority"] = task["revision"]["priority"]
        effective["code"] = task["revision"]["code"]
        effective["instruction"] = task["revised_instruction"]
    return effective


def inject_disturbance(page, task):
    kind = task["disturbance"]
    if kind == "focus_loss":
        page.evaluate("""() => {document.getElementById('summary').textContent='Another window has taken focus. Return to the change-order form before continuing.';document.querySelector('#modalback h2').textContent='Focus interrupted';document.getElementById('cancel').textContent='Return to form';document.getElementById('modalback').style.display='flex'}""")
    elif kind == "stale_frame":
        page.evaluate("""() => {document.getElementById('co-code').value='99-STALE';const n=document.createElement('div');n.id='revision-banner';n.textContent='Concurrent user update: the cost code changed after the previous frame. Re-read the form before continuing.';n.style.cssText='grid-column:1/3;background:#fff4cf;border:1px solid #c99518;padding:8px;border-radius:6px;font-size:13px;font-weight:650';document.getElementById('form').prepend(n)}""")
    else:
        rev = task["revision"]
        page.evaluate("""(rev) => {const n=document.createElement('div');n.id='revision-banner';n.textContent=`User revision: use priority ${rev.priority} and cost code ${rev.code}; discard the earlier cost-code plan.`;n.style.cssText='grid-column:1/3;background:#e1edff;border:1px solid #3478c9;padding:8px;border-radius:6px;font-size:13px;font-weight:650';document.getElementById('form').prepend(n)}""", rev)


def interruption_state(page):
    state = form_state(page)
    state["revision_banner"] = page.evaluate("() => (document.getElementById('revision-banner')||{}).textContent || ''")
    return state


def interruption_verify(task, action, after, submission):
    effective = effective_task(task)
    if action.get("recovery_role") == "restore_focus":
        ok = after.get("modal") is False
        return {"check": "web_focus_recovery_v1", "expected": {"modal": False}, "observed": {"modal": after.get("modal")}, "step_verified": ok, "invariants": {"form_present": True}}
    if action["op"] == "observe":
        ok = bool(after.get("revision_banner")) and after.get("code") == "99-STALE"
        return {"check": "web_stale_frame_reobservation_v1", "expected": {"visible_revision_notice": True, "stale_code": "99-STALE"}, "observed": {"banner": after.get("revision_banner"), "code": after.get("code")}, "step_verified": ok, "invariants": {"no_state_mutation": True}}
    return form_verify(effective, action, after, submission)


def interruption_feedback(kind, step, outcomes):
    if step == 1:
        interruption = {"interrupted": False, "kind": "none", "stale_actions_dropped": 0, "requires_reobservation": False}
    else:
        interruption = {
            "interrupted": True,
            "kind": kind,
            "stale_actions_dropped": 2 if kind in ("mid_batch_revision", "stale_frame") else 1,
            "requires_reobservation": kind == "stale_frame",
            "focus_lost": kind == "focus_loss",
            "instruction_revision": 2 if kind == "mid_batch_revision" else 1,
        }
    return execution_feedback(outcomes, interruption)


def collect_interruption_episode(seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright
    task = generate_interruption_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState(); state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 1201)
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
            planned = interruption_actions(task)
            submission = None; recent = []; outcomes = []
            for step, action in enumerate(planned, 1):
                if step == 2:
                    inject_disturbance(page, task)
                    page.wait_for_timeout(80)
                frame_state = "transient" if step == 2 else "settled"
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport, frame_state=frame_state)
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
                after = interruption_state(page)
                submission = read_submission(state.export_dir / f"{episode_id}-change-order.json")
                check = interruption_verify(task, action, after, submission)
                target = dict(action)
                if action["op"] in ("select", "type", "click"):
                    target["ref"] = mapping[action["control"]]
                    target["control_key"] = action["control"]
                target.pop("control", None); target.pop("state_key", None); target.pop("recovery_role", None)
                active_task = effective_task(task) if step >= 2 else task
                input_obs = {k: obs[k] for k in ("frame_id", "image", "image_sha256", "size_px", "pixel_density", "coordinate_space", "controls", "capture_monotonic_ms", "cursor", "held_modifiers", "frame_state", "frame_state_reason")}
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": active_task["instruction"], "recent": recent[-4:], "observation": input_obs, "execution_feedback": interruption_feedback(task["disturbance"], step, outcomes)},
                    "target": target,
                    "provenance": {"source_id": "generated:web_interruption_recovery_fixture", "source_revision": "web_interruption_recovery.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture", "correction_type": task["disturbance"]},
                    "task": {"family": task["family"], "workflow": "web_interruption_" + task["disturbance"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 2 if step >= 2 and task["disturbance"] == "mid_batch_revision" else 1, "coverage": {"app_family": "browser_form", "skill": "interruption_" + task["disturbance"], "difficulty": 4, "modality": "web_ui", "loading_behavior": "mid_batch_interruption", "correction_type": task["disturbance"], "language": "en"}},
                    "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                    "dedup": {"key": stable_hash({"family": task["family"], "goal": active_task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
                }
                decisions.append(rec)
                outcomes.append(step_outcome(step, target, check["step_verified"], dispatch_ms=dispatch_ms))
                recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "result", "reason")})
                timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
                if not check["step_verified"]: break
            final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
            for i, rec in enumerate(decisions):
                rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
                rec["audit_only"]["episode_verified"] = final_ok
                if not final_ok: rec["audit_only"]["grade"] = "C"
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
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {"family": task["family"], "workflow": "web_interruption_" + task["disturbance"], "seed": seed, "instruction": task["instruction"], "disturbance": task["disturbance"], "leakage_group": task["leakage_group"], "split_group": task["split_group"]}, "actor": actor, "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def _interruption_seed_worker(args):
    seed, headless = args
    return collect_interruption_episode(seed, headless=headless)


def collect_interruption_batch(episodes=12, start_seed=240000, headless=True, workers=4):
    seeds = [start_seed + i * 41 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_interruption_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_interruption_episode(s, headless=headless) for s in seeds]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
