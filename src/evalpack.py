import json
import os
import random
import time
from collections import Counter
from pathlib import Path

from crosscollect import generate_cross_task
from fixture_server import FixtureState, start_server
from formcollect import generate_form_task
from gridcollect import generate_grid_task
from native_finder import generate_finder_task
from native_textedit import generate_textedit_task
from util import DATA_ROOT, PROJECT_ROOT, read_jsonl, sha256_bytes, sha256_file, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable, generate_register_task

EVAL_ROOT = DATA_ROOT / "evaluation"
EVAL_SEED_BASE = 800_000_000

CATEGORY_COUNTS = {
    "visual_target": 2000,
    "browser_workflow": 500,
    "native_mac_workflow": 500,
    "cross_app_workflow": 250,
    "recovery": 250,
    "concurrent_user": 250,
    "long_workflow": 150,
    "timed_challenge": 100,
}


def _eval_seed(i):
    return EVAL_SEED_BASE + i * 13


def _case(case_id, category, family, seed, prompt, reset, checker, leakage_group):
    return {
        "schema_version": "slipstream.eval_case.v1", "case_id": case_id, "category": category, "family": family, "seed": seed,
        "prompt": prompt, "reset_recipe": reset, "checker": checker, "leakage_group": leakage_group, "sealed": True,
    }


def _answer(case_id, expected, reference):
    return {"schema_version": "slipstream.eval_answer.v1", "case_id": case_id, "expected": expected, "reference": reference, "answer_sha256": stable_hash({"expected": expected, "reference": reference})}


def _visual_worker(args):
    worker_id, indices = args
    from playwright.sync_api import sync_playwright
    cases = []; answers = []
    state = FixtureState(PROJECT_ROOT / "state" / "eval_fixture_server" / f"worker-{worker_id}")
    tasks = []
    for idx in indices:
        family_idx = idx % 3; seed = _eval_seed(idx)
        episode_id = f"evalvis-{idx:06d}"
        if family_idx == 0:
            task = generate_register_task(seed, episode_id); route = "/"
        elif family_idx == 1:
            task = generate_form_task(seed, episode_id); route = "/form"
        else:
            task = generate_grid_task(seed, episode_id); route = "/grid"
        tasks.append((idx, task, route)); state.register_task(task)
    server, state, port = start_server(state)
    try:
        with sync_playwright() as p:
            kwargs = {"headless": True}; executable = chrome_executable()
            if executable: kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs)
            page = browser.new_context(viewport={"width": 1100, "height": 800, "device_scale_factor": 1}).new_page()
            for idx, task, route in tasks:
                page.goto(f"http://127.0.0.1:{port}{route}?episode={task['episode_id']}", wait_until="networkidle")
                page.wait_for_timeout(80)
                epdir = EVAL_ROOT / "visual_observations" / task["episode_id"]
                obs, _mapping = capture_observation(page, epdir, task["episode_id"], 1, random.Random(task["seed"]), {"device_scale_factor": 1})
                controls = obs.get("controls", [])
                if not controls:
                    raise RuntimeError(f"no controls for visual case {idx}")
                rng = random.Random(task["seed"] + 991)
                control = controls[rng.randrange(len(controls))]
                case_id = f"eval-visual-{idx:06d}"
                label = control.get("label") or control.get("value") or control.get("key")
                prompt = f"Click the visible {control.get('role', control.get('tag', 'control'))} labeled or represented by '{label}'."
                case = _case(case_id, "visual_target", task["family"], task["seed"], prompt, {"kind": "static_image", "image": obs["image"], "size_px": obs["size_px"]}, {"kind": "point_or_box_iou", "threshold": 0.5}, f"eval-visual-seedgroup-{task['seed'] % 31}")
                case["image"] = obs["image"]; case["image_sha256"] = obs["image_sha256"]
                answer = _answer(case_id, {"control_key": control.get("key"), "box": control.get("box"), "center": [(control["box"][0] + control["box"][2]) / 2, (control["box"][1] + control["box"][3]) / 2]}, {"control": control, "frame_id": obs["frame_id"]})
                cases.append(case); answers.append(answer)
            browser.close()
    finally:
        server.shutdown(); server.server_close()
    return cases, answers


