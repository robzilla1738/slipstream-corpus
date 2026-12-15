import csv
import json
import random
import time
import traceback
from pathlib import Path

from fixture_server import STATUSES, TRADES, FixtureState, start_server
from util import (
    DATA_ROOT,
    PROJECT_ROOT,
    append_jsonl,
    content_address_blob,
    compress_image_bytes,
    monotonic_ms,
    image_stats,
    random_ref,
    sha256_bytes,
    stable_hash,
    stable_json,
    utc_now,
    write_json_atomic,
    write_bytes_atomic,
)

CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
]


def generate_register_task(seed: int, episode_id: str = None) -> dict:
    rng = random.Random(seed)
    episode_id = episode_id or f"webreg-{seed:08x}"
    trade = TRADES[seed % len(TRADES)]
    status = STATUSES[seed % len(STATUSES)]
    rows = []
    # Guarantee matching rows and close distractors, then fill with a deterministic mixture.
    for i in range(24):
        if i < 3:
            rtrade, rstatus = trade, status
        elif i < 6:
            rtrade, rstatus = trade, STATUSES[(STATUSES.index(status) + 1 + i) % len(STATUSES)]
        elif i < 9:
            rtrade, rstatus = TRADES[(TRADES.index(trade) + 1 + i) % len(TRADES)], status
        else:
            rtrade = TRADES[rng.randrange(len(TRADES))]
            rstatus = STATUSES[rng.randrange(len(STATUSES))]
        ident = f"SUB-{seed % 97:02d}-{i+1:03d}"
        rows.append({
            "id": ident,
            "title": rng.choice(["Panel schedule", "Pipe layout", "Duct package", "Beam shop drawing", "Mix design", "Fixture schedule", "Detail revision"]) + f" {i+1}",
            "trade": rtrade,
            "status": rstatus,
            "updated": f"2026-{1 + (seed + i) % 11:02d}-{1 + (seed * 3 + i * 5) % 28:02d}",
            "amount": f"${(500 + ((seed * 31 + i * 137) % 9000)):,}",
        })
    rng.shuffle(rows)
    expected_ids = [r["id"] for r in rows if r["trade"] == trade and r["status"] == status]
    templates = [
        "Export only {status} {trade} submittals",
        "Create the CSV for just the {status} {trade} rows",
        "Filter the register to {status} {trade} submittals and export them",
        "Produce an export containing only {trade} items marked {status}",
    ]
    style = templates[seed % len(templates)].format(status=status.lower(), trade=trade.lower())
    instruction = f"{style} for synthetic project bundle {seed}."
    return {
        "schema_version": "task.web_register.v1",
        "episode_id": episode_id,
        "seed": seed,
        "family": "controlled_web_project_register",
        "primary_origin": "controlled_web",
        "instruction": instruction,
        "trade": trade,
        "status": status,
        "rows": rows,
        "expected_ids": expected_ids,
        "leakage_group": f"web-register-seedgroup-{seed % 19}",
        "split_group": f"web-register-seed-{seed % 19}",
    }


def expected_filtered_ids(task, trade=None, status=None, search=""):
    trade = task["trade"] if trade is None else trade
    status = task["status"] if status is None else status
    search = (search or "").lower()
    return [
        r["id"] for r in task["rows"]
        if (trade == "All" or r["trade"] == trade)
        and (status == "All" or r["status"] == status)
        and (not search or search in (r["title"] + " " + r["id"]).lower())
    ]


def browser_state(page):
    return page.evaluate(
        """() => ({
            trade: document.getElementById('trade').value,
            status: document.getElementById('status').value,
            search: document.getElementById('search').value,
            visible_ids: Array.from(document.querySelectorAll('#rows tr')).map(x=>x.dataset.rowId),
            count_text: document.getElementById('count').textContent,
            toast: document.getElementById('toast').textContent
        })"""
    )


def enumerate_controls(page, rng):
    raw = page.evaluate(
        """() => Array.from(document.querySelectorAll('[data-control]')).filter(el=>{
            const r=el.getBoundingClientRect(); const s=getComputedStyle(el);
            return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'
        }).map(el=>{
            const r=el.getBoundingClientRect();
            return {key:el.dataset.control, tag:el.tagName.toLowerCase(), role:el.getAttribute('role')||el.tagName.toLowerCase(),
              label:el.getAttribute('aria-label')||el.textContent.trim()||el.id,
              value:el.value||el.textContent.trim(), box:[r.x,r.y,r.x+r.width,r.y+r.height],
              disabled:!!el.disabled, collapsed:el.tagName.toLowerCase()==='details'?!el.open:undefined, parent:'toolbar'}
        })"""
    )
    controls = []
    mapping = {}
    for item in raw:
        ref = random_ref(rng)
        item = dict(item)
        item["ref"] = ref
        item["box"] = [round(float(x), 2) for x in item["box"]]
        controls.append(item)
        mapping[item["key"]] = ref
    return controls, mapping


