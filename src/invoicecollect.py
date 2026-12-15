import json
import random
import traceback

from fixture_server import FixtureState, start_server
from feedback import execution_feedback, step_outcome
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

VENDORS = ["Northstar Electric", "Beacon Plumbing", "Summit HVAC", "Ironclad Framing", "Canyon Concrete", "Blueline Glass"]
COST_CODES = ["01-120", "03-310", "05-540", "09-910", "26-020", "32-410"]
STATUSES = ["Needs review", "Variance", "Matched", "On hold"]


def generate_invoice_task(seed, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"webinvoice-{seed:08x}"
    rows = []
    for i in range(36):
        rows.append({
            "id": f"INV-{1000 + ((seed * 37 + i * 173) % 8800)}",
            "vendor": VENDORS[(seed + i * 2) % len(VENDORS)],
            "status": STATUSES[(seed // 2 + i) % len(STATUSES)],
            "due": f"2026-{1 + (seed + i) % 12:02d}-{1 + (seed * 3 + i * 5) % 28:02d}",
            "amount": f"${1800 + ((seed * 19 + i * 733) % 92000):,}",
        })
    target = dict(rows[(seed * 7) % len(rows)])
    target["status"] = "Needs review"
    target["vendor"] = VENDORS[(seed + 3) % len(VENDORS)]
    target["id"] = f"INV-{2100 + ((seed * 53) % 7600)}"
    for i, row in enumerate(rows):
        if row["id"] == target["id"]:
            rows[i] = dict(target)
            break
    else:
        rows[(seed * 7) % len(rows)] = dict(target)
    cost_code = COST_CODES[(seed // 5) % len(COST_CODES)]
    tax = f"{25 + ((seed * 17) % 900)}.{(seed * 13) % 100:02d}"
    templates = [
        "Approve invoice {invoice} from {vendor}. Use cost code {code}, enter tax ${tax}, verify scope, and confirm approval.",
        "Review and approve {invoice} for {vendor}: cost code {code}, tax ${tax}, scope verified.",
        "Complete approval of {vendor} invoice {invoice} with {code} and ${tax} tax after verifying scope.",
    ]
    instruction = templates[seed % len(templates)].format(invoice=target["id"], vendor=target["vendor"], code=cost_code, tax=tax)
    return {
        "schema_version": "task.web_invoice.v1", "episode_id": episode_id, "seed": seed,
        "family": "controlled_web_invoice_approval", "primary_origin": "controlled_web",
        "instruction": instruction, "rows": rows, "target": target, "vendor": target["vendor"],
        "cost_code": cost_code, "tax": tax, "vendors": VENDORS, "cost_codes": COST_CODES,
        "leakage_group": f"web-invoice-seedgroup-{seed % 31}", "split_group": f"web-invoice-seed-{seed % 31}",
    }


def invoice_state(page):
    return page.evaluate(
        """() => ({
            vendor: document.getElementById('vendor-filter').value,
            query: document.getElementById('invoice-search').value,
            visible_ids: Array.from(document.querySelectorAll('tbody tr')).map(r => r.dataset.id),
            selected: (document.querySelector('tbody tr.selected')||{}).dataset ? document.querySelector('tbody tr.selected').dataset.id : '',
            cost_code: document.getElementById('cost-code').value,
            tax: document.getElementById('tax-amount').value,
            verified: document.getElementById('scope-verified').checked,
            modal: getComputedStyle(document.getElementById('modalback')).display !== 'none',
            message: document.getElementById('message').textContent
        })"""
    )


def invoice_verify(task, action, after, submission=None):
    expected = observed = None; ok = False
    target_id = task["target"]["id"]
    if action["op"] == "select" and action["control"] == "vendor-filter":
        expected = {"vendor": task["vendor"], "target_visible": True}
        observed = {"vendor": after.get("vendor"), "target_visible": target_id in (after.get("visible_ids") or [])}
        ok = observed == expected
    elif action["op"] == "type" and action["control"] == "invoice-search":
        expected = {"query": target_id, "target_visible": True}
        observed = {"query": after.get("query"), "target_visible": target_id in (after.get("visible_ids") or [])}
        ok = observed == expected
    elif action["op"] == "click" and action["control"].startswith("row-"):
        expected = {"selected": target_id}; observed = {"selected": after.get("selected")}; ok = observed == expected
    elif action["op"] == "select" and action["control"] == "cost-code":
        expected = task["cost_code"]; observed = after.get("cost_code"); ok = observed == expected
    elif action["op"] == "type" and action["control"] == "tax-amount":
        expected = task["tax"]; observed = after.get("tax"); ok = observed == expected
    elif action["op"] == "click" and action["control"] == "scope-verified":
        expected = True; observed = after.get("verified"); ok = observed is True
    elif action.get("control") == "approve-button":
        expected = {"modal": True}; observed = {"modal": after.get("modal")}; ok = observed == expected
    elif action.get("control") == "confirm-button":
        expected = {"submitted": True, "success_prefix": "Approved"}
        observed = {"submission": submission, "message": after.get("message")}
        ok = bool(submission) and after.get("message", "").startswith("Approved")
    elif action["op"] == "report_result":
        expected = {"invoice_id": target_id, "vendor": task["vendor"], "cost_code": task["cost_code"], "tax": task["tax"], "verified": True}
        observed = {k: (submission or {}).get(k) for k in expected}
        ok = observed == expected
    return {"check": "web_invoice_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"invoice_table_present": True}}


def read_submission(path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def collect_invoice_episode(seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright
    task = generate_invoice_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState(); state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 811)
    viewport = {"width": 1080 + (seed % 4) * 90, "height": 830 + (seed % 3) * 50, "device_scale_factor": 1}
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
            page.goto(f"http://127.0.0.1:{port}/invoice?episode={episode_id}", wait_until="networkidle")
            edit_actions = [
                {"op": "select", "control": "cost-code", "value": task["cost_code"]},
                {"op": "type", "control": "tax-amount", "text": task["tax"]},
                {"op": "click", "control": "scope-verified"},
            ]
            random.Random(("field-order", episode_id, task["seed"])).shuffle(edit_actions)
            planned = [
                {"op": "select", "control": "vendor-filter", "value": task["vendor"]},
                {"op": "type", "control": "invoice-search", "text": task["target"]["id"]},
                {"op": "click", "control": "row-" + task["target"]["id"]},
            ] + edit_actions + [
                {"op": "click", "control": "approve-button"},
                {"op": "click", "control": "confirm-button"},
                {"op": "report_result", "result": "approved"},
            ]
            submission = None; recent = []
            outcomes = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("select", "type", "click") and action["control"] not in mapping:
                    raise RuntimeError(f"missing control {action['control']}")
                dispatch_start = monotonic_ms()
                selector = f"[data-control='{action['control']}']" if action["op"] in ("select", "type", "click") else None
                if action["op"] == "select":
                    page.select_option(selector, action["value"])
                elif action["op"] == "type":
                    page.fill(selector, action["text"])
                elif action.get("control") == "scope-verified":
                    page.click(selector)
                elif action.get("control") == "approve-button":
                    page.click(selector)
                    page.wait_for_selector("#modalback", state="visible", timeout=2500)
                elif action.get("control") == "confirm-button":
                    with page.expect_response(lambda resp: resp.url.endswith("/api/invoice-approval") and resp.request.method == "POST", timeout=5000):
                        page.click(selector)
                    page.wait_for_timeout(120)
                elif action["op"] == "click":
                    page.click(selector)
                page.wait_for_timeout(50)
                dispatch_ms = monotonic_ms() - dispatch_start
                after = invoice_state(page)
                submission = read_submission(state.export_dir / f"{episode_id}-invoice-approval.json")
                check = invoice_verify(task, action, after, submission)
                target = dict(action)
                if action["op"] in ("select", "type", "click"):
                    target["ref"] = mapping[action["control"]]
                    target["control_key"] = action["control"]
                target.pop("control", None)
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": {k: obs[k] for k in ("frame_id", "image", "image_sha256", "size_px", "pixel_density", "coordinate_space", "controls", "capture_monotonic_ms", "cursor", "held_modifiers", "frame_state", "frame_state_reason")}, "execution_feedback": execution_feedback(outcomes)},
                    "target": target,
                    "provenance": {"source_id": "generated:web_invoice_fixture", "source_revision": "web_invoice.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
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
                if not final_ok: rec["audit_only"]["grade"] = "C"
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
        "task": {k: task[k] for k in ("family", "seed", "instruction", "vendor", "cost_code", "leakage_group", "split_group")},
        "actor": actor, "start": started, "end": ended, "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error,
        "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def _invoice_seed_worker(args):
    seed, headless = args
    return collect_invoice_episode(seed, headless=headless)


def collect_invoice_batch(episodes=20, start_seed=200000, headless=True, workers=1):
    seeds = [start_seed + i * 41 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_invoice_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_invoice_episode(s, headless=headless) for s in seeds]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
