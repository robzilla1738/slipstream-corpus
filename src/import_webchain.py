import io
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow.parquet as pq
from PIL import Image

from privacy import PATTERNS, scan_image_privacy
from util import (
    DATA_ROOT,
    PROJECT_ROOT,
    compress_image_bytes,
    content_address_blob,
    image_stats,
    sha256_file,
    stable_hash,
    utc_now,
    write_bytes_atomic,
    write_json_atomic,
)

DATASET = "webagentlab/webchain"
REVISION = "59ab57fea3d6270c260b6603418afb93dee8c1ce"
SUPPORTED_TYPES = {"click", "type", "select", "press_enter", "double_click", "right_click", "hover"}
SKIP_TYPES = {"drag", "paste", "copy"}


def hf_download(filename):
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(DATASET, filename=filename, revision=REVISION, repo_type="dataset"))


def evict_hf_file(path):
    try:
        blob = path.resolve(strict=True)
    except Exception:
        blob = None
    try:
        if path.is_symlink():
            path.unlink()
    except Exception:
        pass
    try:
        if blob and blob.exists() and "blobs" in blob.parts:
            blob.unlink()
    except Exception:
        pass


def ensure_receipt():
    receipt_dir = DATA_ROOT / "source" / "webchain"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("LICENSE", "README.md"):
        p = hf_download(name)
        files[name] = {"sha256": sha256_file(p), "bytes": p.stat().st_size}
    receipt = {
        "schema_version": "slipstream.source_receipt.v1",
        "source_id": DATASET,
        "canonical_url": f"https://huggingface.co/datasets/{DATASET}",
        "revision": REVISION,
        "retrieved_at": utc_now(),
        "license": "CC BY 4.0",
        "license_evidence": files,
        "upstream_lineage": "WebChain v2 human-annotated live-web interaction trajectories; synthetic CoT fields are not imported",
        "attribution": "Fan Sicheng and the WebChain authors",
        "allowed_use": "training with attribution, subject to local privacy/alignment filtering",
        "review_decision": "admit_trace_sft_grade_b_after_checks",
        "redistribution": "upstream raw archives are not redistributed",
    }
    write_json_atomic(receipt_dir / "source_receipt.json", receipt)
    return receipt


def parse_bbox(value):
    try:
        box = json.loads(value) if isinstance(value, str) else value
        if not isinstance(box, list) or len(box) != 4:
            return None
        box = [float(x) for x in box]
        if min(box) < 0 or max(box) > 1 or box[2] <= box[0] or box[3] <= box[1]:
            return None
        return box
    except Exception:
        return None


def text_sensitive(text):
    if not text or text == "no input text":
        return []
    return [name for name, pat in PATTERNS.items() if pat.search(str(text))]


def action_target(row, width, height):
    typ = row["action_type"]
    if typ not in SUPPORTED_TYPES:
        return None, f"unsupported_action_type:{typ}"
    op = {"double_click": "double_click", "right_click": "secondary_click", "press_enter": "press_key"}.get(typ, typ)
    target = {"op": op}
    box_norm = parse_bbox(row.get("bbox_normalized"))
    if box_norm:
        box = [box_norm[0] * width, box_norm[1] * height, box_norm[2] * width, box_norm[3] * height]
        box = [round(x, 3) for x in box]
        center = [round((box[0] + box[2]) / 2, 3), round((box[1] + box[3]) / 2, 3)]
        if center[0] < 0 or center[1] < 0 or center[0] >= width or center[1] >= height:
            return None, "target_outside_image"
        target["point"] = center
        target["box"] = box
    elif typ not in ("press_enter",):
        return None, "missing_target_geometry"
    if typ == "press_enter":
        target["key"] = "enter"
    if typ in ("type", "select"):
        text = row.get("input_text") or row.get("value") or ""
        hits = text_sensitive(text)
        if hits:
            return None, "sensitive_input:" + ",".join(hits)
        if not text or text == "no input text":
            return None, "missing_input_text"
        target["text" if typ == "type" else "value"] = text
    return target, None


