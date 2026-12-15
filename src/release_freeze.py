import json
import os
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path

from loader import SlipstreamDataset, verify_export
from qwen_preprocess import run_cpu_preprocessing_check
from training_views import validate_training_views
from util import DATA_ROOT, PROJECT_ROOT, REPORTS_ROOT, read_json, sha256_file, utc_now, write_bytes_atomic, write_json_atomic
from pipeline import write_release_documents

RELEASES_ROOT = DATA_ROOT / "releases"
TARGETS = {"native_mac": 350000, "controlled_web": 300000, "cross_app": 150000, "public_desktop": 100000, "public_web": 60000, "grounding": 40000}


def hardlink_copy_tree(src, dst):
    src = Path(src); dst = Path(dst)
    if dst.exists():
        raise RuntimeError(f"freeze destination already exists: {dst}")
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in files:
            s = Path(root) / name; d = dst / rel / name
            try:
                os.link(s, d)
            except OSError:
                shutil.copy2(s, d)


def git_revision():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5).stdout.strip()
    except Exception:
        return "unknown"


def copy_small_reports(dst):
    dst.mkdir(parents=True, exist_ok=True)
    for path in REPORTS_ROOT.glob("*"):
        if path.is_file():
            try:
                os.link(path, dst / path.name)
            except OSError:
                shutil.copy2(path, dst / path.name)


def hash_file_entry(path, rel):
    return f"{sha256_file(path)}  {rel}"


def write_root_checksums(release_root):
    release_root = Path(release_root)
    lines = []
    training_sums = release_root / "training" / "SHA256SUMS"
    if training_sums.exists():
        for line in training_sums.read_text().splitlines():
            if line.strip():
                digest, rel = line.split(None, 1)
                lines.append(f"{digest}  training/{rel}")
    for path in sorted((release_root / "training").glob("*")):
        if path.is_file() and path.name != "SHA256SUMS":
            lines.append(hash_file_entry(path, f"training/{path.name}"))
    for base in ("evaluation", "reports", "provenance", "release"):
        root = release_root / base
        if root.exists():
            for path in sorted(p for p in root.rglob("*") if p.is_file()):
                rel = path.relative_to(release_root)
                lines.append(hash_file_entry(path, str(rel)))
    write_bytes_atomic(release_root / "SHA256SUMS", ("\n".join(lines) + "\n").encode())


def freeze_release(release_id=None, export_root=None, evaluation_root=None):
    export_root = Path(export_root or DATA_ROOT / "exports" / "current")
    evaluation_root = Path(evaluation_root or DATA_ROOT / "exports" / "evaluation")
    if not (export_root / "manifest.json").exists():
        raise RuntimeError("missing export manifest; run export before freezing")
    release_id = release_id or "slipstream-" + utc_now().replace(":", "").replace("+00:00", "Z").replace("-", "").replace("T", "-")[:15]
    root = RELEASES_ROOT / release_id
    if root.exists():
        raise RuntimeError(f"release already exists: {release_id}")
    root.parent.mkdir(parents=True, exist_ok=True)
    hardlink_copy_tree(export_root, root / "training")
    if (evaluation_root / "manifest.json").exists():
        hardlink_copy_tree(evaluation_root, root / "evaluation")
    copy_small_reports(root / "reports")
    provenance = root / "provenance"
    provenance.mkdir(parents=True, exist_ok=True)
    for rel in ("README.md", "MISSION.md", "DECISIONS.md", "RESUME.md", "SOURCES.md", "ATTRIBUTION.md", "config/source_registry.json"):
        src = PROJECT_ROOT / rel
        if src.exists():
            dst = provenance / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
    audit = read_json(REPORTS_ROOT / "audit.json", {}) or {}
    write_release_documents(root / "training", audit, {"out_root": "training"})
    manifest = {
        "schema_version": "slipstream.frozen_release.v1",
        "release_id": release_id,
        "created_at": utc_now(),
        "code_revision": git_revision(),
        "training_root": "training",
        "evaluation_root": "evaluation",
        "training_sha256sums": sha256_file(root / "training" / "SHA256SUMS"),
        "evaluation_manifest": sha256_file(root / "evaluation" / "manifest.json") if (root / "evaluation" / "manifest.json").exists() else None,
        "mutable_builder_state_included": False,
        "qwen_target": {"model": "Qwen/Qwen3.5-2B-Base", "revision": "b1485b2fa6dfa1287294f269f5fb618e03d52d7c", "weights_included": False},
    }
    write_json_atomic(root / "release" / "manifest.json", manifest)
    # Checksums are written after the manifest so release/manifest.json itself
    # is covered; SHA256SUMS excludes only itself.
    write_root_checksums(root)
    return {"release_id": release_id, "root": str(root), "manifest": str(root / "release" / "manifest.json")}


