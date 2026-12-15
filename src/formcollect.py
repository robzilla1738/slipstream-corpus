import json
import random
import traceback

from fixture_server import TRADES, FixtureState, start_server
from feedback import execution_feedback, step_outcome
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

PRIORITIES = ["Low", "Normal", "High", "Critical"]
CODES = ["01-100", "03-300", "05-500", "09-900", "26-010"]


def generate_form_task(seed, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"webform-{seed:08x}"
    trade = TRADES[(seed + 1) % len(TRADES)]
    priority = PRIORITIES[(seed // 3) % len(PRIORITIES)]
    amount = str(1200 + ((seed * 197) % 88000))
    date = f"2026-{1 + seed % 12:02d}-{1 + (seed * 7) % 28:02d}"
    code = CODES[(seed // 5) % len(CODES)]
    nouns = ["panel relocation", "pipe reroute", "duct resize", "beam penetration", "mix adjustment", "door hardware", "fixture substitution"]
    description = f"Coordinate the {rng.choice(nouns)} for area {chr(65 + seed % 8)}-{seed % 40 + 1}."
    templates = [
        "Submit a {priority} {trade} change order for ${amount}, needed by {date}",
        "Enter and confirm the {trade} change order: {priority} priority, ${amount}, due {date}",
        "Create a {priority} {trade} change order with amount ${amount} and need-by date {date}",
    ]
    instruction = templates[seed % len(templates)].format(priority=priority.lower(), trade=trade.lower(), amount=amount, date=date) + f". Use cost code {code}; request bundle {seed}."
    return {
        "schema_version": "task.web_form.v1",
        "episode_id": episode_id,
        "seed": seed,
        "family": "controlled_web_change_order_form",
        "primary_origin": "controlled_web",
        "instruction": instruction,
        "trade": trade,
        "priority": priority,
        "amount": amount,
        "date": date,
        "code": code,
        "description": description,
        "trades": TRADES,
        "leakage_group": f"web-form-seedgroup-{seed % 23}",
        "split_group": f"web-form-seed-{seed % 23}",
    }


def form_state(page):
    return page.evaluate(
        """() => ({
            trade: document.getElementById('co-trade').value,
            amount: document.getElementById('co-amount').value,
            date: document.getElementById('co-date').value,
            code: document.getElementById('co-code').value,
            description: document.getElementById('co-description').value,
            priority: (document.querySelector('input[name=priority]:checked')||{}).value || '',
            modal: getComputedStyle(document.getElementById('modalback')).display !== 'none',
            error: document.getElementById('error').textContent
        })"""
    )


def form_verify(task, action, after, submission=None):
    expected = observed = None
    ok = False
    if action["op"] == "select":
        expected = task["trade"]; observed = after.get("trade"); ok = observed == expected
    elif action["op"] == "type":
        key = action["state_key"]
        expected = action["text"]; observed = after.get(key); ok = observed == expected
    elif action["op"] == "click" and action["control"].startswith("priority-"):
        expected = task["priority"]; observed = after.get("priority"); ok = observed == expected
    elif action.get("control") == "submit-button":
        expected = {"modal": True}; observed = {"modal": after.get("modal")}; ok = observed == expected
    elif action.get("control") == "confirm-button":
        expected = {"submitted": True, "success_prefix": "Submitted"}; observed = {"submission": submission, "error": after.get("error")}; ok = bool(submission) and after.get("error", "").startswith("Submitted")
    elif action["op"] == "report_result":
        expected = {
            "trade": task["trade"], "amount": task["amount"], "priority": task["priority"], "date": task["date"], "code": task["code"], "description": task["description"]
        }
        observed = {k: (submission or {}).get(k) for k in expected}
        ok = observed == expected
    return {"check": "web_change_order_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"form_present": True}}


def read_submission(path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def collect_form_episode(seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright

    task = generate_form_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState()
    state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 447)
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
            field_actions = [
                {"op": "select", "control": "co-trade", "value": task["trade"]},
                {"op": "type", "control": "co-amount", "state_key": "amount", "text": task["amount"]},
                {"op": "click", "control": "priority-" + task["priority"].lower()},
                {"op": "type", "control": "co-date", "state_key": "date", "text": task["date"]},
                {"op": "type", "control": "co-code", "state_key": "code", "text": task["code"]},
                {"op": "type", "control": "co-description", "state_key": "description", "text": task["description"]},
            ]
            random.Random(("field-order", episode_id, task["seed"])).shuffle(field_actions)
            planned = field_actions + [
                {"op": "click", "control": "submit-button"},
                {"op": "click", "control": "confirm-button"},
                {"op": "report_result", "result": "submitted"},
            ]
            submission = None; recent = []
            outcomes = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("select", "type", "click") and action["control"] not in mapping:
                    raise RuntimeError(f"missing control {action['control']}")
                before = form_state(page); dispatch_start = monotonic_ms()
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
                submission_path = state.export_dir / f"{episode_id}-change-order.json"
                submission = read_submission(submission_path)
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
                    "provenance": {"source_id": "generated:web_change_order_fixture", "source_revision": "web_change_order.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                    "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1},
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
        "task": {k: task[k] for k in ("family", "seed", "instruction", "trade", "priority", "leakage_group", "split_group")},
        "actor": actor, "start": started, "end": ended, "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error,
        "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def _form_seed_worker(args):
    seed, headless = args
    return collect_form_episode(seed, headless=headless)


def collect_form_batch(episodes=20, start_seed=20000, headless=True, workers=1):
    seeds = [start_seed + i * 29 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_form_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_form_episode(s, headless=headless) for s in seeds]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
