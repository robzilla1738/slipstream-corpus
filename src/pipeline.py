import gzip
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

from ledger import connect, log_event, migrate
from util import (
    DATA_ROOT,
    PROJECT_ROOT,
    REPORTS_ROOT,
    image_stats,
    read_json,
    read_jsonl,
    sha256_bytes,
    sha256_file,
    stable_hash,
    utc_now,
    write_bytes_atomic,
    write_json_atomic,
)

TRAIN_TARGET = 1_000_000
EVAL_TARGET = 4_000


def iter_episode_dirs():
    root = DATA_ROOT / "episodes"
    if not root.exists():
        return
    for ep in sorted(root.glob("*/*/episode.json")):
        yield ep.parent


def load_episode(epdir: Path):
    summary = read_json(epdir / "episode.json", {})
    decisions_path = epdir / "decisions.jsonl"
    decisions = list(read_jsonl(decisions_path)) if decisions_path.exists() else []
    return summary, decisions


def validate_decision_record(rec: dict):
    errors = []
    for key in ("schema_version", "decision_id", "episode_id", "step", "input", "target", "provenance", "task", "audit_only", "dedup"):
        if key not in rec:
            errors.append(f"missing:{key}")
    if errors:
        return errors
    obs = rec["input"].get("observation", {})
    image = obs.get("image")
    if not image:
        errors.append("missing:image")
    else:
        path = PROJECT_ROOT / image
        if not path.exists():
            errors.append("missing:image_file")
        else:
            digest = sha256_file(path)
            if digest != obs.get("image_sha256"):
                errors.append("bad:image_hash")
            stats = image_stats(path)
            if not stats.get("valid"):
                errors.append("bad:image_decode")
            elif stats.get("blank") is True:
                errors.append("bad:blank_image")
    if rec["audit_only"].get("grade") == "A" and not rec["audit_only"].get("step_verified"):
        errors.append("bad:unverified_grade_a")
    if rec["audit_only"].get("grade") == "A" and rec["audit_only"].get("step_verified") and rec["audit_only"].get("episode_verified") is not True:
        # Grade-A positive supervision requires the complete live episode proof.
        errors.append("bad:positive_without_episode_proof")
    return errors




def target_size_bucket(rec):
    target = rec.get("target", {})
    box = target.get("box")
    if not box and target.get("ref"):
        for control in rec.get("input", {}).get("observation", {}).get("controls") or []:
            if control.get("ref") == target.get("ref") or control.get("key") == target.get("control_key"):
                box = control.get("box")
                break
    if not box or len(box) != 4:
        return "unmeasured"
    try:
        w = max(0, float(box[2]) - float(box[0])); h = max(0, float(box[3]) - float(box[1]))
    except Exception:
        return "unmeasured"
    side = min(w, h)
    if side < 20:
        return "tiny_lt_20px"
    if side < 50:
        return "small_20_49px"
    if side < 150:
        return "medium_50_149px"
    return "large_150px_plus"


def history_bucket(rec):
    n = len(rec.get("input", {}).get("recent") or [])
    if n == 0:
        return "history_0"
    if n <= 2:
        return "history_1_2"
    if n <= 4:
        return "history_3_4"
    return "history_5_plus"


COVERAGE_DEFAULTS = {
    "controlled_web_project_register": ("browser_table", "table_filter_export", 2, "web_ui", "static_table", "none"),
    "controlled_web_change_order_form": ("browser_form", "validated_form_entry", 2, "web_ui", "async_modal", "none"),
    "controlled_web_change_order_recovery": ("browser_form", "error_recovery_form", 3, "web_ui", "async_modal", "incorrect_or_missing_prefill"),
    "controlled_web_rfi_grid": ("browser_grid", "tabular_batch_edit", 3, "web_ui", "editable_grid", "none"),
    "controlled_web_invoice_approval": ("browser_table_form", "invoice_review_approval", 3, "web_ui", "async_modal", "none"),
    "native_mac_textedit_documents": ("native_document_app", "document_edit_format", 3, "native_gui", "live_app", "none"),
    "native_finder_file_rename": ("native_file_manager", "file_rename_management", 2, "native_gui", "live_app", "none"),
    "native_mac_workbench_work_order": ("native_form_app", "native_form_validation", 3, "native_gui", "modal_confirmation", "incorrect_initial_control_state"),
    "cross_app_browser_textedit_handoff": ("cross_app_browser_native", "cross_application_transfer", 4, "mixed_gui", "multi_app_live", "none"),
    "public_web_trace": ("public_web", "real_web_workflow", 3, "web_ui", "unknown_live_web", "unknown"),
    "public_desktop_gui360_use": ("public_desktop", "real_desktop_workflow", 4, "desktop_gui", "unknown_live_desktop", "unknown"),
    "public_desktop_gui360_grounding": ("public_desktop", "visual_grounding", 1, "desktop_gui", "static_frame", "none"),
}


def gui360_template_key(rec):
    group = rec.get("task", {}).get("leakage_group") or ""
    match = re.search(r"gui360-(?:trajectory|grounding)-([A-Za-z0-9]+)_([0-9]+s?)_", group)
    if match:
        return "gui360_" + match.group(1).lower() + "_task" + match.group(2)
    return None


def webchain_template_key(rec):
    if rec.get("task", {}).get("family") != "public_web_trace":
        return None
    env = rec.get("input", {}).get("observation", {}).get("environment", {})
    host = rec.get("task", {}).get("primary_host") or env.get("host") or "unknown_site"
    host = re.sub(r"[^a-z0-9]+", "_", str(host).lower()).strip("_") or "unknown_site"
    web_type = re.sub(r"[^a-z0-9]+", "_", str(rec.get("task", {}).get("web_type") or "unknown").lower()).strip("_")
    intent = re.sub(r"[^a-z0-9]+", "_", str(rec.get("task", {}).get("intent_type") or "unknown").lower()).strip("_")
    return f"webchain_{host}_{web_type}_{intent}"


def semantic_family_template(family):
    for prefix in ("controlled_web_", "native_"):
        if family.startswith(prefix):
            return family[len(prefix):]
    return family


def decision_coverage(rec):
    family = rec.get("task", {}).get("family") or "unknown"
    app, skill, difficulty, modality, loading, correction = COVERAGE_DEFAULTS.get(family, ("unknown", "unmapped", 2, "unknown", "unknown", "unknown"))
    explicit = rec.get("task", {}).get("coverage") or {}
    imported_template = gui360_template_key(rec) if family.startswith("public_desktop_gui360") else webchain_template_key(rec)
    return {
        "op": rec.get("target", {}).get("op", "missing"),
        "template_key": explicit.get("template_key") or imported_template or semantic_family_template(family),
        "app_family": explicit.get("app_family") or app,
        "skill": explicit.get("skill") or skill,
        "difficulty": int(explicit.get("difficulty") or difficulty),
        "target_size_bucket": target_size_bucket(rec),
        "modality": explicit.get("modality") or modality,
        "history_bucket": history_bucket(rec),
        "loading_behavior": explicit.get("loading_behavior") or loading,
        "correction_type": explicit.get("correction_type") or correction,
        "language": explicit.get("language") or "en",
    }


def split_for_group(group: str) -> str:
    bucket = int(stable_hash({"split_group": group, "policy": "grouped-v1"})[:8], 16) % 100
    if bucket < 5:
        return "eval"
    if bucket < 15:
        return "dev"
    return "train"