def load_metadata():
    meta = hf_download("data/seed_sft/metadata/actions.parquet")
    traces_p = hf_download("data/seed_sft/metadata/traces.parquet")
    windows_p = hf_download("data/seed_sft/metadata/windows.parquet")
    action_cols = [
        "trace_uid", "sft_turn_index", "action_type", "included_in_sft", "bbox_normalized", "input_text", "value",
        "image_width", "image_height", "selector", "host", "host_title", "source_step_id", "source_step_index",
    ]
    actions = pq.read_table(meta, columns=action_cols).to_pylist()
    traces = {r["uid"]: r for r in pq.read_table(traces_p, columns=["uid", "query", "user_query", "primary_host", "web_type", "intent_type"]).to_pylist()}
    windows = {(r["trace_uid"], int(r["window_index"])): r for r in pq.read_table(windows_p).to_pylist()}
    by_trace = defaultdict(dict)
    for row in actions:
        if row["included_in_sft"] and row["sft_turn_index"] is not None:
            by_trace[row["trace_uid"]][int(row["sft_turn_index"])] = row
    return by_trace, traces, windows


def compact_public_action(target):
    out = {"op": target["op"]}
    for key in ("point", "text", "value", "key"):
        if key in target:
            out[key] = target[key]
    return out


def quarantine(reason, payload):
    path = DATA_ROOT / "quarantine" / "webchain" / f"{stable_hash(payload)[:24]}.json"
    write_json_atomic(path, {"schema_version": "slipstream.quarantine_receipt.v1", "source": DATASET, "reason": reason, "created_at": utc_now(), "payload_keys": sorted(payload.keys()), "ids": {k: payload.get(k) for k in ("episode_id", "decision_id", "trace_uid") if payload.get(k)}})


def convert_image(image_bytes):
    compressed = compress_image_bytes(image_bytes, max_width=768, quality=50)
    blob = content_address_blob(compressed["data"], ".webp")
    return compressed, blob


def seed_sft_files():
    index_path = hf_download("data/seed_sft/dataset_index.json")
    data = json.loads(Path(index_path).read_text())
    files = data.get("files", []) if isinstance(data, dict) else data
    return sorted("data/seed_sft/" + f["path"] for f in files if "/sft/" in f.get("path", ""))


def split_sft_path(rel):
    parts = rel.split("/")
    return parts[3], parts[5]


def iter_window_rows(pf, start_window):
    row_offset = 0
    columns = ["uid", "images", "inputs"]
    for group_index in range(pf.metadata.num_row_groups):
        group_rows = pf.metadata.row_group(group_index).num_rows
        if row_offset + group_rows <= start_window:
            row_offset += group_rows
            continue
        rows = pf.read_row_group(group_index, columns=columns).to_pylist()
        for local_index, row in enumerate(rows):
            ordinal = row_offset + local_index
            if ordinal >= start_window:
                yield ordinal, row
        row_offset += group_rows


