import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path

from ledger import connect, log_event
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


def split_for_group(group: str) -> str:
    bucket = int(stable_hash({"split_group": group, "policy": "grouped-v1"})[:8], 16) % 100
    if bucket < 5:
        return "eval"
    if bucket < 15:
        return "dev"
    return "train"


def scan_and_index(conn=None):
    conn = conn or connect()
    stats = Counter()
    errors = []
    seen_ids = set()
    seen_dedup = set()
    rows = []
    for epdir in iter_episode_dirs() or []:
        summary, decisions = load_episode(epdir)
        ep_pass = summary.get("final_verdict") in ("pass", "curated")
        for rec in decisions:
            stats["records"] += 1
            errs = validate_decision_record(rec)
            if rec.get("decision_id") in seen_ids:
                errs.append("duplicate:decision_id")
            if rec.get("dedup", {}).get("key") in seen_dedup:
                errs.append("duplicate:dedup_key")
            seen_ids.add(rec.get("decision_id"))
            seen_dedup.add(rec.get("dedup", {}).get("key"))
            if not ep_pass:
                errs.append("episode:not_pass")
            if errs:
                stats["invalid"] += 1
                errors.append({"decision_id": rec.get("decision_id"), "errors": errs, "path": str(epdir.relative_to(PROJECT_ROOT))})
                continue
            grade = rec["audit_only"].get("grade", "C")
            split = split_for_group(rec["task"].get("split_group", rec.get("episode_id", "unknown")))
            row = {
                "decision_id": rec["decision_id"],
                "episode_id": rec["episode_id"],
                "split": split,
                "grade": grade,
                "family": rec["task"].get("family"),
                "primary_origin": rec["provenance"].get("primary_origin"),
                "dedup_hash": rec["dedup"]["key"],
                "frame_hash": rec["input"]["observation"].get("image_sha256"),
                "target_hash": stable_hash(rec["target"]),
                "path": str((epdir / "decisions.jsonl").relative_to(PROJECT_ROOT)),
                "export_eligible": 1 if grade in ("A", "B") else 0,
            }
            rows.append(row)
            stats["valid"] += 1
            stats[f"split:{split}"] += 1
            stats[f"grade:{grade}"] += 1
            stats[f"origin:{row['primary_origin']}"] += 1
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM decisions_index")
        for row in rows:
            conn.execute(
                """INSERT INTO decisions_index(decision_id,episode_id,split,grade,family,primary_origin,dedup_hash,frame_hash,target_hash,path,export_eligible,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["decision_id"], row["episode_id"], row["split"], row["grade"], row["family"], row["primary_origin"],
                    row["dedup_hash"], row["frame_hash"], row["target_hash"], row["path"], row["export_eligible"], utc_now(),
                ),
            )
        log_event(conn, "scan_indexed", {"stats": dict(stats), "error_count": len(errors)})
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    report = {"generated_at": utc_now(), "stats": dict(stats), "errors": errors[:200], "error_count": len(errors)}
    write_json_atomic(REPORTS_ROOT / "scan.json", report)
    return report


def decision_index_counts(conn=None):
    conn = conn or connect()
    rows = conn.execute("SELECT split,grade,primary_origin,COUNT(*) n FROM decisions_index GROUP BY split,grade,primary_origin").fetchall()
    total = conn.execute("SELECT COUNT(*) n FROM decisions_index").fetchone()["n"]
    episodes = conn.execute("SELECT COUNT(DISTINCT episode_id) n FROM decisions_index").fetchone()["n"]
    frames = conn.execute("SELECT COUNT(DISTINCT frame_hash) n FROM decisions_index").fetchone()["n"]
    families = conn.execute("SELECT COUNT(DISTINCT family) n FROM decisions_index").fetchone()["n"]
    return {
        "decisions": total,
        "episodes": episodes,
        "unique_frames": frames,
        "families": families,
        "breakdown": [dict(r) for r in rows],
    }


def export_splits(out_root=None, shard_rows=5000):
    conn = connect()
    scan = scan_and_index(conn)
    out_root = Path(out_root or DATA_ROOT / "exports" / "current")
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    rows_by_split = defaultdict(list)
    # Reload canonical rows once and group by indexed decision id.
    indexed = {r["decision_id"]: dict(r) for r in conn.execute("SELECT * FROM decisions_index WHERE export_eligible=1")}
    for epdir in iter_episode_dirs() or []:
        _summary, decisions = load_episode(epdir)
        for rec in decisions:
            meta = indexed.get(rec["decision_id"])
            if meta:
                rows_by_split[meta["split"]].append({"canonical": rec, "decision_id": rec["decision_id"], "split": meta["split"], "grade": meta["grade"], "family": meta["family"], "primary_origin": meta["primary_origin"]})
    manifest = {"schema_version": "slipstream.export_manifest.v1", "created_at": utc_now(), "splits": {}, "format": "jsonl+optional-parquet", "scan_error_count": scan["error_count"]}
    for split, rows in sorted(rows_by_split.items()):
        rows.sort(key=lambda r: r["decision_id"])
        split_dir = out_root / split
        split_dir.mkdir(parents=True, exist_ok=True)
        shards = []
        for shard_idx in range(0, len(rows), shard_rows):
            part = rows[shard_idx:shard_idx + shard_rows]
            shard_name = f"{split}-{shard_idx//shard_rows:05d}.jsonl"
            data = "".join(json.dumps(x["canonical"], sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for x in part).encode("utf-8")
            write_bytes_atomic(split_dir / shard_name, data)
            shard_rec = {"file": str((split_dir / shard_name).relative_to(out_root)), "rows": len(part), "sha256": sha256_bytes(data), "format": "jsonl"}
            try:
                import pyarrow as pa
                import pyarrow.parquet as pq
                table = pa.table({
                    "decision_id": [x["decision_id"] for x in part],
                    "episode_id": [x["canonical"]["episode_id"] for x in part],
                    "split": [x["split"] for x in part],
                    "grade": [x["grade"] for x in part],
                    "family": [x["family"] for x in part],
                    "primary_origin": [x["primary_origin"] for x in part],
                    "step": [x["canonical"]["step"] for x in part],
                    "canonical_json": [json.dumps(x["canonical"], sort_keys=True, separators=(",", ":"), ensure_ascii=False) for x in part],
                })
                parquet_name = shard_name.replace(".jsonl", ".parquet")
                pq.write_table(table, split_dir / parquet_name, compression="zstd")
                shard_rec["parquet_file"] = str((split_dir / parquet_name).relative_to(out_root))
                shard_rec["parquet_sha256"] = sha256_file(split_dir / parquet_name)
            except Exception as exc:
                shard_rec["parquet_error"] = str(exc)
            shards.append(shard_rec)
        manifest["splits"][split] = {"rows": len(rows), "shards": shards}
    write_json_atomic(out_root / "manifest.json", manifest)
    sums = []
    for path in sorted(out_root.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS":
            sums.append(f"{sha256_file(path)}  {path.relative_to(out_root)}")
    write_bytes_atomic(out_root / "SHA256SUMS", ("\n".join(sums) + "\n").encode("utf-8"))
    return {"out_root": str(out_root.relative_to(PROJECT_ROOT)), "manifest": manifest}


def audit_corpus():
    conn = connect()
    scan = scan_and_index(conn)
    counts = decision_index_counts(conn)
    grade_a = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE grade='A'").fetchone()["n"]
    train = conn.execute("SELECT COUNT(*) n FROM decisions_index WHERE split='train'").fetchone()["n"]
    total = counts["decisions"] or 1
    coverage = {
        "families": counts["families"],
        "origins": {},
        "target_mix": {"native_mac": 350000, "controlled_web": 300000, "cross_app": 150000, "public_desktop": 100000, "public_web": 60000, "grounding": 40000},
    }
    for row in counts["breakdown"]:
        key = row["primary_origin"]
        coverage["origins"][key] = coverage["origins"].get(key, 0) + row["n"]
    result = {
        "generated_at": utc_now(),
        "counts": counts,
        "scan_error_count": scan["error_count"],
        "train_decisions": train,
        "grade_a_ratio": grade_a / total,
        "coverage": coverage,
        "gates": {
            "structural_zero_errors": scan["error_count"] == 0,
            "train_target_met": train >= TRAIN_TARGET,
            "grade_a_80_percent": (grade_a / total) >= 0.8,
            "eval_pack_4000": False,
            "cpu_preprocessing_verified": False,
        },
    }
    write_json_atomic(REPORTS_ROOT / "audit.json", result)
    write_json_atomic(REPORTS_ROOT / "coverage.json", coverage)
    write_json_atomic(REPORTS_ROOT / "funnel.json", {"scan": scan["stats"], "indexed": counts})
    return result


def release_acceptance():
    audit = audit_corpus()
    export_info = export_splits()
    preprocessing_report = read_json(REPORTS_ROOT / "preprocessing-compatibility.json", {}) or {}
    cpu_ok = preprocessing_report.get("cpu_preprocessing_verified") is True
    eval_count = 0
    eval_manifest = DATA_ROOT / "exports" / "evaluation" / "manifest.json"
    if eval_manifest.exists():
        eval_count = (read_json(eval_manifest, {}) or {}).get("case_count", 0)
    gates = dict(audit["gates"])
    gates["eval_pack_4000"] = eval_count >= EVAL_TARGET
    gates["cpu_preprocessing_verified"] = cpu_ok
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
    }
    write_json_atomic(REPORTS_ROOT / "release-acceptance.json", release)
    return release