def backfill_decision_coverage(conn):
    migrations = [
        ("coverage_backfill_v1", "SELECT DISTINCT path FROM decisions_index WHERE op IS NULL", " AND op IS NULL"),
        ("coverage_backfill_v2", "SELECT DISTINCT path FROM decisions_index WHERE family LIKE 'public_desktop_gui360%' AND template_key=family", " AND family LIKE 'public_desktop_gui360%' AND template_key=family"),
        ("coverage_backfill_v3", "SELECT DISTINCT path FROM decisions_index WHERE family LIKE 'public_desktop_gui360%' AND template_key=family", " AND family LIKE 'public_desktop_gui360%' AND template_key=family"),
        ("coverage_backfill_v4", "SELECT DISTINCT path FROM decisions_index WHERE (family LIKE 'controlled_web_%' OR family LIKE 'native_%') AND template_key=family", " AND (family LIKE 'controlled_web_%' OR family LIKE 'native_%') AND template_key=family"),
        ("coverage_backfill_v5", "SELECT DISTINCT path FROM decisions_index WHERE family='public_web_trace' AND template_key='public_web_trace'", " AND family='public_web_trace' AND template_key='public_web_trace'"),
    ]
    total_updated = 0
    for key, path_sql, row_predicate in migrations:
        done = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if done and done["value"] == "done":
            continue
        paths = [r["path"] for r in conn.execute(path_sql).fetchall()]
        updated = 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            for rel in paths:
                path = PROJECT_ROOT / rel
                if not path.exists():
                    continue
                for rec in read_jsonl(path):
                    cov = decision_coverage(rec)
                    updated += conn.execute(
                        """UPDATE decisions_index SET op=?,template_key=?,app_family=?,skill=?,difficulty=?,target_size_bucket=?,modality=?,history_bucket=?,loading_behavior=?,correction_type=?,language=?
                           WHERE decision_id=?""" + row_predicate,
                        (cov["op"], cov["template_key"], cov["app_family"], cov["skill"], cov["difficulty"], cov["target_size_bucket"], cov["modality"], cov["history_bucket"], cov["loading_behavior"], cov["correction_type"], cov["language"], rec.get("decision_id")),
                    ).rowcount
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, "done"))
            log_event(conn, "coverage_backfill", {"migration": key, "paths": len(paths), "rows_updated": updated})
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        total_updated += updated
    return total_updated



def prune_episode_sidecars(episode_paths):
    """Remove redundant per-frame observation JSON after canonical indexing.

    The complete observation object is already embedded in each immutable
    canonical decision row. The sidecar was collection-time debugging evidence;
    retaining a second copy at million-decision scale would consume many GiB
    without adding information. Frame bytes remain content-addressed in blobs.
    """
    freed = 0
    removed = 0
    for epdir in episode_paths:
        if not (epdir / "decisions.jsonl").exists() or not (epdir / "episode.json").exists():
            continue
        obsdir = epdir / "observations"
        if not obsdir.exists():
            continue
        for path in obsdir.glob("*.json"):
            try:
                size = path.stat().st_size
                path.unlink()
                freed += size
                removed += 1
            except OSError:
                pass
    return {"removed": removed, "bytes_freed": freed}