def capture_observation(page, episode_dir, episode_id, step, rng, viewport, frame_state=None):
    shot = page.screenshot(type="jpeg", quality=88, full_page=False)
    compressed = compress_image_bytes(shot, max_width=768, quality=50)
    blob = content_address_blob(compressed["data"], ".webp")
    frame_id = f"{episode_id}-f{step:02d}-{blob['sha256'][:10]}"
    frame_path = PROJECT_ROOT / blob["path"]
    stats = image_stats(frame_path)
    controls, mapping = enumerate_controls(page, rng)
    scale = compressed["scale"]
    if scale != 1:
        controls = [dict(c, box=[round(float(x) * scale, 2) for x in c["box"]]) for c in controls]
    try:
        ready_state = page.evaluate("() => document.readyState")
    except Exception:
        ready_state = "unknown"
    obs = {
        "frame_id": frame_id,
        "image": blob["path"],
        "image_sha256": blob["sha256"],
        "size_px": [compressed["width"], compressed["height"]],
        "source_size_px": [compressed["source_width"], compressed["source_height"]],
        "storage_format": compressed["format"],
        "pixel_density": viewport.get("device_scale_factor", 1),
        "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)"},
        "controls": controls,
        "capture_monotonic_ms": monotonic_ms(),
        "png_stats": stats,
    }
    from feedback import annotate_browser_observation
    annotate_browser_observation(obs, ready_state=ready_state, frame_state=frame_state)
    write_json_atomic(episode_dir / "observations" / f"{frame_id}.json", obs)
    return obs, mapping


def verify_step(task, action, before, after, export_info=None):
    expected = None
    observed = None
    ok = False
    invariant = {"row_count_text_present": bool(after.get("count_text"))}
    if action["op"] == "select" and action["control"] == "trade-filter":
        expected = {"trade": task["trade"], "visible_ids": expected_filtered_ids(task, trade=task["trade"], status="All")}
        observed = {"trade": after.get("trade"), "visible_ids": after.get("visible_ids")}
        ok = observed == expected
    elif action["op"] == "select" and action["control"] == "status-filter":
        expected = {"trade": task["trade"], "status": task["status"], "visible_ids": expected_filtered_ids(task)}
        observed = {"trade": after.get("trade"), "status": after.get("status"), "visible_ids": after.get("visible_ids")}
        ok = observed == expected
    elif action["op"] == "click" and action["control"] == "export-button":
        expected = {"toast_prefix": "Exported", "export_rows": task["expected_ids"]}
        observed = {"toast": after.get("toast"), "export_rows": (export_info or {}).get("row_ids")}
        ok = str(after.get("toast", "")).startswith("Exported") and (export_info or {}).get("row_ids") == task["expected_ids"]
    elif action["op"] == "report_result":
        expected = {"exported_ids": task["expected_ids"]}
        observed = {"exported_ids": (export_info or {}).get("row_ids")}
        ok = observed == expected
    return {"check": "web_register_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": invariant}


def read_export_csv(path: Path):
    if not path.exists():
        return {"exists": False, "row_ids": None, "rows": []}
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return {"exists": True, "row_ids": [r["id"] for r in rows], "rows": rows, "sha256": sha256_bytes(path.read_bytes())}


def chrome_executable():
    for p in CHROME_PATHS:
        if Path(p).exists():
            return p
    return None


