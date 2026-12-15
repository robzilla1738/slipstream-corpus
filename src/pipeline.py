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
        episode_errors_by_step = defaultdict(list)
        steps = [r.get("step") for r in decisions]
        if steps != list(range(1, len(decisions) + 1)):
            for r in decisions:
                episode_errors_by_step[r.get("step")].append("episode:nonmonotonic_or_gapped_steps")
        for prev, nxt in zip(decisions, decisions[1:]):
            expected_post = nxt.get("input", {}).get("observation", {}).get("frame_id")
            if prev.get("audit_only", {}).get("grade") == "A" and prev.get("audit_only", {}).get("post_frame") != expected_post:
                episode_errors_by_step[prev.get("step")].append("episode:post_frame_link_mismatch")
        for rec in decisions:
            stats["records"] += 1
            errs = validate_decision_record(rec)
            errs.extend(episode_errors_by_step.get(rec.get("step"), []))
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


def split_leakage_audit():
    group_splits = defaultdict(set)
    goal_splits = defaultdict(set)
    frame_splits = defaultdict(set)
    target_reuse = Counter()
    total = 0
    for epdir in iter_episode_dirs() or []:
        _summary, decisions = load_episode(epdir)
        for rec in decisions:
            group = rec.get("task", {}).get("leakage_group") or rec.get("task", {}).get("split_group") or rec.get("episode_id")
            split = split_for_group(rec.get("task", {}).get("split_group", rec.get("episode_id", "unknown")))
            group_splits[group].add(split)
            goal = " ".join(str(rec.get("input", {}).get("goal", "")).lower().split())
            if goal:
                goal_splits[goal].add(split)
            frame_splits[rec.get("input", {}).get("observation", {}).get("image_sha256")].add(split)
            target_reuse[stable_hash(rec.get("target"))] += 1
            total += 1
    cross_groups = sorted(g for g, s in group_splits.items() if len(s) > 1)
    cross_goals = sorted(g for g, s in goal_splits.items() if len(s) > 1)
    cross_frames = sorted(g for g, s in frame_splits.items() if g and len(s) > 1)
    repeated_target_rows = sum(n for n in target_reuse.values() if n > 1)
    return {
        "groups_checked": len(group_splits),
        "cross_split_leakage_groups": len(cross_groups),
        "cross_split_exact_goals": len(cross_goals),
        "cross_split_exact_frames": len(cross_frames),
        "repeated_target_rows": repeated_target_rows,
        "examples": {"groups": cross_groups[:10], "goals": cross_goals[:10], "frames": cross_frames[:10]},
        "pass": not cross_groups and not cross_frames,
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


def quality_distribution_report():
    ops = Counter(); families = Counter(); origins = Counter(); grades = Counter(); episodes = Counter(); target_sizes = Counter()
    total = 0
    for epdir in iter_episode_dirs() or []:
        _summary, decisions = load_episode(epdir)
        if decisions:
            episodes[decisions[0].get("task", {}).get("family", "unknown")] += 1
        for rec in decisions:
            total += 1
            target = rec.get("target", {})
            ops[target.get("op", "missing")] += 1
            family = rec.get("task", {}).get("family", "unknown")
            families[family] += 1
            origins[rec.get("provenance", {}).get("primary_origin", "unknown")] += 1
            grades[rec.get("audit_only", {}).get("grade", "unknown")] += 1
            box = target.get("box") or (rec.get("input", {}).get("observation", {}).get("controls") or [{}])[0].get("box") if target.get("ref") else target.get("box")
            if box and len(box) == 4:
                w = max(0, box[2] - box[0]); h = max(0, box[3] - box[1])
                target_sizes["tiny_lt_20px" if min(w, h) < 20 else "small_20_49px" if min(w, h) < 50 else "medium_50_149px" if min(w, h) < 150 else "large_150px_plus"] += 1
    top = families.most_common(10)
    lines = ["# Slipstream quality distribution", "", f"Generated: {utc_now()}", "", f"Canonical decisions scanned: {total}", "", "## Top families/templates", ""]
    for name, count in top:
        lines.append(f"- {name}: {count} decisions ({count / max(total, 1):.1%}), {episodes[name]} episodes")
    lines += ["", "## Action operations", ""]
    for name, count in ops.most_common():
        lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
    lines += ["", "## Target size buckets", ""]
    for name, count in target_sizes.most_common():
        lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
    lines += ["", "## Grades", ""]
    for name, count in grades.most_common():
        lines.append(f"- {name}: {count} ({count / max(total, 1):.1%})")
    lines += ["", "Automatic distribution report only; visual review evidence is in review-gallery.html. No human review is claimed."]
    write_bytes_atomic(REPORTS_ROOT / "quality.md", ("\n".join(lines) + "\n").encode("utf-8"))
    return {"operations": dict(ops), "families": dict(families), "target_sizes": dict(target_sizes), "top_templates": top, "effective_episode_count": sum(episodes.values())}


def throughput_report(conn, total_decisions):
    import datetime
    rows = conn.execute("SELECT job_type,created_at,completed_at,counts_json FROM jobs WHERE status='complete' AND job_type IN ('collect_web','collect_web_form','collect_web_grid','collect_native_textedit','ingest_webchain') ORDER BY completed_at").fetchall()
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
    media_manifest = {}
    media_root = out_root / "media"
    for rows in rows_by_split.values():
        for item in rows:
            image = item["canonical"].get("input", {}).get("observation", {}).get("image")
            if not image or image in media_manifest:
                continue
            src = PROJECT_ROOT / image
            if not src.exists():
                continue
            rel_media = Path("media") / src.parent.name / src.name
            dst = out_root / rel_media
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                try:
                    import os
                    os.link(src, dst)
                except OSError:
                    shutil.copy2(src, dst)
            media_manifest[image] = {"file": str(rel_media), "sha256": sha256_file(dst)}
    write_json_atomic(out_root / "media_manifest.json", {"schema_version": "slipstream.media_manifest.v1", "created_at": utc_now(), "media": media_manifest, "count": len(media_manifest)})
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
    leakage = split_leakage_audit()
    negative = negative_control_audit()
    gallery = build_review_gallery()
    privacy = privacy_sample_audit()
    quality = quality_distribution_report()
    throughput = throughput_report(conn, counts["decisions"])
    result = {
        "generated_at": utc_now(),
        "counts": counts,
        "scan_error_count": scan["error_count"],
        "train_decisions": train,
        "grade_a_ratio": grade_a / total,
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
            "grade_a_80_percent": (grade_a / total) >= 0.8,
            "eval_pack_4000": False,
            "cpu_preprocessing_verified": False,
        },
    }
    write_json_atomic(REPORTS_ROOT / "audit.json", result)
    write_json_atomic(REPORTS_ROOT / "coverage.json", coverage)
    write_json_atomic(REPORTS_ROOT / "funnel.json", {"scan": scan["stats"], "indexed": counts})
    write_json_atomic(REPORTS_ROOT / "split-leakage.json", leakage)
    write_json_atomic(REPORTS_ROOT / "negative-controls.json", negative)
    return result


def release_acceptance():
    audit = audit_corpus()
    export_info = export_splits()
    preprocessing_report = read_json(REPORTS_ROOT / "preprocessing-compatibility.json", {}) or {}
    export_verify_report = read_json(REPORTS_ROOT / "export-verify.json", {}) or {}
    cpu_ok = preprocessing_report.get("cpu_preprocessing_verified") is True
    export_ok = export_verify_report.get("pass") is True and export_verify_report.get("full_image_scan") is True
    eval_count = 0
    eval_manifest = DATA_ROOT / "exports" / "evaluation" / "manifest.json"
    if eval_manifest.exists():
        eval_count = (read_json(eval_manifest, {}) or {}).get("case_count", 0)
    gates = dict(audit["gates"])
    gates["eval_pack_4000"] = eval_count >= EVAL_TARGET
    gates["cpu_preprocessing_verified"] = cpu_ok
    gates["export_loader_verified"] = export_ok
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