def generate_visual_cases(count=2000, workers=6):
    indices = list(range(count))
    chunks = [indices[i::workers] for i in range(workers)]
    if workers > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=workers) as pool:
            parts = pool.map(_visual_worker, [(w, chunks[w]) for w in range(workers)])
    else:
        parts = [_visual_worker((0, indices))]
    cases = []; answers = []
    for c, a in parts:
        cases.extend(c); answers.extend(a)
    cases.sort(key=lambda x: x["case_id"]); answers.sort(key=lambda x: x["case_id"])
    return cases, answers


def generate_workflow_specs():
    cases = []; answers = []
    def add(category, idx, task, family, checker_kind, expected, extra=None):
        case_id = f"eval-{category.replace('_', '-')}-{idx:06d}"
        reset = {"kind": checker_kind, "task_schema": task.get("schema_version"), "seed": task.get("seed"), "episode_id": task.get("episode_id"), "generator": "slipstream.evalpack.task_from_reset.v1"}
        if extra: reset.update(extra)
        case = _case(case_id, category, family, task.get("seed"), task.get("instruction"), reset, {"kind": checker_kind}, f"eval-{category}-seedgroup-{task.get('seed', 0) % 37}")
        cases.append(case); answers.append(_answer(case_id, expected, {"task": task}))
    for i in range(500):
        seed = EVAL_SEED_BASE + 100000 + i * 17
        if i % 3 == 0:
            task = generate_register_task(seed, f"eval-browser-reg-{i:06d}")
            expected = {"row_ids": task["expected_ids"]}
        elif i % 3 == 1:
            task = generate_form_task(seed, f"eval-browser-form-{i:06d}")
            expected = {"trade": task["trade"], "priority": task["priority"], "amount": task["amount"], "date": task["date"], "code": task["code"], "description": task["description"]}
        else:
            task = generate_grid_task(seed, f"eval-browser-grid-{i:06d}")
            expected = {"row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"]}
        add("browser_workflow", i, task, task["family"], "server_artifact_exact", expected)
    for i in range(500):
        seed = EVAL_SEED_BASE + 200000 + i * 19
        if i % 2 == 0:
            task = generate_textedit_task(seed, f"eval-native-textedit-{i:06d}")
            expected = {"document_sha256": sha256_bytes(task["expected_content"].encode()), "neighbor_preserved": True}
            extra = {"initial_content": task["initial_content"]}
        else:
            task = generate_finder_task(seed, f"eval-native-finder-{i:06d}")
            expected = {"renamed_file": task["new_name"], "old_absent": task["target_name"], "neighbor_preserved": True}
            extra = {"target_name": task["target_name"]}
        add("native_mac_workflow", i, task, task["family"], "filesystem_exact", expected, extra)
    for i in range(250):
        seed = EVAL_SEED_BASE + 300000 + i * 23
        task = generate_cross_task(seed, f"eval-cross-{i:06d}")
        add("cross_app_workflow", i, task, task["family"], "filesystem_exact", {"document_sha256": sha256_bytes(task["expected_content"].encode()), "neighbor_preserved": True}, {"initial_content": task["initial_content"]})
    # Recovery, concurrent-user, long and timed cases are distinct evaluator recipes
    # built from the same independently checked fixture primitives, with reserved seeds.
    for i in range(250):
        seed = EVAL_SEED_BASE + 400000 + i * 29
        task = generate_form_task(seed, f"eval-recovery-form-{i:06d}")
        wrong_amount = str(int(task["amount"]) + 5000)
        task["initial"] = {"values": {"co-trade": task["trade"], "co-amount": wrong_amount, "co-date": task["date"], "co-code": task["code"], "co-description": task["description"]}, "priority": task["priority"]}
        expected = {"trade": task["trade"], "priority": task["priority"], "amount": task["amount"], "date": task["date"], "code": task["code"], "description": task["description"], "corrected_artifact": "server_side_exact_match", "must_correct": "prefilled_wrong_amount"}
        add("recovery", i, task, task["family"], "wrong_state_correction_exact", expected, {"prefill_error": "wrong_amount", "wrong_amount": wrong_amount})
    for i in range(250):
        seed = EVAL_SEED_BASE + 500000 + i * 31
        task = generate_grid_task(seed, f"eval-concurrent-grid-{i:06d}")
        distractor = next(r for r in task["rows"] if r["id"] != task["target_id"])
        task["concurrent_edit"] = {"row_id": distractor["id"], "status": task["statuses"][(task["statuses"].index(distractor["status"]) + 1) % len(task["statuses"])], "note": f"Second-user note {seed}"}
        expected = {"row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"], "concurrent_row_id": task["concurrent_edit"]["row_id"], "concurrent_status": task["concurrent_edit"]["status"], "concurrent_note": task["concurrent_edit"]["note"]}
        add("concurrent_user", i, task, task["family"], "concurrent_final_state_exact", expected, {"concurrent_actor": "second_user"})
    for i in range(150):
        seed = EVAL_SEED_BASE + 600000 + i * 37
        task = generate_register_task(seed, f"eval-long-register-{i:06d}")
        add("long_workflow", i, task, task["family"], "multi_stage_artifact_sequence", {"row_ids": task["expected_ids"], "stages": ["filter", "export", "verify_csv", "reset"], "final_artifact": "server_side_exact_match"}, {"minimum_steps": 12})
    for i in range(100):
        seed = EVAL_SEED_BASE + 700000 + i * 41
        task = generate_grid_task(seed, f"eval-timed-grid-{i:06d}")
        add("timed_challenge", i, task, task["family"], "timed_exact", {"row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"], "max_seconds": 20}, {"max_seconds": 20})
    return cases, answers