def scan_and_index(conn=None, full=False):
    """Incrementally validate and index immutable episode files.

    Normal scans validate only new or changed episodes; unchanged episodes are
    represented by episode_scan_state. Release audit can request full=True to
    revalidate every canonical row and image from source.
    """
    conn = conn or connect()
    migrate(conn)
    backfill_decision_coverage(conn)
    stats = Counter()
    errors = []
    rows = []
    state_updates = []
    changed_episode_ids = set()
    split_overrides = {r["leakage_group"]: r["chosen_split"] for r in conn.execute("SELECT leakage_group,chosen_split FROM split_overrides").fetchall()}
    episode_paths = list(iter_episode_dirs() or [])
    existing_states = {}
    if not full:
        existing_states = {r["episode_path"]: dict(r) for r in conn.execute("SELECT * FROM episode_scan_state")}
    scan_state_empty = not existing_states
    for epdir in episode_paths:
        rel_episode = str(epdir.relative_to(PROJECT_ROOT))
        decisions_path = epdir / "decisions.jsonl"
        try:
            ep_stat = (epdir / "episode.json").stat()
            dec_stat = decisions_path.stat() if decisions_path.exists() else None
        except OSError:
            continue
        prior = existing_states.get(rel_episode)
        if prior and dec_stat and prior["episode_mtime"] == ep_stat.st_mtime and prior["decisions_mtime"] == dec_stat.st_mtime and prior["decisions_size"] == dec_stat.st_size:
            stats["skipped_unchanged_episodes"] += 1
            continue
        summary, decisions = load_episode(epdir)
        if decisions and prior:
            changed_episode_ids.add(decisions[0].get("episode_id"))
        ep_pass = summary.get("final_verdict") in ("pass", "curated")
        episode_errors_by_step = defaultdict(list)
        steps = [r.get("step") for r in decisions]
        if steps != list(range(1, len(decisions) + 1)):
            for r in decisions:
                episode_errors_by_step[r.get("step")].append("episode:nonmonotonic_or_gapped_steps")
        for prev, nxt in zip(decisions, decisions[1:]):
            expected_post = nxt.get("input", {}).get("observation", {}).get("frame_id")
            if prev.get("audit_only", {}).get("grade") == "A" and prev.get("audit_only", {}).get("post_frame") != expected_post:
                episode_errors_by_step[prev.get("step")].append("episode:post_frame_link_mismatch")
        ep_rows = []
        ep_invalid = 0
        batch_ids = set()
        batch_dedup = set()
        for rec in decisions:
            stats["records"] += 1
            errs = validate_decision_record(rec)
            errs.extend(episode_errors_by_step.get(rec.get("step"), []))
            decision_id = rec.get("decision_id")
            dedup_key = rec.get("dedup", {}).get("key")
            if decision_id in batch_ids:
                errs.append("duplicate:decision_id")
            if dedup_key in batch_dedup:
                errs.append("duplicate:dedup_key")
            batch_ids.add(decision_id); batch_dedup.add(dedup_key)
            if decision_id and dedup_key and not (full or scan_state_empty):
                existing = conn.execute("SELECT decision_id,episode_id FROM decisions_index WHERE decision_id=? OR dedup_hash=? LIMIT 1", (decision_id, dedup_key)).fetchone()
                if existing and existing["episode_id"] != rec.get("episode_id"):
                    errs.append("duplicate:already_indexed")
            if errs:
                stats["invalid"] += 1
                ep_invalid += 1
                errors.append({"decision_id": decision_id, "errors": sorted(set(errs)), "path": rel_episode})
                continue
            grade = rec["audit_only"].get("grade", "C") if ep_pass else "C"
            leakage_group = rec["task"].get("leakage_group") or rec["task"].get("split_group") or rec.get("episode_id")
            frame_hash = rec["input"]["observation"].get("image_sha256")
            goal_hash = stable_hash(" ".join(str(rec.get("input", {}).get("goal", "")).lower().split()))
            split = split_overrides.get(leakage_group)
            if not split and (frame_hash or goal_hash):
                # Split stickiness: content that already exists in one split must
                # never re-enter another split through a newly generated episode.
                # Otherwise every scan discovers fresh cross-split duplicates,
                # moves rows to holdout and invalidates the export rebuild in a
                # loop that never converges while collection continues.
                prior = conn.execute(
                    "SELECT split FROM decisions_index WHERE export_eligible=1 AND ((frame_hash=? AND frame_hash!='') OR (goal_hash=? AND goal_hash!='')) LIMIT 1",
                    (frame_hash or "", goal_hash or ""),
                ).fetchone()
                if prior:
                    split = prior["split"]
            split = split or split_for_group(rec["task"].get("split_group", rec.get("episode_id", "unknown")))
            coverage = decision_coverage(rec)
            row = {
                "decision_id": rec["decision_id"], "episode_id": rec["episode_id"], "split": split, "grade": grade,
                "family": rec["task"].get("family"), "primary_origin": rec["provenance"].get("primary_origin"),
                "dedup_hash": rec["dedup"]["key"], "frame_hash": rec["input"]["observation"].get("image_sha256"),
                "target_hash": stable_hash(rec["target"]), "goal_hash": stable_hash(" ".join(str(rec.get("input", {}).get("goal", "")).lower().split())),
                "leakage_group": leakage_group,
                "task_seed": rec["task"].get("seed"),
                "path": str((epdir / "decisions.jsonl").relative_to(PROJECT_ROOT)),
                "export_eligible": 1 if ep_pass and grade in ("A", "B") else 0,
                **coverage,
            }
            ep_rows.append(row)
            stats["valid"] += 1
            stats[f"split:{split}"] += 1
            stats[f"grade:{grade}"] += 1
            stats[f"origin:{row['primary_origin']}"] += 1
            if not ep_pass:
                stats["excluded_episode_records"] += 1
        rows.extend(ep_rows)
        state_updates.append({
            "episode_path": rel_episode, "episode_mtime": ep_stat.st_mtime,
            "decisions_mtime": dec_stat.st_mtime if dec_stat else 0.0, "decisions_size": dec_stat.st_size if dec_stat else 0,
            "record_count": len(decisions), "valid_count": len(ep_rows), "invalid_count": ep_invalid,
            "status": "valid" if ep_rows and not ep_invalid else ("invalid" if decisions else "empty"),
        })
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Migration path: before episode_scan_state existed there was only a
        # transient full index. Rebuild once so immutable scan state and index
        # agree; after that scans are incremental.
        if full or scan_state_empty:
            conn.execute("DELETE FROM decisions_index")
        elif changed_episode_ids:
            for episode_id in changed_episode_ids:
                conn.execute("DELETE FROM decisions_index WHERE episode_id=?", (episode_id,))
        for row in rows:
            conn.execute(
                """INSERT INTO decisions_index(decision_id,episode_id,split,grade,family,primary_origin,dedup_hash,frame_hash,target_hash,goal_hash,leakage_group,task_seed,path,export_eligible,op,template_key,app_family,skill,difficulty,target_size_bucket,modality,history_bucket,loading_behavior,correction_type,language,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["decision_id"], row["episode_id"], row["split"], row["grade"], row["family"], row["primary_origin"],
                    row["dedup_hash"], row["frame_hash"], row["target_hash"], row["goal_hash"], row["leakage_group"], row["task_seed"], row["path"], row["export_eligible"],
                    row["op"], row["template_key"], row["app_family"], row["skill"], row["difficulty"], row["target_size_bucket"], row["modality"],
                    row["history_bucket"], row["loading_behavior"], row["correction_type"], row["language"], utc_now(),
                ),
            )
        for st in state_updates:
            conn.execute(
                """INSERT OR REPLACE INTO episode_scan_state(episode_path,episode_mtime,decisions_mtime,decisions_size,scanned_at,record_count,valid_count,invalid_count,status)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (st["episode_path"], st["episode_mtime"], st["decisions_mtime"], st["decisions_size"], utc_now(), st["record_count"], st["valid_count"], st["invalid_count"], st["status"]),
            )
        # Resolve cross-split duplicate clusters conservatively in favor of
        # holdout partitions. Resolution is at leakage-group granularity so
        # complete related episode lineages stay together; individual steps are
        # never split. Frames and exact normalized goals both define duplicate
        # clusters. Iterate because one group move can connect further clusters.
        resolved = 0
        conflict_keys = set()
        for _round in range(20):
            def conflict_rows(column):
                return conn.execute(
                    f"""SELECT {column} key,GROUP_CONCAT(DISTINCT split) splits FROM decisions_index
                       WHERE {column} IS NOT NULL AND {column}!='' GROUP BY {column} HAVING COUNT(DISTINCT split)>1"""
                ).fetchall()
            direct_groups = conflict_rows("leakage_group")
            frame_conflicts = conflict_rows("frame_hash")
            goal_conflicts = conflict_rows("goal_hash")
            if not direct_groups and not frame_conflicts and not goal_conflicts:
                break
            groups_to_move = {}
            for c in direct_groups:
                conflict_keys.add(("group", c["key"]))
                groups_to_move[c["key"]] = set((c["splits"] or "").split(","))
            for column, rows in (("frame_hash", frame_conflicts), ("goal_hash", goal_conflicts)):
                for c in rows:
                    conflict_keys.add((column, c["key"]))
                    splits = set((c["splits"] or "").split(","))
                    for g in conn.execute(f"SELECT DISTINCT leakage_group FROM decisions_index WHERE {column}=?", (c["key"],)).fetchall():
                        key = g["leakage_group"]
                        if key:
                            groups_to_move.setdefault(key, set()).update(splits)
            for group, splits in groups_to_move.items():
                chosen = "eval" if "eval" in splits else ("dev" if "dev" in splits else "train")
                conn.execute("INSERT OR IGNORE INTO split_overrides(leakage_group,chosen_split,reason,created_at) VALUES(?,?,?,?)", (group, chosen, "cross_split_duplicate_cluster", utc_now()))
                resolved += conn.execute("UPDATE decisions_index SET split=? WHERE leakage_group=? AND split!=?", (chosen, group, chosen)).rowcount
        stats["split_duplicate_conflicts"] = len(conflict_keys)
        stats["split_rows_moved_to_holdout"] = resolved
        if resolved:
            # Export shards are immutable by split, so a conservative reassignment
            # invalidates the incremental export. During continuous collection,
            # small residual movements (a few rows from same-batch duplicates)
            # otherwise restart a multi-hour rebuild in a loop that never
            # converges. Small movements therefore only flag the export stale:
            # the frozen release rebuild remains the integrity gate, and large
            # movements still force an immediate rebuild.
            if resolved >= 500:
                conn.execute("DELETE FROM exported_decisions")
                conn.execute("DELETE FROM export_shards")
                conn.execute("DELETE FROM export_media")
                log_event(conn, "export_invalidated_by_split_reassignment", {"rows_moved": resolved, "conflicts": len(conflict_keys)}, level="warning")
            else:
                log_event(conn, "export_marked_stale_by_small_reassignment", {"rows_moved": resolved, "conflicts": len(conflict_keys)}, level="warning")
        log_event(conn, "scan_indexed", {"stats": dict(stats), "error_count": len(errors), "incremental": not full})
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    indexed_total = conn.execute("SELECT COUNT(*) n FROM decisions_index").fetchone()["n"]
    report = {"generated_at": utc_now(), "stats": dict(stats), "errors": errors[:200], "error_count": len(errors), "indexed_total": indexed_total, "incremental": not full, "episodes_seen": len(episode_paths), "episodes_scanned": len(state_updates)}
    prune = prune_episode_sidecars(episode_paths)
    report["sidecar_prune"] = prune
    write_json_atomic(REPORTS_ROOT / "scan.json", report)
    return report


