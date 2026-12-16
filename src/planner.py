import json

from ledger import enqueue
from pipeline import scan_and_index
from util import PROJECT_ROOT, read_json, utc_now, write_json_atomic

PLANNER_STATE = PROJECT_ROOT / "state" / "planner.json"

# Conservative pre-release caps prevent one template from dominating while the
# remaining fixture families are still being built. These are planner limits,
# not quality exemptions.
FIXTURE_FORM_GENERATORS_FROZEN = True  # v3: fixtures only for rare/risky states; genuine-app majority

FAMILY_CAPS = {
    "controlled_web_project_register": 6000,
    "controlled_web_change_order_form": 8000,
    "controlled_web_rfi_grid": 5000,
    "controlled_web_change_order_recovery": 10000,
    "controlled_web_interruption_recovery": 20000,
    "controlled_web_invoice_approval": 15000,
    "controlled_web_crew_timesheet": 12000,
    "controlled_web_contract_renewal": 12000,
    "controlled_web_quality_inspection": 12000,
    "controlled_web_access_review": 12000,
    "controlled_web_equipment_checkout": 12000,
    "controlled_web_inventory_reconciliation": 12000,
    "controlled_web_purchase_requisition": 12000,
    "controlled_web_budget_transfer": 12000,
    "controlled_web_safety_incident_report": 12000,
    "controlled_web_maintenance_schedule": 12000,
    "public_web_trace": 60000,
    "public_desktop_gui360_use": 100000,
    "public_desktop_gui360_grounding": 40000,
    "native_mac_textedit_documents": 60000,
    "native_mac_textedit_completion": 40000,
    "native_finder_file_rename": 30000,
    "native_finder_file_duplicate": 20000,
    "native_finder_folder_create": 20000,
    "native_finder_file_move_into": 20000,
    "native_mac_workbench_work_order": 50000,
    "native_maintenance_window": 20000,
    "native_inventory_adjustment": 20000,
    "native_safety_permit": 20000,
    "native_equipment_checkout": 20000,
    "native_budget_transfer": 20000,
    "native_access_review": 20000,
    "native_quality_checklist": 20000,
    "native_purchase_request": 20000,
    "cross_app_browser_textedit_handoff": 30000,
    "cross_app_browser_textedit_reference_correction": 30000,
    "cross_app_browser_textedit_status_completion": 30000,
    "cross_app_browser_textedit_closeout_note": 30000,
    "cross_app_browser_textedit_pair_transfer": 30000,
}


def family_counts(conn):
    rows = conn.execute("SELECT family,grade,COUNT(*) n FROM decisions_index WHERE export_eligible=1 AND split='train' GROUP BY family,grade").fetchall()
    counts = {}
    for r in rows:
        counts.setdefault(r["family"] or "unknown", 0)
        counts[r["family"] or "unknown"] += r["n"]
    return counts


def origin_counts(conn):
    rows = conn.execute("SELECT primary_origin,COUNT(*) n FROM decisions_index WHERE export_eligible=1 AND split='train' GROUP BY primary_origin").fetchall()
    return {(r["primary_origin"] or "unknown"): r["n"] for r in rows}


