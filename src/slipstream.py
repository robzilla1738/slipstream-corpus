#!/usr/bin/env python3
import argparse
import json
import sqlite3
import shutil
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ledger import (
    acquire_coordinator,
    complete_job,
    connect,
    enqueue,
    fail_job,
    heartbeat,
    job_status_counts,
    lease_job,
    lease_next,
    log_event,
    runnable_jobs,
    release_coordinator,
    renew_coordinator,
)
from pipeline import audit_corpus, decision_index_counts, export_splits, release_acceptance, scan_and_index, split_for_group
from util import DATA_ROOT, LOGS_ROOT, PROJECT_ROOT, REPORTS_ROOT, host_worker_id, png_stats, read_json, sha256_file, stable_hash, utc_now, write_json_atomic

STOP_FILE = PROJECT_ROOT / "state" / "STOP"
SUPERVISOR_PID = PROJECT_ROOT / "state" / "supervisor.pid"


def print_json(obj):
    print(json.dumps(obj, indent=2, sort_keys=True))


def cmd_doctor(args):
    checks = {}
    for d in ("data/blobs", "data/episodes", "state", "reports", "logs"):
        p = PROJECT_ROOT / d
        p.mkdir(parents=True, exist_ok=True)
        checks[d] = {"exists": p.exists(), "writable": os.access(p, os.W_OK)}
    conn = connect()
    conn.execute("SELECT 1")
    checks["sqlite"] = {"ok": True, "path": "state/ledger.sqlite3"}
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    checks["chrome"] = {"exists": Path(chrome).exists(), "path": chrome}
    checks["screencapture"] = {"exists": Path("/usr/sbin/screencapture").exists()}
    cap = PROJECT_ROOT / "state" / "capture-test" / "doctor.png"
    cap.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.run(["/usr/sbin/screencapture", "-x", str(cap)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    checks["screen_capture"] = {"exit": rc.returncode, "exists": cap.exists(), **(png_stats(cap) if cap.exists() else {})}
    try:
        import playwright
        checks["playwright"] = {"installed": True}
    except Exception as exc:
        checks["playwright"] = {"installed": False, "error": str(exc)}
    ok = all(v.get("ok", True) is not False for v in checks.values()) and checks["screen_capture"].get("exit") == 0 and not checks["screen_capture"].get("blank", False)
    result = {"ok": ok, "project_root": str(PROJECT_ROOT), "checks": checks, "time": utc_now()}
    write_json_atomic(REPORTS_ROOT / "doctor.json", result)
    print_json(result)
    return 0 if ok else 1


def cmd_status(args):
    conn = connect()
    running = []
    for row in conn.execute("SELECT job_key,job_type,status,priority,attempt,error,updated_at FROM jobs ORDER BY updated_at DESC LIMIT 12"):
        running.append(dict(row))
    result = {
        "state": machine_state(),
        "jobs": job_status_counts(conn),
        "corpus": decision_index_counts(conn),
        "recent_jobs": running,
        "supervisor": supervisor_info(),
        "time": utc_now(),
    }
    print_json(result)
    return 0


def machine_state():
    if STOP_FILE.exists():
        return "PAUSED_BY_OWNER"
    acceptance = read_json(REPORTS_ROOT / "release-acceptance.json", {}) or {}
    if acceptance.get("complete"):
        return "COMPLETE"
    return "RUNNING"


def supervisor_info():
    if not SUPERVISOR_PID.exists():
        return {"running": False}
    try:
        pid = int(SUPERVISOR_PID.read_text().strip())
        os.kill(pid, 0)
        return {"running": True, "pid": pid}
    except Exception:
        return {"running": False, "stale_pid_file": True}


def fresh_module(name):
    import importlib
    module = importlib.import_module(name)
    return importlib.reload(module)


def execute_job(conn, row):
    job_type = row["job_type"]
    config = json.loads(row["config_json"])
    key = row["job_key"]
    if job_type == "collect_web":
        webcollect = fresh_module("webcollect")
        result = webcollect.collect_web_batch(episodes=int(config.get("episodes", 25)), start_seed=int(config.get("start_seed", 1000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 1)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "verify_scan":
        pipeline = fresh_module("pipeline")
        result = pipeline.scan_and_index(conn)
        return result, {"valid": result["stats"].get("valid", 0), "invalid": result["stats"].get("invalid", 0)}, {"error_count": result["error_count"]}
    if job_type == "export":
        pipeline = fresh_module("pipeline")
        result = pipeline.export_splits(shard_rows=int(config.get("shard_rows", 1000)))
        return result, {"splits": {k: v["rows"] for k, v in result["manifest"]["splits"].items()}}, {}
    if job_type == "verify_export":
        loader = fresh_module("loader")
        result = loader.verify_export(PROJECT_ROOT / "data" / "exports" / "current", full=bool(config.get("full", True)))
        training_views = fresh_module("training_views")
        result["training_views"] = training_views.validate_training_views(PROJECT_ROOT / "data" / "exports" / "current")
        write_json_atomic(REPORTS_ROOT / "export-verify.json", result)
        if not result.get("pass") or not (result.get("training_views") or {}).get("pass"):
            raise RuntimeError(f"export verification failed: {result.get('errors', [])[:3]}")
        return result, {"rows": sum(result.get("rows", {}).values())}, {}
    if job_type == "audit":
        pipeline = fresh_module("pipeline")
        result = pipeline.audit_corpus()
        return result, {"decisions": result["counts"]["decisions"]}, {"gates": result["gates"]}
    if job_type == "release_check":
        pipeline = fresh_module("pipeline")
        result = pipeline.release_acceptance()
        return result, {"complete": result["complete"]}, {"failed_gates": result["failed_gates"]}
    if job_type == "qwen_cpu_check":
        qwen_preprocess = fresh_module("qwen_preprocess")
        result = qwen_preprocess.run_cpu_preprocessing_check(sample_count=int(config.get("sample_count", 6)), batch_size=int(config.get("batch_size", 2)))
        if not result.get("cpu_preprocessing_verified"):
            raise RuntimeError(f"CPU preprocessing check failed: {result.get('checks')}")
        return result, {"sample_count": result["sample_count"]}, {"cpu_preprocessing_verified": result["cpu_preprocessing_verified"]}
    if job_type == "recovery_probe":
        marker = PROJECT_ROOT / "state" / "recovery-probe.json"
        attempt_file = PROJECT_ROOT / "state" / "recovery-probe-attempted"
        clean = {"job_key": key, "payload": stable_hash({"kind": "recovery_probe", "key": key}), "finished_at": utc_now()}
        if not attempt_file.exists():
            attempt_file.write_text("1")
            write_json_atomic(marker, {"partial": True, "job_key": key})
            raise RuntimeError("intentional recovery probe interruption")
        write_json_atomic(marker, clean)
        reread = read_json(marker, {})
        ok = reread == clean
        return {"ok": ok, "clean": clean, "resumed": reread}, {"ok": int(ok)}, {}
    if job_type == "collect_web_form":
        formcollect = fresh_module("formcollect")
        result = formcollect.collect_form_batch(episodes=int(config.get("episodes", 20)), start_seed=int(config.get("start_seed", 20000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 1)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"form collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_web_recovery":
        recoverycollect = fresh_module("recoverycollect")
        result = recoverycollect.collect_recovery_batch(episodes=int(config.get("episodes", 30)), start_seed=int(config.get("start_seed", 140000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 4)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"recovery collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_web_interruption":
        interruptcollect = fresh_module("interruptcollect")
        result = interruptcollect.collect_interruption_batch(episodes=int(config.get("episodes", 24)), start_seed=int(config.get("start_seed", 240000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 4)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"interruption collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_web_invoice":
        invoicecollect = fresh_module("invoicecollect")
        result = invoicecollect.collect_invoice_batch(episodes=int(config.get("episodes", 40)), start_seed=int(config.get("start_seed", 200000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 6)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"invoice collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_web_ops":
        opscollect = fresh_module("opscollect")
        result = opscollect.collect_ops_batch(workflow=config.get("workflow"), episodes=int(config.get("episodes", 20)), start_seed=int(config.get("start_seed", 300000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 6)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"ops collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_web_grid":
        gridcollect = fresh_module("gridcollect")
        result = gridcollect.collect_grid_batch(episodes=int(config.get("episodes", 50)), start_seed=int(config.get("start_seed", 60000)), headless=bool(config.get("headless", True)), workers=int(config.get("workers", 1)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"grid collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_native_textedit":
        native_textedit = fresh_module("native_textedit")
        if config.get("episodes"):
            result = native_textedit.collect_textedit_batch(episodes=int(config.get("episodes", 3)), start_seed=int(config.get("start_seed", config.get("seed", 90000))))
            if result.get("accepted_decisions", 0) <= 0:
                raise RuntimeError(f"native collection batch failed: {result}")
            return result, {"accepted_decisions": result.get("accepted_decisions", 0)}, {}
        result = native_textedit.collect_textedit_episode(seed=int(config.get("seed", 7000)), episode_id=config.get("episode_id"))
        if not result.get("ok"):
            raise RuntimeError(f"native collection failed: {result}")
        return result, {"accepted_decisions": result.get("decisions", 0)}, {}
    if job_type == "build_eval_pack":
        evalpack = fresh_module("evalpack")
        result = evalpack.build_eval_pack(workers=int(config.get("workers", 6)))
        if not result.get("selftest_pass") or result.get("case_count") != 4000:
            raise RuntimeError(f"evaluation pack build failed: {result}")
        return result, {"eval_cases": result.get("case_count", 0)}, {}
    if job_type == "collect_native_finder":
        native_finder = fresh_module("native_finder")
        result = native_finder.collect_finder_batch(episodes=int(config.get("episodes", 3)), start_seed=int(config.get("start_seed", config.get("seed", 120000))))
        if result.get("accepted_decisions", 0) <= 0:
            raise RuntimeError(f"native Finder collection batch failed: {result}")
        return result, {"accepted_decisions": result.get("accepted_decisions", 0)}, {}
    if job_type == "collect_textedit_completion":
        completion_collect = fresh_module("completion_collect")
        result = completion_collect.collect_textedit_completion_batch(episodes=int(config.get("episodes", 4)), start_seed=int(config.get("start_seed", 310000)))
        if result.get("accepted_decisions", 0) <= 0:
            raise RuntimeError(f"textedit completion batch failed: {result}")
        return result, {"accepted_decisions": result.get("accepted_decisions", 0)}, {}
    if job_type == "collect_native_workbench":
        native_workbench = fresh_module("native_workbench")
        result = native_workbench.collect_workbench_batch(episodes=int(config.get("episodes", 4)), start_seed=int(config.get("start_seed", 150000)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"native workbench collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_native_ops":
        native_ops = fresh_module("native_ops")
        result = native_ops.collect_native_ops_batch(workflow=config.get("workflow"), episodes=int(config.get("episodes", 3)), start_seed=int(config.get("start_seed", 500000)), workers=int(config.get("workers", 5)))
        if result["accepted_decisions"] <= 0:
            raise RuntimeError(f"native ops collection produced no accepted decisions: {result}")
        return result, {"episodes": result["ok_episodes"], "accepted_decisions": result["accepted_decisions"]}, {}
    if job_type == "collect_cross_handoff":
        crosscollect = fresh_module("crosscollect")
        if config.get("episodes"):
            result = crosscollect.collect_cross_batch(episodes=int(config.get("episodes", 1)), start_seed=int(config.get("start_seed", config.get("seed", 100000))), workflow=config.get("workflow") or "browser_textedit_reference_update")
            if result.get("accepted_decisions", 0) <= 0:
                raise RuntimeError(f"cross-app collection batch failed: {result}")
            return result, {"accepted_decisions": result.get("accepted_decisions", 0)}, {}
        result = crosscollect.collect_cross_episode(seed=int(config.get("seed", 100000)), episode_id=config.get("episode_id"), workflow=config.get("workflow") or "browser_textedit_reference_update")
        if not result.get("ok"):
            raise RuntimeError(f"cross-app collection failed: {result}")
        return result, {"accepted_decisions": result.get("decisions", 0)}, {}
    if job_type == "plan_next":
        import importlib
        import planner
        planner = importlib.reload(planner)
        result = planner.plan_next_jobs(conn)
        return result, {"planned_jobs": len(result.get("planned", []))}, {}
    if job_type == "ingest_gui360":
        import_gui360 = fresh_module("import_gui360")
        result = import_gui360.import_gui360_shard(
            start_shard=config.get("start_shard"),
            shard_count=int(config.get("shard_count", 2)),
            max_trajectories=config.get("max_trajectories"),
            workers=int(config.get("workers", 3)),
        )
        if not result.get("ok"):
            raise RuntimeError(f"GUI-360 import produced no decisions: {result.get('funnel')}")
        return result, {"accepted_decisions": result["decisions_written"], "episodes": len(result["episodes"])}, {"funnel": result["funnel"]}
    if job_type == "ingest_gui360_grounding":
        import_gui360 = fresh_module("import_gui360")
        result = import_gui360.import_gui360_grounding_shard(
            start_shard=config.get("start_shard"),
            shard_count=int(config.get("shard_count", 1)),
            max_rows=config.get("max_rows"),
            workers=int(config.get("workers", 4)),
        )
        if not result.get("ok"):
            raise RuntimeError(f"GUI-360 grounding import produced no decisions: {result.get('funnel')}")
        return result, {"accepted_decisions": result["decisions_written"], "episodes": len(result["episodes"])}, {"funnel": result["funnel"]}
    if job_type == "ingest_webchain":
        import_webchain = fresh_module("import_webchain")
        result = import_webchain.import_webchain_shard(
            part=config.get("part", "part_00"),
            shard=config.get("shard", "webchain_seed_demo_sft-00000.parquet"),
            max_windows=int(config.get("max_windows", 20)),
            max_decisions=int(config.get("max_decisions", 100)),
        )
        if not result.get("ok"):
            raise RuntimeError(f"webchain import produced no decisions: {result.get('funnel')}")
        return result, {"accepted_decisions": result["decisions_written"], "episodes": len(result["episodes"])}, {"funnel": result["funnel"]}
    raise RuntimeError(f"unknown job type {job_type}")


def execute_leased_job(row):
    conn = connect()
    key = row["job_key"]
    try:
        conn.execute("UPDATE jobs SET status='running',updated_at=? WHERE job_key=?", (utc_now(), key))
        log_event(conn, "job_started", {"config": json.loads(row["config_json"])}, key)
        result, counts, quality = execute_job(conn, row)
        complete_job(conn, key, output_hash=stable_hash(result), counts=counts, quality=quality)
        return True
    except Exception as exc:
        fail_job(conn, key, "".join(traceback.format_exception_only(type(exc), exc)).strip(), retry=True)
        return False


def run_leased_job(row):
    """Run each leased job in a fresh Python process so code edits and new job
    types are picked up without restarting the long-lived supervisor."""
    key = row["job_key"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "run-job", key],
            cwd=str(PROJECT_ROOT), env=env,
        )
        return proc.returncode == 0
    except Exception as exc:
        conn = connect()
        fail_job(conn, key, "".join(traceback.format_exception_only(type(exc), exc)).strip(), retry=True)
        return False


def cmd_run_job(args):
    conn = connect()
    row = conn.execute("SELECT * FROM jobs WHERE job_key=?", (args.job_key,)).fetchone()
    if not row:
        print_json({"ok": False, "error": "job_missing", "job_key": args.job_key})
        return 2
    ok = execute_leased_job(row)
    print_json({"ok": ok, "job_key": args.job_key})
    return 0 if ok else 1


def job_resource_class(job_type, config=None):
    config = config or {}
    if job_type == "collect_native_ops":
        return "native_ax"
    if job_type.startswith("collect_native") or job_type.startswith("collect_cross") or job_type == "collect_textedit_completion":
        return "screen"
    if job_type.startswith("collect_web"):
        return "browser_headless" if config.get("headless") is True else "screen"
    if job_type.startswith("ingest_"):
        return "ingest"
    if job_type in {"verify_scan", "export", "verify_export", "qwen_cpu_check", "audit", "release_check", "build_eval_pack"}:
        return "pipeline"
    return "misc"


def screen_lane_category(job_type):
    if job_type == "collect_cross_handoff":
        return "cross_app"
    return "native_mac"


def select_screen_candidate(conn, candidates):
    screen = []
    for row in candidates:
        cfg = json.loads(row["config_json"] or "{}")
        if job_resource_class(row["job_type"], cfg) == "screen":
            screen.append(row)
    if len(screen) < 2:
        return None
    native = sorted((r for r in screen if screen_lane_category(r["job_type"]) == "native_mac"), key=lambda r: r["created_at"])
    cross = sorted((r for r in screen if screen_lane_category(r["job_type"]) == "cross_app"), key=lambda r: r["created_at"])
    if not native:
        return cross[0] if cross else None
    if not cross:
        return native[0]
    recent = conn.execute(
        """SELECT job_type FROM jobs WHERE job_type IN ('collect_cross_handoff','collect_native_ops','collect_native_textedit','collect_native_finder','collect_native_workbench','collect_textedit_completion')
           AND status IN ('running','leased','complete') ORDER BY updated_at DESC LIMIT 2"""
    ).fetchall()
    recent_cross = sum(1 for r in recent if screen_lane_category(r["job_type"]) == "cross_app")
    if len(recent) >= 2 and recent_cross == 0:
        return cross[0]
    return native[0]


def spawn_leased_job(row):
    key = row["job_key"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    log_dir = PROJECT_ROOT / "logs" / "jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(log_dir / f"{key}.log", "ab", buffering=0)
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "run-job", key],
        cwd=str(PROJECT_ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )
    proc._slipstream_log_file = log_file
    return proc


def cmd_supervise(args):
    conn = connect()
    acquired = False
    for _attempt in range(20):
        try:
            acquired = acquire_coordinator(conn, lease_seconds=max(90, args.interval * 4))
            break
        except sqlite3.OperationalError:
            time.sleep(3)
    if not acquired:
        print_json({"ok": False, "error": "another coordinator holds the lease"})
        return 2
    SUPERVISOR_PID.write_text(str(os.getpid()))
    STOP_FILE.unlink(missing_ok=True)
    log_event(conn, "supervisor_started", {"pid": os.getpid(), "interval": args.interval, "mode": "parallel"})
    processed = 0
    running = {}
    resource_limits = {"screen": 1, "browser_headless": 2, "ingest": 2, "pipeline": 2, "misc": 1, "native_ax": 1}
    total_limit = 8
    try:
        while not STOP_FILE.exists():
            try:
                renew_coordinator(conn, lease_seconds=max(90, args.interval * 4), state=machine_state())
            except sqlite3.OperationalError as exc:
                # transient ledger contention must never kill the supervisor; retry next iteration
                log_event(conn, "coordinator_lease_retry", {"error": str(exc)[:200]})
                time.sleep(min(15, args.interval))
                continue
            for key, item in list(running.items()):
                rc = item["process"].poll()
                if rc is None:
                    continue
                row_now = conn.execute("SELECT status FROM jobs WHERE job_key=?", (key,)).fetchone()
                if row_now and row_now["status"] in ("leased", "running"):
                    fail_job(conn, key, f"worker process exited rc={rc} without recording completion", retry=True)
                log_event(conn, "worker_reaped", {"returncode": rc}, key)
                del running[key]

            for active in conn.execute("SELECT job_key,worker FROM jobs WHERE status IN ('leased','running') AND worker LIKE '%|pid:%'").fetchall():
                if active["job_key"] in running:
                    continue
                try:
                    pid = int(str(active["worker"]).rsplit("|pid:", 1)[1])
                    os.kill(pid, 0)
                except (ValueError, ProcessLookupError):
                    fail_job(conn, active["job_key"], "worker process is no longer running", retry=True)
                    log_event(conn, "worker_missing_requeued", {"worker": active["worker"]}, active["job_key"])
                except PermissionError:
                    pass

            if args.once and not running:
                row = lease_next(conn, lease_seconds=max(1800, args.interval * 20))
                if row:
                    run_leased_job(row)
                    processed += 1
                break

            while len(running) < total_limit:
                if (PROJECT_ROOT / "state" / "PAUSE").exists():
                    break
                # disk watchdog: never start frame-writing collectors when free space is low;
                # pipeline/export jobs continue because offload is the path back to free space
                try:
                    free_bytes = shutil.disk_usage(str(PROJECT_ROOT)).free
                except Exception:
                    free_bytes = 1 << 40
                disk_low = free_bytes < 2 * (1024 ** 3)
                candidates = runnable_jobs(conn)
                if disk_low:
                    candidates = [c for c in candidates if not c["job_type"].startswith("collect_")]


                chosen = None
                active_types = {row["job_type"] for row in conn.execute("SELECT DISTINCT job_type FROM jobs WHERE status IN ('leased','running')").fetchall()}
                screen_choice = select_screen_candidate(conn, candidates)
                for candidate in candidates:
                    if candidate["job_key"] in running:
                        continue
                    if candidate["job_type"].startswith("ingest_") and candidate["job_type"] in active_types:
                        continue
                    resource = job_resource_class(candidate["job_type"], json.loads(candidate["config_json"] or "{}"))
                    if resource == "screen" and screen_choice is not None and candidate["job_key"] != screen_choice["job_key"]:
                        continue
                    used_keys = set()
                    for active in conn.execute("SELECT job_key,job_type,config_json FROM jobs WHERE status IN ('leased','running')").fetchall():
                        try:
                            active_config = json.loads(active["config_json"] or "{}")
                        except Exception:
                            active_config = {}
                        if job_resource_class(active["job_type"], active_config) == resource:
                            used_keys.add(active["job_key"])
                    if len(used_keys) < resource_limits.get(resource, 1):
                        chosen = (candidate, resource)
                        break
                if not chosen:
                    break
                candidate, resource = chosen
                leased = lease_job(conn, candidate["job_key"], lease_seconds=max(1800, args.interval * 20))
                if not leased:
                    break
                try:
                    proc = spawn_leased_job(leased)
                    conn.execute("UPDATE jobs SET worker=? WHERE job_key=?", (f"{leased['worker']}|pid:{proc.pid}", leased["job_key"]))
                    running[leased["job_key"]] = {"process": proc, "resource": resource, "started_at": time.time()}
                    processed += 1
                except Exception as exc:
                    fail_job(conn, leased["job_key"], "".join(traceback.format_exception_only(type(exc), exc)).strip(), retry=True)
                    break
            if args.max_jobs and processed >= args.max_jobs and not running:
                break
            if not running and not runnable_jobs(conn):
                if args.max_jobs or args.once:
                    break
            time.sleep(args.interval)
    finally:
        for key, item in list(running.items()):
            try:
                item["process"].terminate()
            except Exception:
                pass
        time.sleep(0.2)
        for key, item in list(running.items()):
            if item["process"].poll() is None:
                try:
                    item["process"].kill()
                except Exception:
                    pass
            row_now = conn.execute("SELECT status FROM jobs WHERE job_key=?", (key,)).fetchone()
            if row_now and row_now["status"] in ("leased", "running"):
                fail_job(conn, key, "supervisor stopped while worker was active", retry=True)
        release_coordinator(conn)
        try:
            SUPERVISOR_PID.unlink()
        except FileNotFoundError:
            pass
        log_event(conn, "supervisor_stopped", {"pid": os.getpid(), "processed": processed})
    print_json({"ok": True, "processed": processed})
    return 0


def cmd_start_supervisor(args):
    info = supervisor_info()
    if info.get("running"):
        print_json({"ok": True, "already_running": True, **info})
        return 0
    LOGS_ROOT.mkdir(exist_ok=True)
    log = open(LOGS_ROOT / "supervisor.log", "ab", buffering=0)
    cmd = [sys.executable, str(Path(__file__).resolve()), "supervise", "--interval", str(args.interval)]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    proc = subprocess.Popen(cmd, cwd=str(PROJECT_ROOT), stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    time.sleep(0.5)
    print_json({"ok": proc.poll() is None, "pid": proc.pid, "log": "logs/supervisor.log"})
    return 0 if proc.poll() is None else 1


def cmd_stop(args):
    STOP_FILE.write_text(utc_now() + "\n")
    print_json({"ok": True, "stop_file": "state/STOP"})
    return 0


def cmd_resume(args):
    conn = connect()
    # Reconcile disk first, then ensure the smoke dependency chain exists exactly once.
    scan = scan_and_index(conn)
    log_event(conn, "resume_started", {"scan": scan["stats"]})
    jobs = []
    if args.smoke:
        collect = enqueue(conn, "collect_web", {"episodes": args.episodes, "start_seed": args.start_seed, "headless": True}, priority=10)
        verify = enqueue(conn, "verify_scan", {"after": collect}, priority=20, depends_on=[collect])
        export = enqueue(conn, "export", {"after": verify}, priority=30, depends_on=[verify])
        audit = enqueue(conn, "audit", {"after": export}, priority=40, depends_on=[export])
        release = enqueue(conn, "release_check", {"after": audit}, priority=50, depends_on=[audit])
        jobs = [collect, verify, export, audit, release]
    result = {"ok": True, "scan": scan["stats"], "ensured_jobs": jobs, "job_counts": job_status_counts(conn)}
    print_json(result)
    return 0


def cmd_collect(args):
    if args.family == "web":
        from webcollect import collect_web_batch
        result = collect_web_batch(episodes=args.episodes, start_seed=args.start_seed, headless=not args.headed, workers=args.workers)
    elif args.family == "web-form":
        from formcollect import collect_form_batch
        result = collect_form_batch(episodes=args.episodes, start_seed=args.start_seed, headless=not args.headed, workers=args.workers)
    elif args.family == "web-grid":
        from gridcollect import collect_grid_batch
        result = collect_grid_batch(episodes=args.episodes, start_seed=args.start_seed, headless=not args.headed, workers=args.workers)
    elif args.family == "native-textedit":
        from native_textedit import collect_textedit_episode
        result = collect_textedit_episode(seed=args.start_seed)
    else:
        raise SystemExit(f"unknown family {args.family}")
    print_json(result)
    return 0 if (result.get("accepted_decisions") or result.get("ok")) else 1


def cmd_verify(args):
    result = scan_and_index()
    print_json(result)
    return 0 if result["error_count"] == 0 else 1


def cmd_split(args):
    conn = connect()
    scan_and_index(conn)
    rows = conn.execute("SELECT split,COUNT(*) n FROM decisions_index GROUP BY split").fetchall()
    result = {"policy": "grouped-v1", "splits": {r["split"]: r["n"] for r in rows}}
    write_json_atomic(REPORTS_ROOT / "splits.json", result)
    print_json(result)
    return 0


def cmd_export(args):
    result = export_splits(shard_rows=args.shard_rows)
    print_json({"out_root": result["out_root"], "splits": {k: v["rows"] for k, v in result["manifest"]["splits"].items()}})
    return 0


def cmd_audit(args):
    result = audit_corpus()
    print_json(result)
    return 0 if result["scan_error_count"] == 0 else 1


def cmd_release(args):
    result = release_acceptance()
    print_json(result)
    return 0 if result["complete"] else 1


def cmd_verify_export(args):
    from loader import verify_export
    root = args.root or DATA_ROOT / "exports" / "current"
    result = verify_export(root, full=not args.sample_only)
    from training_views import validate_training_views
    result["training_views"] = validate_training_views(root)
    write_json_atomic(REPORTS_ROOT / "export-verify.json", result)
    print_json(result)
    return 0 if result.get("pass") and (result.get("training_views") or {}).get("pass") else 1


def cmd_build_eval(args):
    from evalpack import build_eval_pack
    result = build_eval_pack(workers=args.workers)
    print_json(result)
    return 0 if result.get("selftest_pass") else 1


def cmd_preprocess_check(args):
    from qwen_preprocess import run_cpu_preprocessing_check
    result = run_cpu_preprocessing_check(sample_count=args.sample_count, batch_size=args.batch_size, export_root=args.root)
    print_json(result)
    return 0 if result["cpu_preprocessing_verified"] else 1


def cmd_checkpoint_train(args):
    from checkpoint import create_train_checkpoint
    result = create_train_checkpoint(archive=not args.no_archive)
    print_json(result)
    return 0


def cmd_freeze_release(args):
    from release_freeze import freeze_release, validate_frozen_release
    frozen = freeze_release(release_id=args.release_id, export_root=args.export_root, evaluation_root=args.evaluation_root)
    result = {"freeze": frozen}
    if args.validate:
        result["acceptance"] = validate_frozen_release(frozen["root"], full=not args.sample_only)
    print_json(result)
    return 0 if not args.validate or result["acceptance"].get("complete") else 1


def cmd_accept_frozen(args):
    from release_freeze import validate_frozen_release
    result = validate_frozen_release(args.root, full=not args.sample_only)
    print_json(result)
    return 0 if result.get("complete") else 1


def cmd_enqueue(args):
    conn = connect()
    config = json.loads(args.config or "{}")
    key = enqueue(conn, args.job_type, config, priority=args.priority)
    print_json({"job_key": key, "job_type": args.job_type})
    return 0


def cmd_smoke(args):
    conn = connect()
    probe = enqueue(conn, "recovery_probe", {"probe": "smoke"}, priority=1)
    collect = enqueue(conn, "collect_web", {"episodes": 2, "start_seed": 2000, "headless": True}, priority=10, depends_on=[probe])
    verify = enqueue(conn, "verify_scan", {"after": collect}, priority=20, depends_on=[collect])
    export = enqueue(conn, "export", {"after": verify}, priority=30, depends_on=[verify])
    audit = enqueue(conn, "audit", {"after": export}, priority=40, depends_on=[export])
    print_json({"queued": [probe, collect, verify, export, audit]})
    return 0


def cmd_ingest(args):
    if args.source == "webchain":
        from import_webchain import import_webchain_shard
        result = import_webchain_shard(part=args.part, shard=args.shard, max_windows=args.max_windows, max_decisions=args.max_decisions)
        print_json({"ok": result["ok"], "decisions_written": result["decisions_written"], "episodes": len(result["episodes"]), "funnel": result["funnel"]})
        return 0 if result["ok"] else 1
    registry_path = PROJECT_ROOT / "config" / "source_registry.json"
    registry = read_json(registry_path, {"sources": []})
    result = {"ok": True, "admitted": 0, "registry": str(registry_path.relative_to(PROJECT_ROOT)), "sources": len(registry.get("sources", [])), "note": "no adapter requested"}
    print_json(result)
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="slipstream", description="Slipstream corpus collection and release CLI")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    r = sub.add_parser("resume")
    r.add_argument("--smoke", action="store_true")
    r.add_argument("--episodes", type=int, default=25)
    r.add_argument("--start-seed", type=int, default=1000)
    r.set_defaults(fn=cmd_resume)
    c = sub.add_parser("collect")
    c.add_argument("family", choices=["web", "web-form", "web-grid", "native-textedit"])
    c.add_argument("--episodes", type=int, default=1)
    c.add_argument("--start-seed", type=int, default=1000)
    c.add_argument("--headed", action="store_true")
    c.add_argument("--workers", type=int, default=1)
    c.set_defaults(fn=cmd_collect)
    ing = sub.add_parser("ingest")
    ing.add_argument("source", nargs="?", choices=["webchain"], default=None)
    ing.add_argument("--part", default=None)
    ing.add_argument("--shard", default=None)
    ing.add_argument("--max-windows", type=int, default=20)
    ing.add_argument("--max-decisions", type=int, default=100)
    ing.set_defaults(fn=cmd_ingest)
    sub.add_parser("verify").set_defaults(fn=cmd_verify)
    sub.add_parser("split").set_defaults(fn=cmd_split)
    e = sub.add_parser("export")
    e.add_argument("--shard-rows", type=int, default=1000)
    e.set_defaults(fn=cmd_export)
    ve = sub.add_parser("verify-export")
    ve.add_argument("--root", default=None)
    ve.add_argument("--sample-only", action="store_true")
    ve.set_defaults(fn=cmd_verify_export)
    sub.add_parser("audit").set_defaults(fn=cmd_audit)
    be = sub.add_parser("build-eval")
    be.add_argument("--workers", type=int, default=6)
    be.set_defaults(fn=cmd_build_eval)
    sub.add_parser("release").set_defaults(fn=cmd_release)
    pc = sub.add_parser("preprocess-check")
    pc.add_argument("--sample-count", type=int, default=6)
    pc.add_argument("--batch-size", type=int, default=2)
    pc.add_argument("--root", default=None)
    pc.set_defaults(fn=cmd_preprocess_check)
    cp = sub.add_parser("checkpoint-train")
    cp.add_argument("--no-archive", action="store_true")
    cp.set_defaults(fn=cmd_checkpoint_train)
    fr = sub.add_parser("freeze-release")
    fr.add_argument("--release-id", default=None)
    fr.add_argument("--export-root", default=None)
    fr.add_argument("--evaluation-root", default=None)
    fr.add_argument("--validate", action="store_true")
    fr.add_argument("--sample-only", action="store_true")
    fr.set_defaults(fn=cmd_freeze_release)
    af = sub.add_parser("accept-frozen")
    af.add_argument("root")
    af.add_argument("--sample-only", action="store_true")
    af.set_defaults(fn=cmd_accept_frozen)
    s = sub.add_parser("supervise")
    s.add_argument("--interval", type=int, default=5)
    s.add_argument("--once", action="store_true")
    s.add_argument("--max-jobs", type=int, default=0)
    s.set_defaults(fn=cmd_supervise)
    st = sub.add_parser("start-supervisor")
    st.add_argument("--interval", type=int, default=5)
    st.set_defaults(fn=cmd_start_supervisor)
    sub.add_parser("stop").set_defaults(fn=cmd_stop)
    q = sub.add_parser("enqueue")
    q.add_argument("job_type")
    q.add_argument("--config", default="{}")
    q.add_argument("--priority", type=int, default=100)
    q.set_defaults(fn=cmd_enqueue)
    rj = sub.add_parser("run-job")
    rj.add_argument("job_key")
    rj.set_defaults(fn=cmd_run_job)
    sub.add_parser("smoke-test").set_defaults(fn=cmd_smoke)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
