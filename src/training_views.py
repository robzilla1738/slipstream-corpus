import gzip
import json
from collections import defaultdict
from pathlib import Path

from action_contract import serialize_action
from util import read_jsonl, sha256_bytes, write_bytes_atomic, write_json_atomic, utc_now

VIEW_NAMES = ("vision", "hybrid", "structured", "recovery", "sequences")


def compact_controls(obs):
    out = []
    for c in obs.get("controls", []) or []:
        out.append({k: c.get(k) for k in ("ref", "role", "label", "value", "box", "disabled") if c.get(k) is not None})
    return out


def base_view_row(rec):
    obs = rec["input"]["observation"]
    return {
        "schema_version": "slipstream.sft_row.v1",
        "decision_id": rec["decision_id"],
        "episode_id": rec["episode_id"],
        "step": rec["step"],
        "goal": rec["input"]["goal"],
        "recent": rec["input"].get("recent", []),
        "image": obs.get("image"),
        "image_sha256": obs.get("image_sha256"),
        "size_px": obs.get("size_px"),
        "action": serialize_action(rec["target"]),
        "action_contract": "slipstream.action.v1",
    }


def is_recovery(rec):
    coverage = rec.get("task", {}).get("coverage") or {}
    correction = coverage.get("correction_type") or ""
    workflow = rec.get("task", {}).get("workflow") or ""
    family = rec.get("task", {}).get("family") or ""
    return bool((correction and correction != "none") or "recovery" in workflow or "recovery" in family or "correction" in workflow)


def sequence_rows(records, max_len=4):
    by_episode = defaultdict(list)
    for rec in records:
        by_episode[rec["episode_id"]].append(rec)
    out = []
    for episode_id in sorted(by_episode):
        rows = sorted(by_episode[episode_id], key=lambda x: x["step"])
        for start in range(0, len(rows), max_len):
            chunk = rows[start:start + max_len]
            if len(chunk) < 2:
                continue
            first = chunk[0]["input"]["observation"]
            out.append({
                "schema_version": "slipstream.sequence_row.v1",
                "sequence_id": f"{episode_id}-seq{start // max_len + 1:03d}",
                "episode_id": episode_id,
                "decision_ids": [x["decision_id"] for x in chunk],
                "goal": chunk[0]["input"]["goal"],
                "image": first.get("image"),
                "image_sha256": first.get("image_sha256"),
                "actions": [serialize_action(x["target"]) for x in chunk],
                "interruption_boundary": "after_last_action_reobserve",
                "action_contract": "slipstream.action.v1",
            })
    return out


def rows_for_view(records, view):
    if view in ("vision", "hybrid"):
        rows = []
        for rec in records:
            row = base_view_row(rec)
            if view == "hybrid":
                row["controls"] = compact_controls(rec["input"]["observation"])
            rows.append(row)
        return rows
    if view == "structured":
        rows = []
        for rec in records:
            controls = compact_controls(rec["input"]["observation"])
            if not controls:
                continue
            row = base_view_row(rec)
            row.pop("image", None); row.pop("image_sha256", None); row.pop("size_px", None)
            row["controls"] = controls
            rows.append(row)
        return rows
    if view == "recovery":
        rows = []
        for rec in records:
            if not is_recovery(rec):
                continue
            row = base_view_row(rec)
            row["controls"] = compact_controls(rec["input"]["observation"])
            row["recovery_context"] = {"workflow": rec.get("task", {}).get("workflow"), "correction_type": (rec.get("task", {}).get("coverage") or {}).get("correction_type")}
            rows.append(row)
        return rows
    if view == "sequences":
        return sequence_rows(records)
    raise ValueError(view)


def gz_bytes(rows):
    raw = "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    return gzip.compress(raw, compresslevel=6, mtime=0)


def write_training_view_shards(out_root, split, canonical_shard_name, records):
    out_root = Path(out_root)
    stem = canonical_shard_name.replace(".jsonl.gz", "").replace(".jsonl", "")
    written = []
    for view in VIEW_NAMES:
        rows = rows_for_view(records, view)
        if not rows:
            continue
        rel = Path("sft") / view / split / f"{stem}.jsonl.gz"
        data = gz_bytes(rows)
        write_bytes_atomic(out_root / rel, data)
        meta = {"view": view, "split": split, "file": str(rel), "rows": len(rows), "sha256": sha256_bytes(data), "canonical_shard": canonical_shard_name}
        write_json_atomic(out_root / (str(rel) + ".meta.json"), meta)
        written.append(meta)
    return written


def ensure_view_exports(out_root, export_shards):
    """Backfill view shards for immutable canonical shards that predate views."""
    out_root = Path(out_root)
    written = []
    for shard in export_shards:
        split = shard["split"]; canonical = shard["shard_file"]
        stem = canonical.replace(".jsonl.gz", "").replace(".jsonl", "")
        expected = out_root / "sft" / "vision" / split / f"{stem}.jsonl.gz"
        if expected.exists():
            continue
        records = list(read_jsonl(out_root / canonical))
        written.extend(write_training_view_shards(out_root, split, canonical.split("/", 1)[-1], records))
    return written


def collect_view_shard_records(out_root):
    out_root = Path(out_root)
    records = []
    for path in sorted((out_root / "sft").glob("*/*/*.jsonl.gz.meta.json")):
        try:
            records.append(json.loads(path.read_text()))
        except Exception:
            continue
    return records


def write_view_manifest(out_root, shard_records, curriculum_counts=None):
    out_root = Path(out_root)
    views = {}
    for rec in shard_records:
        views.setdefault(rec["view"], {"rows": 0, "shards": []})
        views[rec["view"]]["rows"] += rec["rows"]
        views[rec["view"]]["shards"].append({k: rec[k] for k in ("file", "rows", "sha256", "split", "canonical_shard")})
    for name in VIEW_NAMES:
        views.setdefault(name, {"rows": 0, "shards": []})
    manifest = {
        "schema_version": "slipstream.training_views_manifest.v1",
        "created_at": utc_now(),
        "views": views,
        "preferences": {"rows": 0, "shards": [], "reason": "no verified matched chosen/rejected preference pairs are currently eligible; none are fabricated"},
        "default_sampler": "deduplicate canonical decision_id across views before sampling",
    }
    write_json_atomic(out_root / "views-manifest.json", manifest)
    curriculum = {
        "schema_version": "slipstream.curriculum_manifest.v1",
        "created_at": utc_now(),
        "pools": [
            {"name": "target_selection_and_format", "views": ["vision", "hybrid"], "sampling_weight": 0.25, "rationale": "teach target selection and compact action syntax first"},
            {"name": "short_tasks_and_shortcuts", "views": ["structured", "hybrid"], "sampling_weight": 0.25, "rationale": "use structure-only fast paths and equivalent short workflows"},
            {"name": "multi_step_and_safe_batches", "views": ["sequences", "hybrid"], "sampling_weight": 0.25, "rationale": "extend to multi-step work with explicit re-observation boundaries"},
            {"name": "recovery_and_cross_app", "views": ["recovery", "hybrid"], "sampling_weight": 0.25, "rationale": "teach correction, changed state and difficult handoffs"},
        ],
        "counts": curriculum_counts or {},
        "overlap_policy": "canonical decision_id is never oversampled merely because it appears in several views",
    }
    write_json_atomic(out_root / "curriculum-manifest.json", curriculum)
    return manifest