def semantic_template(family):
    for prefix in ("controlled_web_", "native_"):
        if family.startswith(prefix):
            return family[len(prefix):]
    return family


def audit_frozen_training(root):
    root = Path(root)
    ds = SlipstreamDataset(root)
    result = {"rows": {}, "train": {}, "errors": []}
    decision_ids = set(); dedup_keys = set(); episodes = set(); frames = set()
    train_dedup_keys = set(); train_episodes = set(); train_frames = set()
    frame_splits = {}; goal_splits = {}
    for split in ds.manifest.get("splits", {}):
        rows = 0; grades = Counter(); origins = Counter(); templates = Counter(); families = Counter()
        for rec in ds.iter_decisions(split):
            rows += 1
            did = rec.get("decision_id")
            if did in decision_ids:
                result["errors"].append(f"duplicate_decision_id:{did}")
            decision_ids.add(did)
            key = (rec.get("dedup") or {}).get("key")
            if key:
                if key in dedup_keys:
                    result["errors"].append(f"duplicate_dedup_key:{key}")
                dedup_keys.add(key)
            episodes.add(rec.get("episode_id"))
            if split == "train":
                train_episodes.add(rec.get("episode_id"))
                if key:
                    train_dedup_keys.add(key)
            obs = rec.get("input", {}).get("observation", {})
            frame = obs.get("image_sha256")
            if frame:
                frames.add(frame)
                if split == "train":
                    train_frames.add(frame)
                frame_splits[frame] = frame_splits.get(frame, 0) | {"train": 1, "dev": 2, "eval": 4}.get(split, 8)
            goal = " ".join(str(rec.get("input", {}).get("goal", "")).lower().split())
            if goal:
                goal_splits[goal] = goal_splits.get(goal, 0) | {"train": 1, "dev": 2, "eval": 4}.get(split, 8)
            grade = (rec.get("audit_only") or {}).get("grade") or "unknown"
            origin = (rec.get("provenance") or {}).get("primary_origin") or "unknown"
            family = (rec.get("task") or {}).get("family") or "unknown"
            grades[grade] += 1; origins[origin] += 1; families[family] += 1; templates[semantic_template(family)] += 1
        result["rows"][split] = {"rows": rows, "grades": dict(grades), "origins": dict(origins), "families": dict(families), "templates": templates}
    train = result["rows"].get("train", {"rows": 0, "grades": {}, "origins": {}, "templates": Counter()})
    total_train = train["rows"]
    grade_a = train["grades"].get("A", 0)
    positive = sum(train["grades"].get(g, 0) for g in ("A", "B"))
    templates = train["templates"]
    shares = [n / max(total_train, 1) for n in templates.values()]
    effective = round(1.0 / sum(x * x for x in shares), 2) if shares else 0
    top10 = templates.most_common(10)
    cross_frame = sum(1 for mask in frame_splits.values() if mask & 1 and mask & 6)
    cross_goal = sum(1 for mask in goal_splits.values() if mask & 1 and mask & 6)
    result["train"] = {
        "decisions": total_train,
        "distinct_dedup_keys": len(train_dedup_keys),
        "grade_a": grade_a,
        "grade_a_ratio_positive": round(grade_a / max(positive, 1), 6),
        "episodes": len(train_episodes),
        "frames": len(train_frames),
        "origins": train["origins"],
        "effective_workflow_count": effective,
        "top10_template_share": round(sum(n for _t, n in top10) / max(total_train, 1), 6),
        "top_templates": top10,
    }
    result["leakage"] = {"frame_hashes_in_train_and_holdout": cross_frame, "normalized_goals_in_train_and_holdout": cross_goal}
    return result