def import_webchain_shard(part=None, shard=None, max_windows=20, max_decisions=100, start_window=None):
    receipt = ensure_receipt()
    files = seed_sft_files()
    cursor_path = PROJECT_ROOT / "state" / "webchain_cursor.json"
    from util import read_json
    cursor = read_json(cursor_path, {})
    part = part or cursor.get("part") or "part_00"
    shard = shard or cursor.get("shard") or "webchain_seed_demo_sft-00000.parquet"
    sft_rel = f"data/seed_sft/parts/{part}/sft/{shard}"
    try:
        file_index = files.index(sft_rel)
    except ValueError:
        file_index = 0
        sft_rel = files[0]
        part, shard = split_sft_path(sft_rel)
    sft_path = hf_download(sft_rel)
    by_trace, traces, windows = load_metadata()
    pf = pq.ParquetFile(sft_path)
    funnel = Counter()
    episode_results = []
    decisions_written = 0
    if start_window is None:
        start_window = int(cursor.get("next_window", 0)) if cursor.get("part") == part and cursor.get("shard") == shard else 0
    row_cursor = start_window
    for ordinal, row in iter_window_rows(pf, start_window):
        if len(episode_results) >= max_windows or decisions_written >= max_decisions:
            break
        row_cursor = ordinal + 1
        window_uid = row["uid"]
        trace_uid, wsuffix = window_uid.rsplit("::w", 1)
        window_index = int(wsuffix)
        episode_id = f"webchain-{trace_uid[:12]}-w{window_index:03d}"
        funnel["windows_seen"] += 1
        wmeta = windows.get((trace_uid, window_index))
        trace = traces.get(trace_uid, {})
        if not wmeta or not trace:
            funnel["missing_metadata"] += 1
            quarantine("missing_metadata", {"episode_id": episode_id, "trace_uid": trace_uid})
            continue
        start = int(wmeta["start_sft_turn_index"])
        end = int(wmeta["end_sft_turn_index"])
        actions = [by_trace.get(trace_uid, {}).get(i) for i in range(start, end + 1)]
        actions = [a for a in actions if a]
        images = row["images"]
        if len(actions) != len(images) or not actions:
            funnel["alignment_failure"] += 1
            quarantine("alignment_failure", {"episode_id": episode_id, "trace_uid": trace_uid})
            continue
        episode_dir = DATA_ROOT / "episodes" / "public_web_webchain" / episode_id
        episode_dir.mkdir(parents=True, exist_ok=True)
        decisions = []
        window_bad = False
        recent = []
        query = (trace.get("query") or trace.get("user_query") or "").strip().lstrip("- ").strip()
        for idx, (image_bytes, action) in enumerate(zip(images, actions), 1):
            decision_id = f"{episode_id}-d{idx:02d}"
            funnel["decisions_seen"] += 1
            try:
                compressed, blob = convert_image(image_bytes)
            except Exception:
                funnel["image_decode_failure"] += 1
                quarantine("image_decode_failure", {"episode_id": episode_id, "decision_id": decision_id, "trace_uid": trace_uid})
                window_bad = True
                break
            width, height = compressed["width"], compressed["height"]
            if action.get("image_width") and int(action["image_width"]) != compressed["source_width"] or action.get("image_height") and int(action["image_height"]) != compressed["source_height"]:
                funnel["dimension_mismatch"] += 1
                quarantine("dimension_mismatch", {"episode_id": episode_id, "decision_id": decision_id, "trace_uid": trace_uid})
                window_bad = True
                break
            target, err = action_target(action, width, height)
            if err:
                funnel[err.split(":", 1)[0]] += 1
                quarantine(err, {"episode_id": episode_id, "decision_id": decision_id, "trace_uid": trace_uid})
                continue
            privacy = scan_image_privacy(PROJECT_ROOT / blob["path"])
            if not privacy["pass"]:
                funnel["privacy_excluded"] += 1
                quarantine("privacy_excluded", {"episode_id": episode_id, "decision_id": decision_id, "trace_uid": trace_uid})
                window_bad = True
                break
            frame_id = f"{decision_id}-frame-{blob['sha256'][:10]}"
            stats = image_stats(PROJECT_ROOT / blob["path"])
            obs = {
                "frame_id": frame_id,
                "image": blob["path"],
                "image_sha256": blob["sha256"],
                "size_px": [width, height],
                "pixel_density": 1,
                "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "source_bbox_normalized_0_1_converted_to_image_pixels"},
                "controls": [],
                "environment": {"host": action.get("host"), "title": action.get("host_title"), "selector_present": bool(action.get("selector"))},
                "capture_monotonic_ms": None,
                "png_stats": stats,
            }
            grade_b_ok = bool(stats.get("valid")) and not stats.get("blank")
            record = {
                "schema_version": "slipstream.decision.v1",
                "decision_id": decision_id,
                "episode_id": episode_id,
                "step": len(decisions) + 1,
                "input": {"goal": query, "recent": recent[-4:], "observation": obs},
                "target": target,
                "provenance": {
                    "source_id": DATASET,
                    "source_revision": REVISION,
                    "original_trace_id": trace_uid,
                    "original_step_id": action.get("source_step_id"),
                    "source_part": part,
                    "source_shard": shard,
                    "primary_origin": "public_web",
                    "actor": "public_human_annotated",
                    "human_demonstration": True,
                    "license": "CC BY 4.0",
                    "attribution": "Fan Sicheng and the WebChain authors",
                    "permission": "admit_trace_sft_grade_b_after_checks",
                    "model_generated_portions_removed": ["gui_think", "reverse_cot", "system_prompt"],
                },
                "task": {
                    "family": "public_web_trace",
                    "web_type": trace.get("web_type"),
                    "intent_type": trace.get("intent_type"),
                    "primary_host": trace.get("primary_host"),
                    "leakage_group": f"webchain-trace-{trace_uid}",
                    "split_group": "webchain-train",
                    "instruction_revision": 1,
                },
                "audit_only": {
                    "pre_frame": frame_id,
                    "post_frame": None,
                    "check": "webchain_alignment_license_geometry_privacy_v1",
                    "expected": {"alignment": "image_order_matches_sft_turn_range", "license": "CC BY 4.0"},
                    "observed": {"image_width": width, "image_height": height, "privacy": privacy, "bbox_present": "box" in target},
                    "step_verified": grade_b_ok,
                    "episode_verified": None,
                    "grade": "B" if grade_b_ok else "Excluded",
                    "timings": {"dispatch_ms": None},
                },
                "dedup": {"key": stable_hash({"source": DATASET, "trace": trace_uid, "turn": action["sft_turn_index"], "frame": blob["sha256"], "target": target})},
            }
            decisions.append(record)
            recent.append(compact_public_action(target))
            if decisions_written + len(decisions) >= max_decisions:
                break
        if window_bad:
            funnel["episodes_excluded"] += 1
            continue
        if decisions:
            payload = "".join(json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for x in decisions).encode("utf-8")
            write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
            summary = {
                "schema_version": "slipstream.episode.v1",
                "episode_id": episode_id,
                "task": {"family": "public_web_trace", "instruction": query, "leakage_group": f"webchain-trace-{trace_uid}", "split_group": f"webchain-trace-{trace_uid}"},
                "actor": "public_human_annotated",
                "start": None,
                "end": None,
                "termination_reason": "source_window_complete",
                "final_verdict": "curated",
                "error": None,
                "decision_count": len(decisions),
                "accepted_decision_count": len(decisions),
                "grade_counts": {"B": len(decisions)},
                "source": {"dataset": DATASET, "revision": REVISION, "part": part, "shard": shard, "window_uid": window_uid},
            }
            write_json_atomic(episode_dir / "episode.json", summary)
            episode_results.append({"episode_id": episode_id, "decisions": len(decisions)})
            decisions_written += len(decisions)
            funnel["decisions_written"] += len(decisions)
            funnel["episodes_written"] += 1
    next_part, next_shard, next_window = part, shard, row_cursor
    if row_cursor >= pf.metadata.num_rows and file_index + 1 < len(files):
        next_part, next_shard = split_sft_path(files[file_index + 1])
        next_window = 0
    write_json_atomic(cursor_path, {"schema_version": "slipstream.webchain_cursor.v1", "part": next_part, "shard": next_shard, "next_window": next_window, "updated_at": utc_now()})
    result = {
        "ok": decisions_written > 0,
        "start_window": start_window,
        "next_window": next_window,
        "next_part": next_part,
        "next_shard": next_shard,
        "dataset": DATASET,
        "revision": REVISION,
        "part": part,
        "shard": shard,
        "source_sha256": sha256_file(sft_path),
        "receipt": receipt,
        "funnel": dict(funnel),
        "episodes": episode_results,
        "decisions_written": decisions_written,
    }
    write_json_atomic(DATA_ROOT / "source" / "webchain" / f"import-{part}-{shard.replace('.parquet','')}.json", result)
    evict_hf_file(sft_path)
    return result
