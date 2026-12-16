import gzip
import json
from collections import defaultdict
from pathlib import Path

from action_contract import serialize_action
from util import read_jsonl, sha256_bytes, write_bytes_atomic, write_json_atomic, utc_now

VIEW_NAMES = ("vision", "hybrid", "structured", "recovery", "sequences", "line_dsl")


def compact_controls(obs):
    try:
        from setmarks import normalize_control_boxes
        controls = normalize_control_boxes(obs)
    except Exception:
        controls = obs.get("controls", []) or []
    out = []
    for c in controls:
        out.append({k: c.get(k) for k in ("ref", "role", "label", "value", "box", "disabled", "enabled", "focused", "selected", "collapsed", "parent") if c.get(k) is not None})
    return out


def _public_action_or_value(value):
    from action_contract import public_action
    if isinstance(value, dict):
        if "op" in value:
            return public_action(value)
        return {k: _public_action_or_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_public_action_or_value(v) for v in value]
    return value


def base_view_row(rec):
    obs = rec["input"]["observation"]
    return {
        "schema_version": "slipstream.sft_row.v1",
        "decision_id": rec["decision_id"],
        "episode_id": rec["episode_id"],
        "step": rec["step"],
        "goal": rec["input"]["goal"],
        "recent": _public_action_or_value(rec["input"].get("recent", [])),
        "execution_feedback": _public_action_or_value(rec["input"].get("execution_feedback")),
        "held_modifiers": obs.get("held_modifiers", []),
        "frame_state": obs.get("frame_state", "unknown"),
        "cursor": obs.get("cursor"),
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
            # Split at any point requiring a fresh observation: a sequence may
            # only contain actions whose refs are already present in the first
            # frame's controls, and must never contain re-observation or
            # recovery steps whose correct action depends on unseen state.
            first_ctrls = chunk[0]["input"]["observation"].get("controls") or []
            first_refs = {c.get("ref") for c in first_ctrls}
            valid = True
            for x in chunk[1:]:
                tgt = x.get("target", {})
                if tgt.get("op") in ("observe", "wait_for", "clarify"):
                    valid = False
                    break
                ref = tgt.get("ref")
                if ref and ref not in first_refs:
                    valid = False
                    break
                for child in tgt.get("actions") or []:
                    if child.get("op") in ("observe", "wait_for", "clarify"):
                        valid = False
                        break
                if not valid:
                    break
            if not valid:
                continue
            first = chunk[0]["input"]["observation"]
            image, image_sha256, marks = first.get("image"), first.get("image_sha256"), None
            try:
                from setmarks import marked_observation_image
                marked = marked_observation_image(first)
                if marked:
                    image, image_sha256, marks = marked["image"], marked["image_sha256"], marked["marks"]
            except Exception:
                pass
            out.append({
                "schema_version": "slipstream.sequence_row.v1",
                "sequence_id": f"{episode_id}-seq{start // max_len + 1:03d}",
                "episode_id": episode_id,
                "decision_ids": [x["decision_id"] for x in chunk],
                "goal": chunk[0]["input"]["goal"],
                "image": image,
                "image_sha256": image_sha256,
                "marks": marks,
                "actions": [serialize_action(x["target"]) for x in chunk],
                "interruption_boundary": "after_last_action_reobserve",
                "action_contract": "slipstream.action.v1",
            })
    return out


def apply_marks(row, rec):
    """Replace the row image with its set-of-marks variant when possible.

    Vision rows have no textual control list, so random refs must be readable
    in the pixels themselves; otherwise the label is unlearnable.
    """
    try:
        from setmarks import marked_observation_image
        marked = marked_observation_image(rec["input"]["observation"])
        if marked:
            row["image"] = marked["image"]
            row["image_sha256"] = marked["image_sha256"]
            row["marks"] = marked["marks"]
    except Exception:
        pass
    return row


def resolved_target_box(rec):
    """Target box in raw observation coordinate space, resolving refs."""
    tgt = rec.get("target", {})
    b = tgt.get("box")
    if b and len(b) == 4:
        return b
    ref = tgt.get("ref")
    if ref:
        obs = rec.get("input", {}).get("observation", {})
        for c in obs.get("controls") or []:
            if c.get("ref") == ref and c.get("box"):
                return c["box"]
    return None


def target_wholly_offscreen(rec):
    """True when the target cannot be seen in the frame at all.

    Vision rows must not ask the model to act on an invisible target. Hybrid
    and structured rows may keep these because the textual control list
    legitimately encodes offscreen positions and the DOM executor can reveal
    them, but pixels-only supervision cannot.
    """
    b = resolved_target_box(rec)
    obs = rec.get("input", {}).get("observation", {})
    sz = obs.get("size_px")
    if not b or len(b) != 4 or not sz:
        return False
    try:
        from setmarks import infer_box_transform
        w, h = sz
        ox, oy, sx, sy = infer_box_transform(obs, w, h)
        x0 = (b[0] - ox) * sx; y0 = (b[1] - oy) * sy
        x1 = (b[2] - ox) * sx; y1 = (b[3] - oy) * sy
        return x1 < 0 or y1 < 0 or x0 >= w or y0 >= h
    except Exception:
        return False


def rows_for_view(records, view):
    if view in ("vision", "hybrid", "line_dsl"):
        rows = []
        for rec in records:
            if view == "vision" and target_wholly_offscreen(rec):
                continue
            row = base_view_row(rec)
            if view == "vision":
                row = apply_marks(row, rec)
            if view in ("hybrid", "line_dsl"):
                row["controls"] = compact_controls(rec["input"]["observation"])
            if view == "line_dsl":
                from action_line import serialize_action_line
                row["action"] = serialize_action_line(rec["target"])
                row["action_contract"] = "slipstream.action_line.v1"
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
        media_refs = sorted({row["image"] for row in rows if row.get("image")})
        meta = {"view": view, "split": split, "file": str(rel), "rows": len(rows), "sha256": sha256_bytes(data), "canonical_shard": canonical_shard_name, "media_refs": media_refs}
        write_json_atomic(out_root / (str(rel) + ".meta.json"), meta)
        written.append(meta)
    return written


def ensure_view_exports(out_root, export_shards):
    """Backfill missing view shards without rewriting ones already exported.

    Vision and sequence rows depend on the marks cache, so rewriting an
    existing shard can change its bytes and invalidate its SHA256SUMS entry.
    Only genuinely missing view files are written; a view that produced zero
    rows is recorded in a sentinel so it is not regenerated forever.
    """
    out_root = Path(out_root)
    written = []
    for shard in export_shards:
        split = shard["split"]; canonical = shard["shard_file"]
        stem = canonical.replace(".jsonl.gz", "").replace(".jsonl", "")
        records = None
        for view in VIEW_NAMES:
            path = out_root / "sft" / view / split / f"{stem}.jsonl.gz"
            sentinel = out_root / "sft" / view / split / f"{stem}.empty"
            if path.exists() or sentinel.exists():
                continue
            if records is None:
                records = list(read_jsonl(out_root / canonical))
            rows = rows_for_view(records, view)
            if not rows:
                sentinel.parent.mkdir(parents=True, exist_ok=True)
                sentinel.write_text("no rows for this view\n")
                continue
            data = gz_bytes(rows)
            write_bytes_atomic(path, data)
            media_refs = sorted({row["image"] for row in rows if row.get("image")})
            meta = {"view": view, "split": split, "file": str(path.relative_to(out_root)), "rows": len(rows), "sha256": sha256_bytes(data), "canonical_shard": canonical.split("/", 1)[-1], "media_refs": media_refs}
            write_json_atomic(out_root / (str(path.relative_to(out_root)) + ".meta.json"), meta)
            written.append(meta)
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
        "line_dsl": "compact one-line serialization of the same slipstream.action.v1 semantics; parse back to JSON before dispatch",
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

def write_sample_pack(out_root, conn, max_rows=24):
    """Write a small self-contained train-only sample pack inside an export.

    Rows are copies of already exported train decisions and therefore do not add
    dataset count. Media are hardlinked when possible so the pack stays cheap.
    """
    import os
    import shutil
    from util import PROJECT_ROOT, read_jsonl, sha256_file
    out_root = Path(out_root)
    root = out_root / "sample-pack"
    if root.exists():
        shutil.rmtree(root)
    rows_sql = conn.execute(
        """SELECT di.path,di.family,di.decision_id FROM exported_decisions ed
           JOIN decisions_index di ON di.decision_id=ed.decision_id
           WHERE ed.split='train' ORDER BY di.family,di.decision_id"""
    ).fetchall()
    chosen = []
    family_counts = defaultdict(int)
    for row in rows_sql:
        if family_counts[row["family"]] >= 2:
            continue
        family_counts[row["family"]] += 1
        chosen.append(row)
        if len(chosen) >= max_rows:
            break
    media_dir = root / "media"
    out_rows = []
    media = []
    for row in chosen:
        path = PROJECT_ROOT / row["path"]
        try:
            rec = next(read_jsonl(path))
        except Exception:
            continue
        image_rel = ((rec.get("input") or {}).get("observation") or {}).get("image")
        if image_rel:
            src = PROJECT_ROOT / image_rel
            if src.exists():
                digest = sha256_file(src)
                dest_name = digest + ".webp"
                dest = media_dir / dest_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    try:
                        os.link(src, dest)
                    except OSError:
                        shutil.copy2(src, dest)
                rec["input"]["observation"]["image"] = "media/" + dest_name
                media.append({"file": "media/" + dest_name, "sha256": digest, "bytes": dest.stat().st_size})
        out_rows.append(rec)
    data = gz_bytes(out_rows)
    write_bytes_atomic(root / "rows.jsonl.gz", data)
    sums = [sha256_bytes(data) + "  rows.jsonl.gz"] + [m["sha256"] + "  " + m["file"] for m in media]
    write_bytes_atomic(root / "SHA256SUMS", ("\n".join(sums) + "\n").encode("utf-8"))
    manifest = {
        "schema_version": "slipstream.sample_pack_manifest.v1",
        "created_at": utc_now(),
        "rows": len(out_rows),
        "media": len(media),
        "split": "train",
        "counting_note": "copies of already exported train decisions; never additional corpus rows",
        "sanitization_note": "uses only export-eligible rows that passed source, privacy and split admission checks",
    }
    write_json_atomic(root / "manifest.json", manifest)
    return manifest


def validate_training_views(out_root, sample_per_view=25):
    out_root = Path(out_root)
    result = {"pass": False, "checks": {}}
    try:
        from action_contract import parse_action
        from util import sha256_file
        manifest = json.loads((out_root / "views-manifest.json").read_text())
        views = manifest.get("views", {})
        for name in VIEW_NAMES:
            shard_infos = (views.get(name) or {}).get("shards", [])
            files_ok = all((out_root / x["file"]).exists() and sha256_file(out_root / x["file"]) == x["sha256"] for x in shard_infos[:3])
            parsed = 0
            for info in shard_infos[:1]:
                for row in list(read_jsonl(out_root / info["file"]))[:sample_per_view]:
                    actions = row.get("actions") or [row.get("action")]
                    for action in actions:
                        if name == "line_dsl":
                            from action_line import parse_action_line
                            parse_action_line(action)
                        else:
                            parse_action(action)
                    parsed += 1
            row_count = (views.get(name) or {}).get("rows", 0)
            result["checks"][name] = {"files_ok": files_ok, "sampled_rows": parsed, "rows": row_count}
            if name == "line_dsl" and row_count <= 0:
                result["checks"][name]["files_ok"] = False
        sample_manifest = out_root / "sample-pack" / "manifest.json"
        result["checks"]["sample_pack"] = {"exists": sample_manifest.exists(), "rows": json.loads(sample_manifest.read_text()).get("rows", 0) if sample_manifest.exists() else 0}
        result["checks"]["preferences_policy"] = manifest.get("preferences", {}).get("rows") == 0 and bool(manifest.get("preferences", {}).get("reason"))
        result["pass"] = all(v.get("files_ok", True) for k, v in result["checks"].items() if isinstance(v, dict)) and result["checks"]["preferences_policy"]
    except Exception as exc:
        result["error"] = str(exc)
    return result
