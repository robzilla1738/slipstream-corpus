import json
import random
import traceback

from fixture_server import TRADES, FixtureState, start_server
from feedback import execution_feedback, step_outcome
from util import DATA_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

GRID_STATUSES = ["Open", "In review", "Answered", "Closed"]
TITLES = ["Door hardware conflict", "Ceiling access", "Pipe penetration", "Panel clearance", "Slab edge detail", "Fixture rough-in"]


def generate_grid_task(seed, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"webgrid-{seed:08x}"
    rows = []
    target_index = rng.randrange(18)
    id_prefix = rng.randrange(900)
    target_id = f"RFI-{id_prefix:02d}-{target_index + 1:03d}"
    target_status = GRID_STATUSES[rng.randrange(len(GRID_STATUSES))]
    target_note = f"Confirm response with lead {seed % 7 + 1} before Friday."
    for i in range(18):
        rid = f"RFI-{id_prefix:02d}-{i + 1:03d}"
        status = GRID_STATUSES[rng.randrange(len(GRID_STATUSES))]
        if i == target_index and status == target_status:
            status = GRID_STATUSES[(GRID_STATUSES.index(target_status) + 1) % len(GRID_STATUSES)]
        rows.append({
            "id": rid,
            "title": rng.choice(TITLES) + f" {1 + rng.randrange(4)}",
            "trade": rng.choice(TRADES),
            "status": status,
            "note": "",
        })
    templates = [
        "Set {target_id} to {target_status} and save the coordination note",
        "Find {target_id}, change its status to {target_status}, add the note, and save it",
        "Update row {target_id}: status {target_status}, then save the coordination note",
    ]
    instruction = templates[seed % len(templates)].format(target_id=target_id, target_status=target_status) + f" for bundle {seed}: '{target_note}'"
    return {
        "schema_version": "task.web_grid.v1", "episode_id": episode_id, "seed": seed, "family": "controlled_web_rfi_grid", "primary_origin": "controlled_web",
        "instruction": instruction, "target_id": target_id, "target_status": target_status, "target_note": target_note,
        "rows": rows, "statuses": GRID_STATUSES, "leakage_group": f"web-grid-seedgroup-{seed % 29}", "split_group": f"web-grid-seed-{seed % 29}",
    }


def grid_state(page, target_id):
    return page.evaluate(
        """(id) => ({
            search: document.getElementById('grid-search').value,
            visible_ids: Array.from(document.querySelectorAll('#rows tr')).filter(x=>x.style.display!=='none').map(x=>x.dataset.rowId),
            status: (document.querySelector(`[data-control='status-${id}']`)||{}).value,
            note: (document.querySelector(`[data-control='note-${id}']`)||{}).value,
            toast: document.getElementById('toast').textContent
        })""",
        target_id,
    )


def grid_verify(task, action, after, save):
    expected = observed = None; ok = False
    if action.get("control") == "grid-search":
        expected = task["target_id"]; observed = {"search": after.get("search"), "visible_ids": after.get("visible_ids")}
        ok = after.get("search") == task["target_id"] and after.get("visible_ids") == [task["target_id"]]
    elif action.get("op") == "select":
        expected = task["target_status"]; observed = after.get("status"); ok = observed == expected
    elif action.get("op") == "type":
        expected = task["target_note"]; observed = after.get("note"); ok = observed == expected
    elif action.get("control", "").startswith("save-"):
        expected = {"row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"]}
        observed = {k: (save or {}).get(k) for k in expected}; observed["toast"] = after.get("toast")
        ok = observed["row_id"] == expected["row_id"] and observed["status"] == expected["status"] and observed["note"] == expected["note"] and after.get("toast") == f"Saved {task['target_id']}"
    elif action.get("op") == "report_result":
        expected = {"row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"]}
        observed = {k: (save or {}).get(k) for k in expected}; ok = observed == expected
    return {"check": "web_rfi_grid_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"target_row_present": task["target_id"] in (after.get("visible_ids") or [task["target_id"]])}}


def collect_grid_episode(seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright
    task = generate_grid_task(seed, episode_id); episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True); (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState(); state.register_task(task); server, state, port = start_server(state)
    rng = random.Random(seed + 733); viewport = {"width": 1100 + (seed % 3) * 90, "height": 820 + (seed % 4) * 40, "device_scale_factor": 1}
    started = utc_now(); decisions = []; timings = {"launch_ms": None, "actions": []}; error = None; final_ok = False; save = None
    try:
        t0 = monotonic_ms()
        with sync_playwright() as p:
            kwargs = {"headless": headless}; executable = chrome_executable()
            if executable: kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs); timings["launch_ms"] = monotonic_ms() - t0
            page = browser.new_context(viewport={"width": viewport["width"], "height": viewport["height"]}, device_scale_factor=1).new_page()
            page.goto(f"http://127.0.0.1:{port}/grid?episode={episode_id}", wait_until="networkidle")
            tid = task["target_id"]
            planned = [
                {"op": "type", "control": "grid-search", "text": tid},
                {"op": "select", "control": f"status-{tid}", "value": task["target_status"]},
                {"op": "type", "control": f"note-{tid}", "text": task["target_note"]},
                {"op": "click", "control": f"save-{tid}"},
                {"op": "report_result", "result": "saved"},
            ]
            recent = []
            outcomes = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("type", "select", "click") and action["control"] not in mapping:
                    raise RuntimeError(f"missing control {action['control']}")
                dispatch_start = monotonic_ms()
                if action["op"] == "type": page.fill(f"[data-control='{action['control']}']", action["text"])
                elif action["op"] == "select": page.select_option(f"[data-control='{action['control']}']", action["value"])
                elif action.get("control", "").startswith("save-"):
                    with page.expect_response(lambda resp: resp.url.endswith("/api/grid-save") and resp.request.method == "POST", timeout=5000):
                        page.click(f"[data-control='{action['control']}']")
                    page.wait_for_timeout(100)
                page.wait_for_timeout(50)
                dispatch_ms = monotonic_ms() - dispatch_start
                after = grid_state(page, tid)
                save_path = state.export_dir / f"{episode_id}-grid-save.json"
                save = json.loads(save_path.read_text()) if save_path.exists() else save
                check = grid_verify(task, action, after, save)
                target = dict(action)
                if action["op"] in ("type", "select", "click"):
                    target["ref"] = mapping[action["control"]]; target["control_key"] = action["control"]
                target.pop("control", None)
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": {k: obs[k] for k in ("frame_id", "image", "image_sha256", "size_px", "pixel_density", "coordinate_space", "controls", "capture_monotonic_ms", "cursor", "held_modifiers", "frame_state", "frame_state_reason")}, "execution_feedback": execution_feedback(outcomes)},
                    "target": target,
                    "provenance": {"source_id": "generated:web_rfi_grid_fixture", "source_revision": "web_rfi_grid.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                    "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1},
                    "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "save_sha256": sha256_bytes(json.dumps(save, sort_keys=True).encode()) if save else None},
                    "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
                }
                decisions.append(rec); outcomes.append(step_outcome(step, target, check["step_verified"], dispatch_ms=dispatch_ms)); recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "result")})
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
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode("utf-8"))
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {k: task[k] for k in ("family", "seed", "instruction", "target_id", "target_status", "leakage_group", "split_group")}, "actor": actor, "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(DATA_ROOT.parent))}


def _grid_seed_worker(args):
    seed, headless = args
    return collect_grid_episode(seed, headless=headless)


def collect_grid_batch(episodes=50, start_seed=60000, headless=True, workers=1):
    seeds = [start_seed + i * 31 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_grid_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_grid_episode(s, headless=headless) for s in seeds]
    return {"episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