def validate_frozen_release(root, full=True):
    root = Path(root)
    started = time.time()
    training = root / "training"
    evaluation = root / "evaluation"
    manifest = read_json(root / "release" / "manifest.json", {}) or {}
    errors = []
    verify = verify_export(training, full=full)
    verify["training_views"] = validate_training_views(training)
    frozen_audit = audit_frozen_training(training)
    preprocess = run_cpu_preprocessing_check(sample_count=6, batch_size=2, export_root=training, write_report=False)
    eval_manifest = read_json(evaluation / "manifest.json", {}) or {}
    eval_selftest = read_json(evaluation / "evaluator-selftest.json", {}) or {}
    train = frozen_audit["train"]
    origins = train["origins"]
    gates = {
        "frozen_release_manifest_present": manifest.get("schema_version") == "slipstream.frozen_release.v1",
        "train_1m_distinct": train["decisions"] >= 1000000 and train["distinct_dedup_keys"] >= 1000000 and not frozen_audit["errors"],
        "grade_a_80_percent": train["grade_a_ratio_positive"] >= 0.8,
        "source_mix_native_350k": origins.get("native_mac", 0) >= TARGETS["native_mac"],
        "source_mix_controlled_web_300k": origins.get("controlled_web", 0) >= TARGETS["controlled_web"],
        "source_mix_cross_app_150k": origins.get("cross_app", 0) >= TARGETS["cross_app"],
        "source_mix_public_desktop_100k": origins.get("public_desktop", 0) >= TARGETS["public_desktop"],
        "source_mix_public_web_60k": origins.get("public_web", 0) >= TARGETS["public_web"],
        "source_mix_grounding_40k": origins.get("grounding", 0) >= TARGETS["grounding"],
        "effective_workflows_200": train["effective_workflow_count"] >= 200,
        "top10_templates_not_dominant": train["top10_template_share"] <= 0.5,
        "no_train_holdout_frame_overlap": frozen_audit["leakage"]["frame_hashes_in_train_and_holdout"] == 0,
        "no_train_holdout_goal_overlap": frozen_audit["leakage"]["normalized_goals_in_train_and_holdout"] == 0,
        "export_loader_full_verified": verify.get("pass") is True and verify.get("full_image_scan") is True,
        "training_views_verified": (verify.get("training_views") or {}).get("pass") is True,
        "portability_corruption_verified": (verify.get("robustness") or {}).get("pass") is True,
        "qwen_cpu_preprocessing_verified": preprocess.get("cpu_preprocessing_verified") is True and preprocess.get("input_source") == "portable_export",
        "eval_pack_4000": eval_manifest.get("case_count") == 4000,
        "evaluator_selftest_proof_present": eval_manifest.get("evaluator_selftest_pass") is True and eval_selftest.get("pass") is True,
        "evaluation_runtime_proof_present": eval_manifest.get("runtime_environment_test_pass") is True,
    }
    if not training.exists(): errors.append("missing training root")
    if not evaluation.exists(): errors.append("missing evaluation root")
    errors.extend(frozen_audit.get("errors", [])[:20])
    failed = [k for k, v in gates.items() if not v]
    result = {
        "schema_version": "slipstream.frozen_acceptance.v1",
        "created_at": utc_now(),
        "root": str(root),
        "complete": not failed and not errors,
        "failed_gates": failed,
        "errors": errors,
        "frozen_audit": frozen_audit,
        "export_verify": {"pass": verify.get("pass"), "rows": verify.get("rows"), "images_checked": verify.get("images_checked"), "errors": verify.get("errors", [])[:20], "robustness": verify.get("robustness")},
        "qwen_preprocess": {"cpu_preprocessing_verified": preprocess.get("cpu_preprocessing_verified"), "input_source": preprocess.get("input_source"), "checks": preprocess.get("checks")},
        "elapsed_seconds": round(time.time() - started, 3),
    }
    write_json_atomic(root / "release" / "acceptance.json", result)
    return result