def plan_next_jobs(conn):
    scan_and_index(conn)
    counts = family_counts(conn)
    origins = origin_counts(conn)
    web_only = bool((read_json(PLANNER_STATE, {}) or {}).get("web_only"))
    controlled_open = origins.get("controlled_web", 0) < 300000
    native_open = (not web_only) and origins.get("native_mac", 0) < 350000
    cross_open = (not web_only) and origins.get("cross_app", 0) < 150000
    public_web_open = (not web_only) and origins.get("public_web", 0) < 60000
    open_rows = conn.execute("SELECT job_type,config_json FROM jobs WHERE status IN ('queued','leased','running')").fetchall()
    open_jobs = {}
    for row in open_rows:
        try:
            cfg = json.loads(row["config_json"] or "{}")
        except Exception:
            cfg = {}
        open_jobs.setdefault(row["job_type"], set()).add(cfg.get("workflow"))

    def has_open_job(job_type, workflow=None):
        workflows = open_jobs.get(job_type, set())
        return workflow in workflows if workflow is not None else bool(workflows)

    state = read_json(PLANNER_STATE, {})
    cycle = int(state.get("cycle", 0)) + 1
    web_seed = int(state.get("next_web_seed", 40000))
    form_seed = int(state.get("next_form_seed", 50000))
    grid_seed = int(state.get("next_grid_seed", 70000))
    recovery_seed = int(state.get("next_recovery_seed", 140000))
    interruption_seed = int(state.get("next_interruption_seed", 240000))
    invoice_seed = int(state.get("next_invoice_seed", 200000))
    ops_seeds = dict(state.get("next_ops_seeds") or {})
    native_seed = int(state.get("next_native_seed", 90000))
    finder_seed = int(state.get("next_finder_seed", 120000))
    cross_seed = int(state.get("next_cross_seed", 100000))
    cross_seeds = dict(state.get("next_cross_seeds") or {})
    workbench_seed = int(state.get("next_workbench_seed", 150000))
    native_ops_seeds = dict(state.get("next_native_ops_seeds") or {})

    planned = []
    deps = []
    reg_n = counts.get("controlled_web_project_register", 0)
    form_n = counts.get("controlled_web_change_order_form", 0)
    grid_n = counts.get("controlled_web_rfi_grid", 0)
    recovery_n = counts.get("controlled_web_change_order_recovery", 0)
    interruption_n = counts.get("controlled_web_interruption_recovery", 0)
    invoice_n = counts.get("controlled_web_invoice_approval", 0)
    public_n = counts.get("public_web_trace", 0)
    gui360_n = counts.get("public_desktop_gui360_use", 0)
    grounding_n = counts.get("public_desktop_gui360_grounding", 0)
    native_n = counts.get("native_mac_textedit_documents", 0)
    finder_n = sum(counts.get(f, 0) for f in ("native_finder_file_rename", "native_finder_file_duplicate", "native_finder_folder_create", "native_finder_file_move_into"))
    cross_n = counts.get("cross_app_browser_textedit_handoff", 0)
    workbench_n = counts.get("native_mac_workbench_work_order", 0)

    # Milestone-paced batches: large enough to amortize verification/export,
    # small enough that failures and audits remain inspectable.
    if not FIXTURE_FORM_GENERATORS_FROZEN and controlled_open and reg_n < FAMILY_CAPS["controlled_web_project_register"] and not has_open_job("collect_web"):
        episodes = 100
        key = enqueue(conn, "collect_web", {"episodes": episodes, "start_seed": web_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=10)
        planned.append({"job_type": "collect_web", "job_key": key, "episodes": episodes, "start_seed": web_seed})
        deps.append(key)
        web_seed += episodes * 17 + 1000
    if not FIXTURE_FORM_GENERATORS_FROZEN and controlled_open and form_n < FAMILY_CAPS["controlled_web_change_order_form"] and not has_open_job("collect_web_form"):
        episodes = 75
        key = enqueue(conn, "collect_web_form", {"episodes": episodes, "start_seed": form_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=11)
        planned.append({"job_type": "collect_web_form", "job_key": key, "episodes": episodes, "start_seed": form_seed})
        deps.append(key)
        form_seed += episodes * 29 + 1000
    if not FIXTURE_FORM_GENERATORS_FROZEN and controlled_open and grid_n < FAMILY_CAPS["controlled_web_rfi_grid"] and not has_open_job("collect_web_grid"):
        episodes = 60
        key = enqueue(conn, "collect_web_grid", {"episodes": episodes, "start_seed": grid_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "collect_web_grid", "job_key": key, "episodes": episodes, "start_seed": grid_seed})
        deps.append(key)
        grid_seed += episodes * 31 + 1000
    if controlled_open and recovery_n < FAMILY_CAPS["controlled_web_change_order_recovery"] and not has_open_job("collect_web_recovery"):
        episodes = 40
        key = enqueue(conn, "collect_web_recovery", {"episodes": episodes, "start_seed": recovery_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "collect_web_recovery", "job_key": key, "episodes": episodes, "start_seed": recovery_seed})
        deps.append(key)
        recovery_seed += episodes * 37 + 1000
    if controlled_open and interruption_n < FAMILY_CAPS["controlled_web_interruption_recovery"] and not has_open_job("collect_web_interruption"):
        episodes = 30
        key = enqueue(conn, "collect_web_interruption", {"episodes": episodes, "start_seed": interruption_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "collect_web_interruption", "job_key": key, "episodes": episodes, "start_seed": interruption_seed})
        deps.append(key)
        interruption_seed += episodes * 41 + 1000
    if not FIXTURE_FORM_GENERATORS_FROZEN and controlled_open and invoice_n < FAMILY_CAPS["controlled_web_invoice_approval"] and not has_open_job("collect_web_invoice"):
        episodes = 50
        key = enqueue(conn, "collect_web_invoice", {"episodes": episodes, "start_seed": invoice_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "collect_web_invoice", "job_key": key, "episodes": episodes, "start_seed": invoice_seed})
        deps.append(key)
        invoice_seed += episodes * 41 + 1000
    try:
        import opscollect
        ops_workflows = list(opscollect.SPECS)
    except Exception:
        ops_workflows = []
    for index, workflow in enumerate(ops_workflows):
        family = "controlled_web_" + workflow
        if FIXTURE_FORM_GENERATORS_FROZEN or not controlled_open or counts.get(family, 0) >= FAMILY_CAPS.get(family, 12000) or has_open_job("collect_web_ops", workflow):
            continue
        episodes = 20
        start_seed = int(ops_seeds.get(workflow, 300000 + index * 100000))
        key = enqueue(conn, "collect_web_ops", {"workflow": workflow, "episodes": episodes, "start_seed": start_seed, "headless": True, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "collect_web_ops", "workflow": workflow, "job_key": key, "episodes": episodes, "start_seed": start_seed})
        deps.append(key)
        ops_seeds[workflow] = start_seed + episodes * 43 + 1000
    if False and public_web_open and public_n < FAMILY_CAPS["public_web_trace"] and not has_open_job("ingest_webchain"):
        key = enqueue(conn, "ingest_webchain", {"max_windows": 20, "max_decisions": 100, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "ingest_webchain", "job_key": key, "max_decisions": 100})
        deps.append(key)
    if False and not web_only and gui360_n < FAMILY_CAPS["public_desktop_gui360_use"] and not has_open_job("ingest_gui360"):
        key = enqueue(conn, "ingest_gui360", {"shard_count": 4, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "ingest_gui360", "job_key": key, "shard_count": 4})
        deps.append(key)
    if not web_only and grounding_n < FAMILY_CAPS["public_desktop_gui360_grounding"] and not has_open_job("ingest_gui360_grounding"):
        key = enqueue(conn, "ingest_gui360_grounding", {"shard_count": 2, "workers": 4, "planner_cycle": cycle}, priority=12)
        planned.append({"job_type": "ingest_gui360_grounding", "job_key": key, "shard_count": 2})
        deps.append(key)

    eval_manifest = read_json(PROJECT_ROOT / "data" / "exports" / "evaluation" / "manifest.json", {}) or {}
    if eval_manifest.get("case_count") != 4000 or eval_manifest.get("evaluator_selftest_pass") is not True:
        key = enqueue(conn, "build_eval_pack", {"workers": 6, "planner_cycle": cycle}, priority=16)
        planned.append({"job_type": "build_eval_pack", "job_key": key, "case_target": 4000})
        deps.append(key)

    # Keep native liveness exercised every cycle without letting the single
    # visible desktop actor starve browser collection. Scaling native requires
    # additional application families and longer uninterrupted runtime.
    if native_open and cycle % 2 == 1 and native_n < FAMILY_CAPS["native_mac_textedit_documents"] and not has_open_job("collect_native_textedit"):
        episodes = 15
        key = enqueue(conn, "collect_native_textedit", {"episodes": episodes, "start_seed": native_seed, "planner_cycle": cycle}, priority=13)
        planned.append({"job_type": "collect_native_textedit", "job_key": key, "episodes": episodes, "start_seed": native_seed})
        deps.append(key)
        native_seed += episodes * 31 + 1000
    completion_seed = int(state.get("next_completion_seed", 310000))
    completion_n = counts.get("native_mac_textedit_completion", 0)
    if native_open and completion_n < FAMILY_CAPS["native_mac_textedit_completion"] and not has_open_job("collect_textedit_completion"):
        episodes = 12
        key = enqueue(conn, "collect_textedit_completion", {"episodes": episodes, "start_seed": completion_seed, "planner_cycle": cycle}, priority=13)
        planned.append({"job_type": "collect_textedit_completion", "job_key": key, "episodes": episodes, "start_seed": completion_seed})
        deps.append(key)
        state["next_completion_seed"] = completion_seed + episodes * 29 + 1000
    if native_open and cycle % 3 == 1 and finder_n < 30000 and not has_open_job("collect_native_finder"):
        episodes = 8
        key = enqueue(conn, "collect_native_finder", {"episodes": episodes, "start_seed": finder_seed, "planner_cycle": cycle}, priority=14)
        planned.append({"job_type": "collect_native_finder", "job_key": key, "episodes": episodes, "start_seed": finder_seed})
        deps.append(key)
        finder_seed += episodes * 41 + 1000
    if native_open and cycle % 4 == 3 and workbench_n < FAMILY_CAPS["native_mac_workbench_work_order"] and not has_open_job("collect_native_workbench"):
        episodes = 6
        key = enqueue(conn, "collect_native_workbench", {"episodes": episodes, "start_seed": workbench_seed, "planner_cycle": cycle}, priority=15)
        planned.append({"job_type": "collect_native_workbench", "job_key": key, "episodes": episodes, "start_seed": workbench_seed})
        deps.append(key)
        workbench_seed += episodes * 43 + 1000
    try:
        import native_ops
        native_ops_workflows = list(native_ops.WORKFLOWS)
    except Exception:
        native_ops_workflows = []
    for index, workflow in enumerate(native_ops_workflows):
        if not native_open or counts.get(workflow, 0) >= FAMILY_CAPS.get(workflow, 20000) or has_open_job("collect_native_ops", workflow):
            continue
        episodes = 20
        start_seed = int(native_ops_seeds.get(workflow, 500000 + index * 100000))
        key = enqueue(conn, "collect_native_ops", {"workflow": workflow, "episodes": episodes, "start_seed": start_seed, "planner_cycle": cycle}, priority=15)
        planned.append({"job_type": "collect_native_ops", "workflow": workflow, "job_key": key, "episodes": episodes, "start_seed": start_seed})
        deps.append(key)
        native_ops_seeds[workflow] = start_seed + episodes * 47 + 1000
    try:
        import crosscollect
        cross_workflows = list(crosscollect.CROSS_VARIANTS)
    except Exception:
        cross_workflows = ["browser_textedit_reference_update"]
    for index, workflow in enumerate(cross_workflows):
        family = crosscollect.CROSS_VARIANTS[workflow]["family"] if workflow in crosscollect.CROSS_VARIANTS else "cross_app_browser_textedit_handoff"
        if not cross_open or counts.get(family, 0) >= FAMILY_CAPS.get(family, 30000) or has_open_job("collect_cross_handoff", workflow):
            continue
        episodes = 12
        if workflow == "browser_textedit_reference_update":
            start_seed = cross_seed
            cross_seed += episodes * 37 + 1000
        else:
            start_seed = int(cross_seeds.get(workflow, 200000 + index * 100000))
            cross_seeds[workflow] = start_seed + episodes * 37 + 1000
        key = enqueue(conn, "collect_cross_handoff", {"workflow": workflow, "episodes": episodes, "start_seed": start_seed, "planner_cycle": cycle}, priority=15)
        planned.append({"job_type": "collect_cross_handoff", "workflow": workflow, "job_key": key, "episodes": episodes, "start_seed": start_seed})
        deps.append(key)

    verify = enqueue(conn, "verify_scan", {"planner_cycle": cycle}, priority=20)
    suppress_export = bool(state.get("suppress_export_until"))
    if suppress_export:
        # During controlled regeneration the multi-hour export chain must not
        # gate indexing: plan_next carries scan_and_index, and chaining it
        # behind export/audit starves the index while collection continues.
        next_plan = enqueue(conn, "plan_next", {"planner_cycle": cycle + 1}, priority=25)
        planned.append({"job_type": "verify_scan", "job_key": verify})
        planned.append({"job_type": "plan_next", "job_key": next_plan, "cycle": cycle + 1})
        state.update({
            "cycle": cycle,
            "next_web_seed": web_seed, "next_form_seed": form_seed, "next_grid_seed": grid_seed,
            "next_recovery_seed": recovery_seed, "next_interruption_seed": interruption_seed,
            "next_invoice_seed": invoice_seed, "next_ops_seeds": ops_seeds,
            "next_native_seed": native_seed, "next_finder_seed": finder_seed,
            "next_cross_seed": cross_seed, "next_cross_seeds": cross_seeds,
            "next_workbench_seed": workbench_seed, "next_native_ops_seeds": native_ops_seeds,
        })
        state["schema_version"] = "slipstream.planner_state.v1"
        state["updated_at"] = utc_now()
        state["last_counts"] = counts
        write_json_atomic(PLANNER_STATE, state)
        return {"ok": True, "cycle": cycle, "planned": planned, "counts": counts, "caps": FAMILY_CAPS, "suppressed_export_chain": True}
    export = enqueue(conn, "export", {"planner_cycle": cycle}, priority=30, depends_on=[verify])
    full_export_check = False  # full verification belongs at release freeze, not continuous production; it starved the pipeline lane for hours
    export_verify = enqueue(conn, "verify_export", {"full": full_export_check, "planner_cycle": cycle}, priority=32, depends_on=[export])
    qwen = enqueue(conn, "qwen_cpu_check", {"sample_count": 8, "batch_size": 2, "planner_cycle": cycle}, priority=35, depends_on=[export_verify])
    audit = enqueue(conn, "audit", {"planner_cycle": cycle}, priority=40, depends_on=[qwen])
    next_plan = enqueue(conn, "plan_next", {"planner_cycle": cycle + 1}, priority=45, depends_on=[audit])
    planned.extend([
        {"job_type": "verify_scan", "job_key": verify},
        {"job_type": "export", "job_key": export},
        {"job_type": "verify_export", "job_key": export_verify, "full": full_export_check},
        {"job_type": "qwen_cpu_check", "job_key": qwen},
        {"job_type": "audit", "job_key": audit},
        {"job_type": "plan_next", "job_key": next_plan},
    ])
    new_state = {
        "schema_version": "slipstream.planner_state.v1",
        "cycle": cycle,
        "next_web_seed": web_seed,
        "next_form_seed": form_seed,
        "next_grid_seed": grid_seed,
        "next_native_seed": native_seed,
        "next_finder_seed": finder_seed,
        "next_cross_seed": cross_seed,
        "next_cross_seeds": cross_seeds,
        "next_recovery_seed": recovery_seed, "next_interruption_seed": interruption_seed,
        "next_invoice_seed": invoice_seed,
        "next_ops_seeds": ops_seeds,
        "next_workbench_seed": workbench_seed,
        "next_native_ops_seeds": native_ops_seeds,
        "updated_at": utc_now(),
        "last_counts": counts,
    }
    for flag in ("web_only", "suppress_export_until"):
        if state.get(flag):
            new_state[flag] = state[flag]
    write_json_atomic(PLANNER_STATE, new_state)
    return {"ok": True, "cycle": cycle, "planned": planned, "counts": counts, "caps": FAMILY_CAPS}