def collect_web_episode(seed: int, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright

    task = generate_register_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / "controlled_web_project_register" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    state = FixtureState()
    state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 991)
    viewport = {"width": 1120 + (seed % 4) * 80, "height": 800 + (seed % 3) * 60, "device_scale_factor": 1}
    started = utc_now()
    timings = {"launch_ms": None, "actions": []}
    decisions = []
    final_ok = False
    error = None
    try:
        t0 = monotonic_ms()
        with sync_playwright() as p:
            executable = chrome_executable()
            kwargs = {"headless": headless}
            if executable:
                kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs)
            timings["launch_ms"] = monotonic_ms() - t0
            context = browser.new_context(viewport={"width": viewport["width"], "height": viewport["height"]}, device_scale_factor=viewport["device_scale_factor"])
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{port}/?episode={episode_id}", wait_until="networkidle")
            planned = [
                {"op": "select", "control": "trade-filter", "value": task["trade"]},
                {"op": "select", "control": "status-filter", "value": task["status"]},
                {"op": "click", "control": "export-button"},
                {"op": "report_result", "result": "exported"},
            ]
            export_info = {"row_ids": None}
            recent = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("select", "click") and action["control"] not in mapping:
                    raise RuntimeError(f"missing control {action['control']}")
                target = dict(action)
                if action["op"] in ("select", "click"):
                    target["ref"] = mapping[action["control"]]
                target.pop("control", None)
                before_state = browser_state(page)
                dispatch_start = monotonic_ms()
                if action["op"] == "select":
                    page.select_option(f"[data-control='{action['control']}']", action["value"])
                    page.wait_for_timeout(80 + seed % 40)
                elif action["op"] == "click":
                    with page.expect_response(lambda resp: resp.url.endswith("/api/export") and resp.request.method == "POST", timeout=5000):
                        page.click(f"[data-control='{action['control']}']")
                    page.wait_for_timeout(80)
                elif action["op"] == "report_result":
                    pass
                dispatch_ms = monotonic_ms() - dispatch_start
                after_state = browser_state(page)
                export_path = state.export_dir / f"{episode_id}.csv"
                if export_path.exists():
                    export_info = read_export_csv(export_path)
                check = verify_step(task, action, before_state, after_state, export_info)
                post_obs = None
                if step < len(planned):
                    # Post frame references are observations captured before the next decision; link after capture.
                    post_obs = None
                decision_id = f"{episode_id}-d{step:02d}"
                target_repr = dict(target)
                if action["op"] in ("select", "click"):
                    target_repr["control_key"] = action["control"]
                record = {
                    "schema_version": "slipstream.decision.v1",
                    "decision_id": decision_id,
                    "episode_id": episode_id,
                    "step": step,
                    "input": {
                        "goal": task["instruction"],
                        "recent": recent[-4:],
                        "observation": {
                            "frame_id": obs["frame_id"],
                            "image": obs["image"],
                            "image_sha256": obs["image_sha256"],
                            "size_px": obs["size_px"],
                            "pixel_density": obs["pixel_density"],
                            "coordinate_space": obs["coordinate_space"],
                            "controls": obs["controls"],
                            "capture_monotonic_ms": obs["capture_monotonic_ms"],
                        },
                    },
                    "target": target_repr,
                    "provenance": {
                        "source_id": "generated:web_register_fixture",
                        "source_revision": "web_register.v1",
                        "primary_origin": "controlled_web",
                        "actor": actor,
                        "synthetic": True,
                        "human_demonstration": False,
                        "permission": "original_generated_fixture",
                    },
                    "task": {
                        "family": task["family"],
                        "seed": seed,
                        "leakage_group": task["leakage_group"],
                        "split_group": task["split_group"],
                        "instruction_revision": 1,
                    },
                    "audit_only": {
                        "pre_frame": obs["frame_id"],
                        "post_frame": None,
                        "check": check["check"],
                        "expected": check["expected"],
                        "observed": check["observed"],
                        "invariants": check["invariants"],
                        "step_verified": check["step_verified"],
                        "episode_verified": None,
                        "grade": "A" if check["step_verified"] else "C",
                        "timings": {"dispatch_ms": dispatch_ms},
                        "export_sha256": export_info.get("sha256"),
                    },
                    "dedup": {
                        "key": stable_hash({
                            "family": task["family"],
                            "goal": task["instruction"],
                            "frame": obs["image_sha256"],
                            "target": target_repr,
                            "step": step,
                        })
                    },
                }
                decisions.append(record)
                recent.append({k: v for k, v in target_repr.items() if k in ("op", "ref", "value", "result")})
                timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
                if not check["step_verified"]:
                    break
            final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
            # Link post frames now that all pre-frame observations exist.
            for i, rec in enumerate(decisions):
                if i + 1 < len(decisions):
                    rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
                else:
                    rec["audit_only"]["post_frame"] = rec["input"]["observation"]["frame_id"] if rec["target"].get("op") == "report_result" else None
                rec["audit_only"]["episode_verified"] = final_ok
                if not final_ok:
                    rec["audit_only"]["grade"] = "C"
            browser.close()
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        server.shutdown()
        server.server_close()
    ended = utc_now()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        payload = "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode("utf-8")
        write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
    episode_summary = {
        "schema_version": "slipstream.episode.v1",
        "episode_id": episode_id,
        "task": {k: task[k] for k in ("family", "seed", "instruction", "trade", "status", "leakage_group", "split_group")},
        "actor": actor,
        "start": started,
        "end": ended,
        "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"),
        "final_verdict": "pass" if final_ok else "fail",
        "error": error,
        "decision_count": len(decisions),
        "accepted_decision_count": len(decisions) if final_ok else 0,
        "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)},
        "timings": timings,
        "expected_ids": task["expected_ids"],
        "export": export_info if 'export_info' in locals() else None,
    }
    write_json_atomic(episode_dir / "episode.json", episode_summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def _collect_seed_worker(args):
    seed, headless = args
    return collect_web_episode(seed, headless=headless)


def collect_web_batch(episodes=25, start_seed=1000, headless=True, workers=1):
    seeds = [start_seed + i * 17 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_collect_seed_worker, [(s, headless) for s in seeds])
    else:
        results = [collect_web_episode(s, headless=headless) for s in seeds]
    return {
        "episodes": len(results),
        "ok_episodes": sum(1 for r in results if r["ok"]),
        "accepted_decisions": sum(r["decisions"] for r in results),
        "workers": workers,
        "results": results,
    }