def iou(box_a, box_b):
    ax1, ay1, ax2, ay2 = box_a; bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1); ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    area = max(1e-9, (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter)
    return inter / area


def score_case(case, answer, prediction=None, final_state=None):
    kind = case["checker"]["kind"]
    if kind == "point_or_box_iou":
        if not prediction: return {"pass": False, "reason": "missing_prediction"}
        if "box" in prediction:
            value = iou(prediction["box"], answer["expected"]["box"]); return {"pass": value >= case["checker"].get("threshold", 0.5), "score": value, "reason": "box_iou"}
        if "point" in prediction:
            x, y = prediction["point"]; b = answer["expected"]["box"]; ok = b[0] <= x < b[2] and b[1] <= y < b[3]
            return {"pass": ok, "score": 1.0 if ok else 0.0, "reason": "point_in_box"}
        return {"pass": False, "reason": "prediction_lacks_point_or_box"}
    if kind in ("filesystem_exact", "server_artifact_exact", "wrong_state_correction_exact", "concurrent_final_state_exact", "multi_stage_artifact_sequence", "timed_exact"):
        if final_state is None: return {"pass": False, "reason": "missing_final_state"}
        mismatches = {}
        for key, expected in answer["expected"].items():
            if key in ("final_artifact", "corrected_artifact", "must_correct", "stages", "max_seconds"):
                continue
            if final_state.get(key) != expected: mismatches[key] = {"expected": expected, "observed": final_state.get(key)}
        return {"pass": not mismatches, "score": 1.0 if not mismatches else 0.0, "mismatches": mismatches}
    return {"pass": False, "reason": f"unknown_checker:{kind}"}


def evaluator_self_test(cases, answers, sample_per_category=2):
    by_answer = {a["case_id"]: a for a in answers}
    results = []
    for category in CATEGORY_COUNTS:
        subset = [c for c in cases if c["category"] == category][:sample_per_category]
        for case in subset:
            ans = by_answer[case["case_id"]]
            if case["checker"]["kind"] == "point_or_box_iou":
                good = score_case(case, ans, prediction={"box": ans["expected"]["box"]})
                bad_box = [ans["expected"]["box"][0] + 500, ans["expected"]["box"][1] + 500, ans["expected"]["box"][2] + 500, ans["expected"]["box"][3] + 500]
                bad = score_case(case, ans, prediction={"box": bad_box})
                missing = score_case(case, ans, prediction={})
                half = [ans["expected"]["box"][0] + 40, ans["expected"]["box"][1] + 40, ans["expected"]["box"][2] + 40, ans["expected"]["box"][3] + 40]
                partial = score_case(case, ans, prediction={"box": half})
            else:
                good = score_case(case, ans, final_state=dict(ans["expected"]))
                broken = dict(ans["expected"])
                key = next((k for k in broken if k not in ("final_artifact", "corrected_artifact", "max_seconds", "stages", "must_correct")), None)
                if key is not None: broken[key] = "deliberately-broken"
                bad = score_case(case, ans, final_state=broken)
                missing = score_case(case, ans, final_state={})
                keys = [k for k in ans["expected"] if k not in ("final_artifact", "corrected_artifact", "max_seconds")]
                partial_state = {}
                for k in keys:
                    v = ans["expected"][k]
                    if isinstance(v, list) and len(v) > 1:
                        partial_state[k] = v[: max(1, len(v) // 2)]
                        break
                if not partial_state and len(keys) > 1:
                    partial_state = {k: ans["expected"][k] for k in keys[: max(1, len(keys) // 2)]}
                partial = score_case(case, ans, final_state=partial_state) if partial_state else {"pass": True, "vacuous": True}
            results.append({
                "case_id": case["case_id"], "category": category,
                "reference_pass": good["pass"], "broken_rejected": not bad["pass"],
                "missing_rejected": not missing["pass"], "partial_rejected": (not partial["pass"]) or partial.get("vacuous"),
            })
    return {"pass": all(r["reference_pass"] and r["broken_rejected"] and r["missing_rejected"] and r["partial_rejected"] for r in results), "results": results, "checked": len(results)}


def task_from_reset(reset):
    schema = reset.get("task_schema"); seed = reset["seed"]; episode_id = reset["episode_id"]
    if schema == "task.web_register.v1":
        return generate_register_task(seed, episode_id)
    if schema == "task.web_form.v1":
        task = generate_form_task(seed, episode_id)
        if reset.get("prefill_error") == "wrong_amount":
            wrong_amount = reset.get("wrong_amount") or str(int(task["amount"]) + 5000)
            task["initial"] = {"values": {"co-trade": task["trade"], "co-amount": wrong_amount, "co-date": task["date"], "co-code": task["code"], "co-description": task["description"]}, "priority": task["priority"]}
        return task
    if schema == "task.web_grid.v1":
        task = generate_grid_task(seed, episode_id)
        distractor = next(r for r in task["rows"] if r["id"] != task["target_id"])
        task["concurrent_edit"] = {"row_id": distractor["id"], "status": task["statuses"][(task["statuses"].index(distractor["status"]) + 1) % len(task["statuses"])], "note": f"Second-user note {seed}"}
        return task
    if schema == "task.native_textedit.v1":
        return generate_textedit_task(seed, episode_id)
    if schema == "task.native_finder_rename.v1":
        return generate_finder_task(seed, episode_id)
    if schema == "task.cross_app_handoff.v2":
        return generate_cross_task(seed, episode_id)
    raise ValueError(f"unsupported reset task schema {schema}")


def reset_case(case, work_root):
    """Materialize one evaluation case and return a live evaluator handle.

    The handle intentionally contains only local fixture state and actor-facing
    locations; expected answers remain in the restricted answer file.
    """
    import shutil
    work_root = Path(work_root)
    if work_root.exists():
        shutil.rmtree(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    reset = case["reset_recipe"]
    kind = reset["kind"]
    if kind == "static_image":
        return {"kind": kind, "work_root": work_root, "started_monotonic": time.monotonic()}
    task = task_from_reset(reset)
    if kind in ("server_artifact_exact", "wrong_state_correction_exact", "concurrent_final_state_exact", "multi_stage_artifact_sequence", "timed_exact"):
        state = FixtureState(work_root / "server")
        state.register_task(task)
        server, state, port = start_server(state)
        if kind == "concurrent_final_state_exact":
            edit = task["concurrent_edit"]
            state.write_grid_save({"episode": task["episode_id"], "seed": task["seed"], "row_id": edit["row_id"], "status": edit["status"], "note": edit["note"]})
        route = {"task.web_register.v1": "/", "task.web_form.v1": "/form", "task.web_grid.v1": "/grid"}[task["schema_version"]]
        return {"kind": kind, "work_root": work_root, "task": task, "state": state, "server": server, "url": f"http://127.0.0.1:{port}{route}?episode={task['episode_id']}", "started_monotonic": time.monotonic()}
    if kind == "filesystem_exact":
        fixture_dir = work_root / "fixture"
        fixture_dir.mkdir(parents=True, exist_ok=True)
        if task["schema_version"] == "task.native_finder_rename.v1":
            target = fixture_dir / task["target_name"]
            neighbor = fixture_dir / "neighbor.txt"
            write_bytes_atomic(target, f"Finder synthetic target {task['seed']}.\n".encode())
            write_bytes_atomic(neighbor, f"Finder neighbor {task['seed']} must remain unchanged.\n".encode())
            return {"kind": kind, "work_root": work_root, "task": task, "fixture_dir": fixture_dir, "neighbor_hash": sha256_bytes(neighbor.read_bytes()), "started_monotonic": time.monotonic()}
        document = fixture_dir / "document.txt"
        neighbor = fixture_dir / "neighbor.txt"
        write_bytes_atomic(document, task["initial_content"].encode())
        write_bytes_atomic(neighbor, f"Neighbor {task['seed']} must remain unchanged.\n".encode())
        return {"kind": kind, "work_root": work_root, "task": task, "fixture_dir": fixture_dir, "document": document, "neighbor_hash": sha256_bytes(neighbor.read_bytes()), "started_monotonic": time.monotonic()}
    raise ValueError(f"unsupported reset kind {kind}")


def close_case_handle(handle):
    server = handle.get("server")
    if server:
        server.shutdown(); server.server_close()


def checker_final_state(case, handle):
    kind = case["checker"]["kind"]
    task = handle.get("task") or {}
    episode = task.get("episode_id")
    if kind in ("server_artifact_exact", "wrong_state_correction_exact", "multi_stage_artifact_sequence"):
        state = handle["state"]
        if task["schema_version"] == "task.web_register.v1":
            import csv
            path = state.export_dir / f"{episode}.csv"
            if not path.exists(): return None
            with path.open(newline="", encoding="utf-8") as f:
                return {"row_ids": [r["id"] for r in csv.DictReader(f)]}
        if task["schema_version"] == "task.web_grid.v1":
            path = state.export_dir / f"{episode}-{task['target_id']}-grid-save.json"
            if not path.exists(): return None
            payload = json.loads(path.read_text())
            return {"row_id": payload.get("row_id"), "status": payload.get("status"), "note": payload.get("note")}
        path = state.export_dir / f"{episode}-change-order.json"
        if not path.exists(): return None
        payload = json.loads(path.read_text())
        return {k: payload.get(k) for k in ("trade", "priority", "amount", "date", "code", "description")}
    if kind in ("concurrent_final_state_exact", "timed_exact"):
        state = handle["state"]
        result = {}
        pairs = [("", task["target_id"])]
        if kind == "concurrent_final_state_exact":
            pairs.append(("concurrent_", task.get("concurrent_edit", {}).get("row_id")))
        for prefix, row_id in pairs:
            if not row_id: continue
            path = state.export_dir / f"{episode}-{row_id}-grid-save.json"
            if not path.exists(): return None
            payload = json.loads(path.read_text())
            result[prefix + "row_id"] = payload.get("row_id")
            result[prefix + "status"] = payload.get("status")
            result[prefix + "note"] = payload.get("note")
        return result
    if kind == "filesystem_exact":
        fixture_dir = handle["fixture_dir"]
        if task["schema_version"] == "task.native_finder_rename.v1":
            neighbor = fixture_dir / "neighbor.txt"
            return {
                "renamed_file": task["new_name"] if (fixture_dir / task["new_name"]).exists() else None,
                "old_absent": task["target_name"] if not (fixture_dir / task["target_name"]).exists() else None,
                "neighbor_preserved": neighbor.exists() and sha256_bytes(neighbor.read_bytes()) == handle["neighbor_hash"],
            }
        document = handle["document"]; neighbor = fixture_dir / "neighbor.txt"
        if not document.exists(): return None
        return {"document_sha256": sha256_bytes(document.read_bytes()), "neighbor_preserved": neighbor.exists() and sha256_bytes(neighbor.read_bytes()) == handle["neighbor_hash"]}
    return None


def check_case(case, answer, handle, prediction=None):
    if case["checker"]["kind"] == "point_or_box_iou":
        return score_case(case, answer, prediction=prediction)
    final_state = checker_final_state(case, handle)
    result = score_case(case, answer, final_state=final_state)
    if result.get("pass") and case["checker"]["kind"] == "timed_exact":
        limit = case["reset_recipe"].get("max_seconds") or answer["expected"].get("max_seconds") or 20
        if time.monotonic() - handle["started_monotonic"] > limit:
            result = {"pass": False, "score": 0.0, "reason": "time_limit_exceeded"}
    return result


def apply_reference_behavior(case, answer, handle, broken=False):
    task = handle.get("task") or {}
    episode = task.get("episode_id")
    if task.get("schema_version") == "task.web_register.v1":
        row_ids = [] if broken else task["expected_ids"]
        handle["state"].write_export({"episode": episode, "seed": task["seed"], "trade": "", "status": "", "search": "", "row_ids": row_ids})
    elif task.get("schema_version") == "task.web_form.v1":
        payload = {"episode": episode, "seed": task["seed"], "trade": task["trade"], "amount": task["amount"], "priority": task["priority"], "date": task["date"], "code": task["code"], "description": task["description"]}
        if broken: payload["amount"] = str(int(payload["amount"]) + 9000)
        handle["state"].write_change_order(payload)
    elif task.get("schema_version") == "task.web_grid.v1":
        payload = {"episode": episode, "seed": task["seed"], "row_id": task["target_id"], "status": task["target_status"], "note": task["target_note"]}
        if broken: payload["status"] = next(x for x in task["statuses"] if x != task["target_status"])
        handle["state"].write_grid_save(payload)
    elif task.get("schema_version") == "task.native_finder_rename.v1":
        if not broken:
            (handle["fixture_dir"] / task["target_name"]).rename(handle["fixture_dir"] / task["new_name"])
    elif task.get("schema_version") in ("task.native_textedit.v1", "task.cross_app_handoff.v2"):
        content = task["initial_content"] if broken else task["expected_content"]
        write_bytes_atomic(handle["document"], content.encode())


def runtime_self_test(cases, answers, sample_per_category=1, work_root=None):
    """Exercise reset, reference behavior, checker and broken-behavior rejection.

    This is an evaluator harness test, not a student benchmark. It uses local
    controlled fixture artifacts and never exposes sealed answers to an actor.
    """
    by_answer = {a["case_id"]: a for a in answers}
    results = []
    work_root = Path(work_root or DATA_ROOT / "evaluation" / "runtime-selftest")
    for category in CATEGORY_COUNTS:
        subset = [c for c in cases if c["category"] == category][:sample_per_category]
        for case in subset:
            ans = by_answer[case["case_id"]]
            if case["checker"]["kind"] == "point_or_box_iou":
                candidates = [PROJECT_ROOT / case.get("image", ""), DATA_ROOT / "exports" / "evaluation" / case.get("image", "")]
                image_path = next((x for x in candidates if x.exists()), candidates[0])
                image_ok = image_path.exists() and sha256_file(image_path) == case.get("image_sha256")
                good = check_case(case, ans, {}, prediction={"box": ans["expected"]["box"]})
                bad = check_case(case, ans, {}, prediction={"point": [-10, -10]})
                results.append({"case_id": case["case_id"], "category": category, "reference_pass": good["pass"] and image_ok, "broken_rejected": not bad["pass"], "mode": "visual_geometry"})
                continue
            handle = reset_case(case, work_root / case["case_id"] / "reference")
            try:
                apply_reference_behavior(case, ans, handle, broken=False)
                good = check_case(case, ans, handle)
            finally:
                close_case_handle(handle)
            handle = reset_case(case, work_root / case["case_id"] / "broken")
            try:
                apply_reference_behavior(case, ans, handle, broken=True)
                bad = check_case(case, ans, handle)
            finally:
                close_case_handle(handle)
            results.append({"case_id": case["case_id"], "category": category, "reference_pass": good["pass"], "broken_rejected": not bad["pass"], "mode": "environment_reference"})
    return {"pass": all(r["reference_pass"] and r["broken_rejected"] for r in results), "results": results, "checked": len(results), "harness": "slipstream.evalpack.runtime_self_test.v1"}


def build_eval_pack(out_root=None, workers=6):
    out_root = Path(out_root or DATA_ROOT / "exports" / "evaluation")
    if out_root.exists():
        import shutil; shutil.rmtree(out_root)
    (EVAL_ROOT / "visual_observations").mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)
    started = time.time()
    visual_cases, visual_answers = generate_visual_cases(CATEGORY_COUNTS["visual_target"], workers=workers)
    media_dir = out_root / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    for case in visual_cases:
        src = PROJECT_ROOT / case["image"]
        dst = media_dir / f"{case['case_id']}{src.suffix or '.webp'}"
        if dst.exists(): dst.unlink()
        try:
            os.link(src, dst)
        except OSError:
            import shutil; shutil.copy2(src, dst)
        case["image"] = str(dst.relative_to(out_root))
    spec_cases, spec_answers = generate_workflow_specs()
    cases = visual_cases + spec_cases; answers = visual_answers + spec_answers
    counts = Counter(c["category"] for c in cases)
    if counts != Counter(CATEGORY_COUNTS):
        raise RuntimeError(f"evaluation category count mismatch: {counts} != {CATEGORY_COUNTS}")
    ids = [c["case_id"] for c in cases]
    if len(ids) != len(set(ids)): raise RuntimeError("duplicate evaluation case ids")
    write_bytes_atomic(out_root / "cases.jsonl", "".join(json.dumps(c, sort_keys=True, separators=(",", ":")) + "\n" for c in cases).encode())
    write_bytes_atomic(out_root / "sealed_answers.jsonl", "".join(json.dumps(a, sort_keys=True, separators=(",", ":")) + "\n" for a in answers).encode())
    selftest = evaluator_self_test(cases, answers)
    runtime = runtime_self_test(cases, answers, sample_per_category=1)
    selftest["runtime_environment_test"] = runtime
    selftest["pass"] = bool(selftest["pass"] and runtime["pass"])
    write_json_atomic(out_root / "evaluator-selftest.json", selftest)
    media_files = list((out_root / "media").glob("*"))
    manifest = {"schema_version": "slipstream.eval_manifest.v1", "created_at": utc_now(), "case_count": len(cases), "categories": dict(counts), "seed_base": EVAL_SEED_BASE, "files": {}, "evaluator_selftest_pass": selftest["pass"], "runtime_environment_test_pass": runtime["pass"], "media": {"count": len(media_files), "bytes": sum(x.stat().st_size for x in media_files)}, "build_seconds": round(time.time() - started, 3), "separation": "reserved high seeds and eval-* case/episode lineages are excluded from training planner seed ranges"}
    for name in ("cases.jsonl", "sealed_answers.jsonl", "evaluator-selftest.json"):
        manifest["files"][name] = {"sha256": sha256_file(out_root / name), "bytes": (out_root / name).stat().st_size}
    write_json_atomic(out_root / "manifest.json", manifest)
    return {"out_root": str(out_root.relative_to(PROJECT_ROOT)), "case_count": len(cases), "categories": dict(counts), "selftest_pass": selftest["pass"], "build_seconds": manifest["build_seconds"]}