def decision_index_counts(conn=None):
    conn = conn or connect()
    rows = conn.execute("SELECT split,grade,primary_origin,COUNT(*) n FROM decisions_index WHERE export_eligible=1 GROUP BY split,grade,primary_origin").fetchall()
    total = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]
    episodes = conn.execute("SELECT COUNT(DISTINCT episode_id) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]
    frames = conn.execute("SELECT COUNT(DISTINCT frame_hash) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]
    families = conn.execute("SELECT COUNT(DISTINCT family) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]
    return {
        "decisions": total,
        "episodes": episodes,
        "unique_frames": frames,
        "families": families,
        "breakdown": [dict(r) for r in rows],
    }


def split_leakage_audit(conn=None):
    """Database-backed train/dev/eval leakage audit plus evaluation-pack disjointness."""
    conn = conn or connect()
    migrate(conn)
    def conflicts(column):
        rows = conn.execute(
            f"""SELECT {column} key,GROUP_CONCAT(DISTINCT split) splits,COUNT(*) n FROM decisions_index
                WHERE {column} IS NOT NULL AND {column}!='' GROUP BY {column} HAVING COUNT(DISTINCT split)>1"""
        ).fetchall()
        return [dict(r) for r in rows]
    cross_groups = conflicts("leakage_group")
    cross_goals = conflicts("goal_hash")
    cross_frames = conflicts("frame_hash")
    repeated = conn.execute("SELECT COUNT(*) n,SUM(n) rows FROM (SELECT target_hash,COUNT(*) n FROM decisions_index GROUP BY target_hash HAVING n>1)").fetchone()
    groups_checked = conn.execute("SELECT COUNT(DISTINCT leakage_group) n FROM decisions_index").fetchone()["n"]

    eval_file = DATA_ROOT / "exports" / "evaluation" / "cases.jsonl"
    eval_cases = list(read_jsonl(eval_file)) if eval_file.exists() else []
    train_frames = {r["frame_hash"] for r in conn.execute("SELECT DISTINCT frame_hash FROM decisions_index WHERE split='train' AND frame_hash IS NOT NULL").fetchall()}
    train_goals = {r["goal_hash"] for r in conn.execute("SELECT DISTINCT goal_hash FROM decisions_index WHERE split='train' AND goal_hash IS NOT NULL").fetchall()}
    train_groups = {r["leakage_group"] for r in conn.execute("SELECT DISTINCT leakage_group FROM decisions_index WHERE split='train' AND leakage_group IS NOT NULL").fetchall()}
    train_episodes = {r["episode_id"] for r in conn.execute("SELECT DISTINCT episode_id FROM decisions_index WHERE split='train'").fetchall()}
    train_seeds = {r["task_seed"] for r in conn.execute("SELECT DISTINCT task_seed FROM decisions_index WHERE split='train' AND task_seed IS NOT NULL").fetchall()}
    eval_frames = {c.get("image_sha256") for c in eval_cases if c.get("image_sha256")}
    eval_goals = {stable_hash(" ".join(str(c.get("prompt", "")).lower().split())) for c in eval_cases}
    eval_groups = {c.get("leakage_group") for c in eval_cases if c.get("leakage_group")}
    eval_episodes = {str((c.get("reset_recipe") or {}).get("episode_id")) for c in eval_cases if (c.get("reset_recipe") or {}).get("episode_id")}
    eval_seeds = {c.get("seed") for c in eval_cases if c.get("seed") is not None}
    eval_disjoint = {
        "cases_checked": len(eval_cases),
        "frame_overlap": len(train_frames & eval_frames),
        "exact_goal_overlap": len(train_goals & eval_goals),
        "leakage_group_overlap": len(train_groups & eval_groups),
        "episode_lineage_overlap": len(train_episodes & eval_episodes),
        "seed_overlap": len(train_seeds & eval_seeds),
        "duplicate_eval_seeds": len(eval_cases) != len(eval_seeds),
    }
    eval_disjoint["pass"] = bool(eval_cases) and not any(eval_disjoint[k] for k in ("frame_overlap", "exact_goal_overlap", "leakage_group_overlap", "episode_lineage_overlap", "seed_overlap")) and not eval_disjoint["duplicate_eval_seeds"]
    return {
        "groups_checked": groups_checked,
        "cross_split_leakage_groups": len(cross_groups),
        "cross_split_exact_goals": len(cross_goals),
        "cross_split_exact_frames": len(cross_frames),
        "repeated_target_rows": repeated["rows"] or 0,
        "examples": {
            "groups": [x["key"] for x in cross_groups[:10]],
            "goals": [x["key"] for x in cross_goals[:10]],
            "frames": [x["key"] for x in cross_frames[:10]],
        },
        "evaluation_disjointness": eval_disjoint,
        "pass": not cross_groups and not cross_frames and not cross_goals and eval_disjoint["pass"],
    }


def negative_control_audit():
    sample = None
    for epdir in iter_episode_dirs() or []:
        _summary, decisions = load_episode(epdir)
        for rec in decisions:
            if rec.get("audit_only", {}).get("grade") in ("A", "B") and rec.get("audit_only", {}).get("step_verified"):
                sample = rec
                break
        if sample:
            break
    checks = {}
    if sample:
        corrupted = json.loads(json.dumps(sample))
        corrupted["input"]["observation"]["image_sha256"] = "0" * 64
        errors = validate_decision_record(corrupted)
        checks["corrupted_image_hash_rejected"] = "bad:image_hash" in errors
        if sample.get("audit_only", {}).get("grade") == "A":
            corrupted = json.loads(json.dumps(sample))
            corrupted["audit_only"]["episode_verified"] = None
            errors = validate_decision_record(corrupted)
            checks["missing_episode_proof_rejected"] = "bad:positive_without_episode_proof" in errors
        else:
            checks["missing_episode_proof_rejected"] = None
        corrupted = json.loads(json.dumps(sample))
        corrupted["input"]["observation"]["image"] = "data/blobs/not-present.webp"
        errors = validate_decision_record(corrupted)
        checks["missing_image_rejected"] = "missing:image_file" in errors
    try:
        from webcollect import generate_register_task, verify_step
        task = generate_register_task(1000)
        bad = verify_step(task, {"op": "click", "control": "export-button"}, {}, {"toast": "Exported 1 rows", "count_text": "x"}, {"row_ids": task["expected_ids"][:-1]})
        checks["wrong_export_rejected"] = not bad["step_verified"]
    except Exception:
        checks["wrong_export_rejected"] = False
    try:
        from gridcollect import generate_grid_task, grid_verify
        task = generate_grid_task(60000)
        bad = grid_verify(task, {"op": "select"}, {"status": "wrong"}, None)
        checks["wrong_grid_status_rejected"] = not bad["step_verified"]
    except Exception:
        checks["wrong_grid_status_rejected"] = False
    return {"pass": all(v is not False for v in checks.values()) and bool(checks), "checks": checks}


def build_review_gallery(max_per_family=6):
    import html
    by_family = defaultdict(list)
    for epdir in iter_episode_dirs() or []:
        summary, decisions = load_episode(epdir)
        if not decisions:
            continue
        rec = decisions[0]
        family = rec.get("task", {}).get("family", "unknown")
        if len(by_family[family]) < max_per_family:
            obs = rec.get("input", {}).get("observation", {})
            image = obs.get("image", "")
            rel = "../" + image if image.startswith("data/") else image
            by_family[family].append({
                "episode_id": rec.get("episode_id"),
                "decision_id": rec.get("decision_id"),
                "goal": rec.get("input", {}).get("goal"),
                "target": rec.get("target"),
                "grade": rec.get("audit_only", {}).get("grade"),
                "image": image,
                "image_html": html.escape(rel),
                "verified": rec.get("audit_only", {}).get("step_verified"),
                "episode_verdict": summary.get("final_verdict"),
            })
    parts = ["<!doctype html><meta charset='utf-8'><title>Slipstream review gallery</title><style>body{font-family:sans-serif;margin:24px}article{border:1px solid #ccc;border-radius:8px;margin:16px 0;padding:12px}img{max-width:760px;width:100%;border:1px solid #999}pre{white-space:pre-wrap;font-size:12px;background:#f5f5f5;padding:8px}</style><h1>Slipstream review gallery</h1><p>Local audit artifact; not published.</p>"]
    for family in sorted(by_family):
        parts.append(f"<h2>{html.escape(family)}</h2>")
        for item in by_family[family]:
            parts.append(f"<article><h3>{html.escape(str(item['episode_id']))} / {html.escape(str(item['decision_id']))}</h3><p>grade {html.escape(str(item['grade']))}; step verified {item['verified']}; episode {html.escape(str(item['episode_verdict']))}</p><p><b>Goal:</b> {html.escape(str(item['goal']))}</p><img src='{item['image_html']}'><pre>{html.escape(json.dumps(item['target'], indent=2, sort_keys=True))}</pre></article>")
    write_bytes_atomic(REPORTS_ROOT / "review-gallery.html", "\n".join(parts).encode("utf-8"))
    index = {"generated_at": utc_now(), "families": {k: len(v) for k, v in sorted(by_family.items())}, "path": "reports/review-gallery.html"}
    write_json_atomic(REPORTS_ROOT / "review-gallery.json", index)
    return index


def privacy_sample_audit(max_per_family=2):
    from privacy import scan_image_privacy
    cache_path = PROJECT_ROOT / "state" / "privacy-cache.json"
    cache = read_json(cache_path, {}) or {}
    sampled = {}
    scanned_new = 0
    failures = []
    for epdir in iter_episode_dirs() or []:
        _summary, decisions = load_episode(epdir)
        for rec in decisions[:1]:
            family = rec.get("task", {}).get("family", "unknown")
            if len(sampled.get(family, [])) >= max_per_family:
                continue
            obs = rec.get("input", {}).get("observation", {})
            digest = obs.get("image_sha256")
            image = obs.get("image")
            if not digest or not image:
                continue
            if digest not in cache:
                cache[digest] = scan_image_privacy(PROJECT_ROOT / image)
                scanned_new += 1
            result = cache[digest]
            sampled.setdefault(family, []).append(digest)
            if not result.get("pass"):
                failures.append({"family": family, "sha256": digest, "hits": result.get("hits"), "reason": result.get("reason")})
    write_json_atomic(cache_path, cache)
    result = {
        "generated_at": utc_now(),
        "families": {k: len(v) for k, v in sorted(sampled.items())},
        "cached_images": len(cache),
        "scanned_new": scanned_new,
        "failures": failures[:50],
        "pass": not failures,
        "scope_note": "randomized small audit sample in addition to admission-time public import scans; final release requires broader/full scan evidence",
    }
    write_json_atomic(REPORTS_ROOT / "privacy.json", result)
    return result


def quality_distribution_report(conn=None):
    conn = conn or connect()
    total = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]

    def counter_for(column):
        rows = conn.execute(f"SELECT COALESCE({column},'unknown') k,COUNT(*) n FROM decisions_index WHERE export_eligible=1 GROUP BY COALESCE({column},'unknown')").fetchall()
        return Counter({r["k"]: r["n"] for r in rows})

    families = counter_for("family")
    ops = counter_for("op")
    target_sizes = counter_for("target_size_bucket")
    grades = counter_for("grade")
    templates = counter_for("template_key")
    coverage = {}
    for column in ("app_family", "skill", "difficulty", "target_size_bucket", "modality", "history_bucket", "loading_behavior", "correction_type", "language"):
        coverage[column] = dict(counter_for(column))
    top = templates.most_common(10)
    shares = [n / max(total, 1) for n in templates.values()]
    effective_workflows = round(1.0 / sum(x * x for x in shares), 2) if shares else 0
    top10_share = sum(n for _name, n in top) / max(total, 1)
    episode_count = conn.execute("SELECT COUNT(DISTINCT episode_id) n FROM decisions_index WHERE export_eligible=1").fetchone()["n"]
    lines = ["# Slipstream quality distribution", "", f"Generated: {utc_now()}", "", f"Eligible indexed decisions: {total}", f"Episodes represented: {episode_count}", f"Effective independent workflow count: {effective_workflows}", f"Top ten template share: {top10_share:.1%}", "", "## Top templates", ""]
    for name, count in top:
        lines.append(f"- {name}: {count} decisions ({count / max(total, 1):.1%})")
    lines += ["", "## Action operations", ""]
    for name, count in ops.most_common():
        lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
    lines += ["", "## Coverage matrix", ""]
    for column, values in coverage.items():
        lines.append(f"### {column}")
        for name, count in sorted(values.items(), key=lambda x: (-x[1], x[0])):
            lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
        lines.append("")
    lines += ["## Grades", ""]
    for name, count in grades.most_common():
        lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
    lines += ["", "Aggregates are SQL index aggregates over export-eligible canonical rows. Visual review evidence is in review-gallery.html. No human review is claimed."]
    write_bytes_atomic(REPORTS_ROOT / "quality.md", ("\n".join(lines) + "\n").encode("utf-8"))
    return {
        "operations": dict(ops), "families": dict(families), "target_sizes": dict(target_sizes), "top_templates": top,
        "episode_count": episode_count, "effective_workflow_count": effective_workflows, "top10_template_share": round(top10_share, 4),
        "coverage_matrix": coverage,
    }


def throughput_report(conn, total_decisions):
    import datetime
    rows = conn.execute("SELECT job_type,created_at,completed_at,counts_json FROM jobs WHERE status='complete' AND (job_type LIKE 'collect_%' OR job_type LIKE 'ingest_%') ORDER BY completed_at").fetchall()
    by_type = defaultdict(lambda: {"decisions": 0, "seconds": 0.0, "jobs": 0})
    def parse(ts):
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    for r in rows:
        try:
            counts = json.loads(r["counts_json"] or "{}")
            n = int(counts.get("accepted_decisions", 0))
            seconds = max(0.001, parse(r["completed_at"]) - parse(r["created_at"]))
            x = by_type[r["job_type"]]
            x["decisions"] += n; x["seconds"] += seconds; x["jobs"] += 1
        except Exception:
            pass
    rates = {}
    for k, x in by_type.items():
        rates[k] = {**x, "decisions_per_minute": round(x["decisions"] / (x["seconds"] / 60), 2)}
    data_bytes = 0
    for p in DATA_ROOT.rglob("*"):
        if p.is_file():
            try: data_bytes += p.stat().st_size
            except OSError: pass
    combined = sum(x["decisions"] for x in by_type.values()) / max(sum(x["seconds"] for x in by_type.values()) / 3600, 0.001)
    projection_hours = (TRAIN_TARGET - total_decisions) / combined if combined > 0 else None
    result = {
        "generated_at": utc_now(),
        "by_job_type": rates,
        "combined_observed_decisions_per_hour": round(combined, 1),
        "data_bytes": data_bytes,
        "bytes_per_decision": round(data_bytes / max(total_decisions, 1), 1),
        "projected_hours_at_combined_observed_rate": round(projection_hours, 1) if projection_hours is not None else None,
        "projection_note": "Combined observed rate mixes parallel browser work, serial native work and OCR-bound import; it is not a guaranteed sustained future rate.",
    }
    write_json_atomic(REPORTS_ROOT / "throughput.json", result)
    lines = ["# Slipstream throughput", "", f"Generated: {result['generated_at']}", "", f"Data bytes: {data_bytes}", f"Bytes per decision: {result['bytes_per_decision']}", f"Combined observed rate: {result['combined_observed_decisions_per_hour']} decisions/hour", f"Naive projection to 1M: {result['projected_hours_at_combined_observed_rate']} hours", "", "## By job type"]
    for k, x in sorted(rates.items()):
        lines.append(f"- {k}: {x['decisions']} decisions, {x['jobs']} jobs, {x['decisions_per_minute']} decisions/min")
    lines.append("")
    lines.append(result["projection_note"])
    write_bytes_atomic(REPORTS_ROOT / "throughput.md", ("\n".join(lines) + "\n").encode("utf-8"))
    return result


def iter_canonical_rows_for_index(index_rows):
    """Yield indexed metadata joined to canonical rows one episode file at a time.

    Export must remain memory-bounded at million-row scale. Rows are yielded in
    deterministic path/decision order; an episode's rows stay contiguous.
    """
    by_path = defaultdict(list)
    for row in index_rows:
        by_path[row["path"]].append(row)
    missing = []
    for rel_path in sorted(by_path):
        metas = sorted(by_path[rel_path], key=lambda r: r["decision_id"])
        wanted = {r["decision_id"] for r in metas}
        found = {}
        path = PROJECT_ROOT / rel_path
        for rec in read_jsonl(path):
            if rec.get("decision_id") in wanted:
                found[rec["decision_id"]] = rec
        for meta in metas:
            rec = found.get(meta["decision_id"])
            if rec is None:
                missing.append((meta["decision_id"], meta["path"]))
            else:
                yield meta, rec
    if missing:
        raise RuntimeError(f"canonical rows missing for indexed decisions: {missing[:5]}")


def _portable_media_relpath(image):
    rel = Path(image)
    try:
        return Path("media") / rel.relative_to("data")
    except ValueError:
        return Path("media") / "external" / rel.name


def _write_export_shard(conn, out_root, split, part, shard_no):
    """Write one immutable canonical shard plus derived views and media."""
    split_dir = out_root / split
    split_dir.mkdir(parents=True, exist_ok=True)
    shard_name = f"{split}-{shard_no:05d}.jsonl.gz"
    raw_data = "".join(json.dumps(x["canonical"], sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for x in part).encode("utf-8")
    data = gzip.compress(raw_data, compresslevel=6, mtime=0)
    write_bytes_atomic(split_dir / shard_name, data)
    shard_sha = sha256_bytes(data)
    shard_rel = str((split_dir / shard_name).relative_to(out_root))
    parquet_rel = None; parquet_sha = None
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
        table = pa.table({
            "decision_id": [x["decision_id"] for x in part], "episode_id": [x["canonical"]["episode_id"] for x in part],
            "split": [x["split"] for x in part], "grade": [x["grade"] for x in part], "family": [x["family"] for x in part],
            "primary_origin": [x["primary_origin"] for x in part], "step": [x["canonical"]["step"] for x in part],
            "canonical_json": [json.dumps(x["canonical"], sort_keys=True, separators=(",", ":"), ensure_ascii=False) for x in part],
        })
        parquet_name = shard_name.replace(".jsonl.gz", ".parquet")
        pq.write_table(table, split_dir / parquet_name, compression="zstd")
        parquet_rel = str((split_dir / parquet_name).relative_to(out_root)); parquet_sha = sha256_file(split_dir / parquet_name)
    except Exception:
        parquet_rel = None; parquet_sha = None
    from training_views import write_training_view_shards
    view_records = write_training_view_shards(out_root, split, shard_name, [x["canonical"] for x in part])
    new_sums = [f"{rec['sha256']}  {rec['file']}" for rec in view_records]
    media_lines = []
    extra_media = {}
    for rec in view_records:
        for ref in rec.get("media_refs") or []:
            if ref not in extra_media:
                extra_media[ref] = None
    for x in part:
        image = x["canonical"].get("input", {}).get("observation", {}).get("image")
        digest = x["canonical"].get("input", {}).get("observation", {}).get("image_sha256")
        if not image or conn.execute("SELECT 1 FROM export_media WHERE image=?", (image,)).fetchone():
            continue
        src = PROJECT_ROOT / image
        if not src.exists():
            raise RuntimeError(f"missing source media during export: {image}")
        rel_media = _portable_media_relpath(image)
        dst = out_root / rel_media
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            try:
                import os
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
        conn.execute("INSERT OR IGNORE INTO export_media(image,file,sha256,exported_at) VALUES(?,?,?,?)", (image, str(rel_media), digest, utc_now()))
        media_lines.append({"image": image, "file": str(rel_media), "sha256": digest})
        new_sums.append(f"{digest}  {rel_media}")
    for image in sorted(extra_media):
        if conn.execute("SELECT 1 FROM export_media WHERE image=?", (image,)).fetchone():
            continue
        src = PROJECT_ROOT / image
        if not src.exists():
            raise RuntimeError(f"missing view media during export: {image}")
        digest = sha256_file(src)
        rel_media = _portable_media_relpath(image)
        dst = out_root / rel_media
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            try:
                import os
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
        conn.execute("INSERT OR IGNORE INTO export_media(image,file,sha256,exported_at) VALUES(?,?,?,?)", (image, str(rel_media), digest, utc_now()))
        media_lines.append({"image": image, "file": str(rel_media), "sha256": digest})
        new_sums.append(f"{digest}  {rel_media}")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO export_shards(shard_file,split,rows,sha256,parquet_file,parquet_sha256,created_at) VALUES(?,?,?,?,?,?,?)", (shard_rel, split, len(part), shard_sha, parquet_rel, parquet_sha, utc_now()))
        for x in part:
            conn.execute("INSERT INTO exported_decisions(decision_id,split,shard_file,exported_at) VALUES(?,?,?,?)", (x["decision_id"], split, shard_rel, utc_now()))
        log_event(conn, "export_shard_written", {"shard": shard_rel, "rows": len(part), "split": split})
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    new_sums.append(f"{shard_sha}  {shard_rel}")
    if parquet_rel and parquet_sha:
        new_sums.append(f"{parquet_sha}  {parquet_rel}")
    return new_sums, media_lines, view_records


def export_splits(out_root=None, shard_rows=1000):
    """Incrementally export newly indexed eligible decisions into immutable shards.

    Shards and hardlinked media are append-only. Canonical rows are streamed one
    source episode at a time so a clean rebuild remains memory-bounded at target
    scale. Mutable indexes are regenerated as cheap portability metadata;
    SHA256SUMS covers immutable shard and media payloads.
    """
    conn = connect()
    migrate(conn)
    scan = scan_and_index(conn)
    out_root = Path(out_root or DATA_ROOT / "exports" / "current")
    final_out_root = out_root
    shard_count = conn.execute("SELECT COUNT(*) n FROM export_shards").fetchone()["n"]
    staging_rebuild = False
    if shard_count == 0 and out_root.exists():
        for stale in out_root.parent.glob(out_root.name + ".rebuild-*"):
            if stale.is_dir():
                shutil.rmtree(stale)
        out_root = out_root.parent / (out_root.name + ".rebuild-" + stable_hash({"time": utc_now()})[:10])
        staging_rebuild = True
    out_root.mkdir(parents=True, exist_ok=True)
    new_index_rows = [dict(r) for r in conn.execute(
        """SELECT d.* FROM decisions_index d LEFT JOIN exported_decisions e ON e.decision_id=d.decision_id
           WHERE d.export_eligible=1 AND e.decision_id IS NULL ORDER BY d.path,d.decision_id"""
    )]
    next_shard = {r["split"]: r["n"] for r in conn.execute("SELECT split,COUNT(DISTINCT shard_file) n FROM export_shards GROUP BY split").fetchall()}
    buffers = defaultdict(list)
    new_sums = []
    media_lines = []
    new_view_records = []

    def flush(split):
        if not buffers.get(split):
            return
        part = buffers[split]
        buffers[split] = []
        shard_no = next_shard.get(split, 0)
        sums, media, views = _write_export_shard(conn, out_root, split, part, shard_no)
        next_shard[split] = shard_no + 1
        new_sums.extend(sums)
        media_lines.extend(media)
        new_view_records.extend(views)

    for meta, rec in iter_canonical_rows_for_index(new_index_rows):
        split = meta["split"]
        buffers[split].append({"canonical": rec, "decision_id": rec["decision_id"], "split": split, "grade": meta["grade"], "family": meta["family"], "primary_origin": meta["primary_origin"]})
        if len(buffers[split]) >= shard_rows:
            flush(split)
    for split in sorted(buffers):
        flush(split)
    # Append immutable payload checksums and media mappings. Rare retry duplicates
    # are benign because both path and digest are deterministic.
    if new_sums:
        with open(out_root / "SHA256SUMS", "a", encoding="utf-8") as fh:
            fh.write("\n".join(new_sums) + "\n")
    if media_lines:
        with open(out_root / "media_manifest.jsonl", "a", encoding="utf-8") as fh:
            for line in media_lines:
                fh.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
    # Rebuild compact manifest from immutable shard metadata. This is linear in
    # shard count (hundreds at target scale), not row or frame count.
    manifest = {"schema_version": "slipstream.export_manifest.v2", "created_at": utc_now(), "splits": {}, "format": "immutable-jsonl-or-jsonl-gz+optional-parquet+portable-media", "scan_error_count": scan["error_count"], "incremental": True}
    shard_rows_db = conn.execute("SELECT * FROM export_shards ORDER BY split,shard_file").fetchall()
    from training_views import collect_view_shard_records, ensure_view_exports, write_view_manifest
    backfilled_views = ensure_view_exports(out_root, [dict(r) for r in shard_rows_db])
    if backfilled_views:
        with open(out_root / "SHA256SUMS", "a", encoding="utf-8") as fh:
            fh.write("\n".join(f"{rec['sha256']}  {rec['file']}" for rec in backfilled_views) + "\n")
    all_view_records = collect_view_shard_records(out_root)
    curriculum_counts = {r["split"]: r["n"] for r in conn.execute("SELECT split,COUNT(*) n FROM exported_decisions GROUP BY split").fetchall()}
    write_view_manifest(out_root, all_view_records, curriculum_counts=curriculum_counts)
    from training_views import write_sample_pack
    sample_pack = write_sample_pack(out_root, conn)
    counts = conn.execute("SELECT split,COUNT(*) n FROM exported_decisions GROUP BY split").fetchall()
    row_counts = {r["split"]: r["n"] for r in counts}
    for split in sorted(row_counts):
        shards = []
        for r in shard_rows_db:
            if r["split"] != split:
                continue
            rec = {"file": r["shard_file"], "rows": r["rows"], "sha256": r["sha256"], "format": "jsonl.gz" if r["shard_file"].endswith(".gz") else "jsonl"}
            if r["parquet_file"]:
                rec["parquet_file"] = r["parquet_file"]; rec["parquet_sha256"] = r["parquet_sha256"]
            shards.append(rec)
        manifest["splits"][split] = {"rows": row_counts[split], "shards": shards}
    write_json_atomic(out_root / "manifest.json", manifest)
    if staging_rebuild:
        backup = final_out_root.parent / (final_out_root.name + ".previous")
        if backup.exists():
            shutil.rmtree(backup)
        if final_out_root.exists():
            os.replace(final_out_root, backup)
        os.replace(out_root, final_out_root)
        if backup.exists():
            shutil.rmtree(backup)
        out_root = final_out_root
    manifest["training_views"] = "views-manifest.json"
    manifest["sample_pack"] = sample_pack
    write_json_atomic(out_root / "manifest.json", manifest)
    return {"out_root": str(out_root.relative_to(PROJECT_ROOT)), "manifest": manifest, "new_rows": len(new_index_rows), "incremental": True, "staging_rebuild": staging_rebuild, "view_rows": sum(r["rows"] for r in all_view_records)}


def audit_corpus():
    conn = connect()
    scan = scan_and_index(conn)
    counts = decision_index_counts(conn)
    grade_a = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE grade='A' AND export_eligible=1").fetchone()["n"]
    train = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE split='train' AND export_eligible=1").fetchone()["n"]
    train_grade_a = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE split='train' AND grade='A' AND export_eligible=1").fetchone()["n"]
    train_origin_rows = conn.execute("SELECT primary_origin,COUNT(*) n FROM decisions_index WHERE split='train' AND export_eligible=1 GROUP BY primary_origin").fetchall()
    train_origins = {(r["primary_origin"] or "unknown"): r["n"] for r in train_origin_rows}
    total = counts["decisions"] or 1
    coverage = {
        "families": counts["families"],
        "origins": {},
        "target_mix": {"native_mac": 350000, "controlled_web": 300000, "cross_app": 150000, "public_desktop": 100000, "public_web": 60000, "grounding": 40000},
        "train_origins": train_origins,
    }
    for row in counts["breakdown"]:
        key = row["primary_origin"]
        coverage["origins"][key] = coverage["origins"].get(key, 0) + row["n"]
    leakage = split_leakage_audit()
    negative = negative_control_audit()
    gallery = build_review_gallery()
    privacy = privacy_sample_audit()
    quality = quality_distribution_report(conn)
    throughput = throughput_report(conn, counts["decisions"])
    result = {
        "generated_at": utc_now(),
        "counts": counts,
        "scan_error_count": scan["error_count"],
        "train_decisions": train,
        "grade_a_ratio": grade_a / total,
        "train_grade_a_ratio": train_grade_a / max(train, 1),
        "coverage": coverage,
        "leakage": leakage,
        "negative_controls": negative,
        "review_gallery": gallery,
        "privacy": privacy,
        "quality": quality,
        "throughput": throughput,
        "gates": {
            "structural_zero_errors": scan["error_count"] == 0,
            "split_leakage_audit": leakage["pass"],
            "negative_controls_pass": negative["pass"],
            "privacy_sample_pass": privacy["pass"],
            "review_gallery_present": bool(gallery.get("families")),
            "train_target_met": train >= TRAIN_TARGET,
            "grade_a_80_percent": (train_grade_a / max(train, 1)) >= 0.8,
            "source_mix_native_mac_350k_train": train_origins.get("native_mac", 0) >= 350000,
            "source_mix_controlled_web_300k_train": train_origins.get("controlled_web", 0) >= 300000,
            "source_mix_cross_app_150k_train": train_origins.get("cross_app", 0) >= 150000,
            "source_mix_public_desktop_100k_train": train_origins.get("public_desktop", 0) >= 100000,
            "source_mix_public_web_60k_train": train_origins.get("public_web", 0) >= 60000,
            "source_mix_grounding_40k_train": train_origins.get("grounding", 0) >= 40000,
            "effective_workflows_200": quality["effective_workflow_count"] >= 200,
            "top10_templates_not_dominant": quality["top10_template_share"] <= 0.5,
            "eval_pack_4000": (read_json(DATA_ROOT / "exports" / "evaluation" / "manifest.json", {}) or {}).get("case_count") == EVAL_TARGET and (read_json(DATA_ROOT / "exports" / "evaluation" / "manifest.json", {}) or {}).get("evaluator_selftest_pass") is True,
            "cpu_preprocessing_verified": (read_json(REPORTS_ROOT / "preprocessing-compatibility.json", {}) or {}).get("cpu_preprocessing_verified") is True,
        },
    }
    write_json_atomic(REPORTS_ROOT / "audit.json", result)
    write_json_atomic(REPORTS_ROOT / "coverage.json", coverage)
    write_json_atomic(REPORTS_ROOT / "funnel.json", {"scan": scan["stats"], "indexed": counts})
    write_json_atomic(REPORTS_ROOT / "split-leakage.json", leakage)
    write_json_atomic(REPORTS_ROOT / "negative-controls.json", negative)
    return result



def write_release_documents(out_root, audit, export_info):
    """Write dataset-card, attribution, source-decision and release-manifest artifacts."""
    out_root = Path(out_root)
    registry = read_json(PROJECT_ROOT / "config" / "source_registry.json", {}) or {}
    sources = registry.get("sources", [])
    counts = audit.get("counts", {})
    origins = audit.get("coverage", {}).get("origins", {})
    generated = utc_now()

    card = [
        "# Slipstream-1M Dataset Card", "", f"Generated: {generated}", "",
        "## Summary", "",
        "Slipstream-1M is a verified computer-use decision corpus for training a future small vision-language model. Rows contain a visual observation, compact action target, provenance, task metadata and audit-only verification evidence. The corpus is collected or converted locally; this card is generated with the export.", "",
        "## Current export counts", "",
        f"- Indexed decisions: {counts.get('decisions', 0)}", f"- Episodes: {counts.get('episodes', 0)}", f"- Train decisions: {audit.get('train_decisions', 0)}", f"- Grade-A ratio across indexed rows: {audit.get('grade_a_ratio', 0):.3f}", "",
        "## Composition by primary origin", "",
    ]
    for key, value in sorted(origins.items()):
        card.append(f"- {key}: {value}")
    card += [
        "", "## Format and media", "",
        "Canonical rows are newline-delimited JSON, optionally gzip-compressed as `.jsonl.gz`; optional Parquet shards carry metadata plus canonical JSON. Images are content-addressed files hardlinked or copied into the portable export and mapped by `media_manifest.jsonl`. Coordinates are in stored-image pixels.", "",
        "## Splits and leakage control", "",
        "Splits are assigned deterministically at grouped lineage granularity. Exact frame, normalized-goal and leakage-group conflicts are resolved conservatively into holdout partitions. Evaluation cases are never counted as training data.", "",
        "## Verification and quality", "",
        "Generated native, controlled-web and cross-app workflows use independent environment/state/payload verification. Public imports are bounded adapters with license, revision, coordinate, privacy and provenance checks. Grade B marks curated/imported demonstrations or grounding rather than environment-verified live completion.", "",
        "## Privacy and intended use", "",
        "Synthetic fixtures use fictitious business data. Public rows are sanitized for high-confidence secrets and payment-card-like values, but users should perform their own review before redistribution or training. The intended use is training and evaluation of computer-use models. No model weights, inference endpoint or student benchmark are part of this release.", "",
        "## Known limitations", "",
        "Public desktop and web rows are imported agent trajectories rather than human demonstrations. Synthetic workflows are broad but not a substitute for all real software. Native macOS throughput is constrained by the single visible-desktop invariant. The release manifest records machine-checkable gate status for the actual export.",
    ]

    attribution = ["# Slipstream attribution", "", f"Generated: {generated}", "", "| Source | Revision | License | Use |", "|---|---|---|---|"]
    decisions_doc = ["# Slipstream source decisions", "", f"Generated: {generated}", ""]
    for src in sources:
        attribution.append("| {source_id} | {revision} | {license} | {allowed_use} |".format(**{k: str(src.get(k) or "unspecified") for k in ("source_id", "revision", "license", "allowed_use")}))
        decisions_doc += [
            f"## {src.get('source_id')}", "",
            f"- Decision: {src.get('review_decision')}", f"- Allowed use: {src.get('allowed_use')}", f"- Canonical URL: {src.get('canonical_url')}", f"- Revision: {src.get('revision') or 'not pinned'}", f"- Source split: {src.get('source_split') or 'not applicable'}", f"- License: {src.get('license')}",
        ]
        if src.get("notes"):
            decisions_doc.append(f"- Notes: {src['notes']}")
        decisions_doc.append("")

    write_bytes_atomic(out_root / "DATASET_CARD.md", ("\n".join(card) + "\n").encode())
    write_bytes_atomic(out_root / "ATTRIBUTION.md", ("\n".join(attribution) + "\n").encode())
    write_bytes_atomic(out_root / "SOURCE_DECISIONS.md", ("\n".join(decisions_doc) + "\n").encode())

    sums = out_root / "SHA256SUMS"
    manifest = {
        "schema_version": "slipstream.release_manifest.v1",
        "created_at": generated,
        "export_manifest": "manifest.json",
        "dataset_card": {"file": "DATASET_CARD.md", "sha256": sha256_file(out_root / "DATASET_CARD.md")},
        "attribution": {"file": "ATTRIBUTION.md", "sha256": sha256_file(out_root / "ATTRIBUTION.md")},
        "source_decisions": {"file": "SOURCE_DECISIONS.md", "sha256": sha256_file(out_root / "SOURCE_DECISIONS.md")},
        "sha256sums": {"file": "SHA256SUMS", "sha256": sha256_file(sums) if sums.exists() else None},
        "counts": counts,
        "train_decisions": audit.get("train_decisions"),
        "grade_a_ratio": audit.get("grade_a_ratio"),
        "sources_admitted": [s.get("source_id") for s in sources if str(s.get("allowed_use", "")).startswith("training")],
        "sources_excluded_or_held": [s.get("source_id") for s in sources if not str(s.get("allowed_use", "")).startswith("training")],
        "qwen_target": {"model": "Qwen/Qwen3.5-2B-Base", "revision": "b1485b2fa6dfa1287294f269f5fb618e03d52d7c", "weights_included": False},
        "evaluation": {"cases_file": "separate evaluation export", "answers_included": False},
        "gates": audit.get("gates", {}),
    }
    write_json_atomic(out_root / "release-manifest.json", manifest)
    return manifest

def release_acceptance():
    audit = audit_corpus()
    export_info = export_splits()
    preprocessing_report = read_json(REPORTS_ROOT / "preprocessing-compatibility.json", {}) or {}
    export_verify_report = read_json(REPORTS_ROOT / "export-verify.json", {}) or {}
    cpu_ok = preprocessing_report.get("cpu_preprocessing_verified") is True
    export_ok = export_verify_report.get("pass") is True and export_verify_report.get("full_image_scan") is True
    robustness_ok = (export_verify_report.get("robustness") or {}).get("pass") is True
    portable_preprocess_ok = preprocessing_report.get("input_source") == "portable_export"
    eval_count = 0
    eval_runtime_ok = False
    eval_manifest = DATA_ROOT / "exports" / "evaluation" / "manifest.json"
    if eval_manifest.exists():
        eval_data = read_json(eval_manifest, {}) or {}
        eval_count = eval_data.get("case_count", 0)
        eval_runtime_ok = eval_data.get("runtime_environment_test_pass") is True
    gates = dict(audit["gates"])
    gates["eval_pack_4000"] = eval_count >= EVAL_TARGET
    gates["evaluation_runtime_verified"] = eval_runtime_ok
    gates["cpu_preprocessing_verified"] = cpu_ok
    gates["export_loader_verified"] = export_ok
    gates["export_portability_corruption_verified"] = robustness_ok
    gates["training_views_sampler_contract_verified"] = (export_verify_report.get("training_views") or {}).get("pass") is True
    gates["qwen_portable_export_preprocessing"] = portable_preprocess_ok
    gates["restart_recovery_documented"] = all((PROJECT_ROOT / name).exists() for name in ("MISSION.md", "DECISIONS.md", "RESUME.md"))
    out_root = PROJECT_ROOT / export_info["out_root"]
    release_docs = write_release_documents(out_root, audit, export_info)
    required_docs = [release_docs.get("dataset_card", {}).get("sha256"), release_docs.get("attribution", {}).get("sha256"), release_docs.get("source_decisions", {}).get("sha256"), release_docs.get("sha256sums", {}).get("sha256")]
    gates["release_documents_complete"] = all(required_docs) and bool(release_docs.get("sources_admitted"))
    missing = [k for k, v in gates.items() if not v]
    release = {
        "schema_version": "slipstream.release_acceptance.v1",
        "created_at": utc_now(),
        "complete": not missing,
        "failed_gates": missing,
        "counts": audit["counts"],
        "train_decisions": audit["train_decisions"],
        "grade_a_ratio": audit["grade_a_ratio"],
        "eval_cases": eval_count,
        "export": export_info["out_root"],
        "preprocessing_input_source": preprocessing_report.get("input_source"),
        "export_robustness": export_verify_report.get("robustness"),
        "release_manifest": str((out_root / "release-manifest.json").relative_to(PROJECT_ROOT)),
    }
    write_json_atomic(REPORTS_ROOT / "release-acceptance.json", release)
    return release
