import json
import re
from collections import Counter
from pathlib import Path

import pyarrow.parquet as pq

from privacy import scan_image_privacy
from import_webchain import text_sensitive
from util import (
    DATA_ROOT,
    PROJECT_ROOT,
    compress_image_bytes,
    content_address_blob,
    image_stats,
    read_json,
    sha256_file,
    stable_hash,
    utc_now,
    write_bytes_atomic,
    write_json_atomic,
)

DATASET = "cua-lite/GUI-360"
REVISION = "c6195ff35021eebb35b1335893c2b6aa824aeadf"
UPSTREAM = "vyokky/GUI-360"
SHARD_COUNT = 363
SUPPORTED_ACTIONS = {"click", "type", "key", "scroll", "drag", "wait"}


def hf_download(filename):
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(DATASET, filename=filename, revision=REVISION, repo_type="dataset"))


def ensure_receipt():
    receipt_dir = DATA_ROOT / "source" / "gui360"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    readme = hf_download("README.md")
    receipt = {
        "schema_version": "slipstream.source_receipt.v1",
        "source_id": DATASET,
        "canonical_url": f"https://huggingface.co/datasets/{DATASET}",
        "revision": REVISION,
        "retrieved_at": utc_now(),
        "license": "MIT (see upstream vyokky/GUI-360)",
        "license_evidence": {"README.md": {"sha256": sha256_file(readme), "bytes": readme.stat().st_size}},
        "upstream_lineage": "cua-lite conversion of GUI-360 desktop/use train trajectories; inline reasoning fields are not imported",
        "attribution": "GUI-360 authors and cua-lite converters",
        "allowed_use": "training with attribution, subject to local privacy/alignment filtering",
        "review_decision": "admit_official_train_grade_b_after_checks",
        "redistribution": "upstream raw archives are not redistributed",
    }
    write_json_atomic(receipt_dir / "source_receipt.json", receipt)
    return receipt


def quarantine(reason, payload):
    path = DATA_ROOT / "quarantine" / "gui360" / f"{stable_hash(payload)[:24]}.json"
    write_json_atomic(path, {"schema_version": "slipstream.quarantine_receipt.v1", "source": DATASET, "reason": reason, "created_at": utc_now(), "payload_keys": sorted(payload.keys()), "ids": {k: payload.get(k) for k in ("episode_id", "decision_id", "trajectory_id") if payload.get(k)}})


def scaled_point(point, scale, width, height):
    if not isinstance(point, list) or len(point) != 2:
        return None
    try:
        x = round(float(point[0]) * scale, 3)
        y = round(float(point[1]) * scale, 3)
    except Exception:
        return None
    if x < 0 or y < 0 or x >= width or y >= height:
        return None
    return [x, y]


def convert_action(action, scale, width, height):
    typ = action.get("action")
    if typ not in SUPPORTED_ACTIONS:
        return None, f"unsupported_action_type:{typ}"
    if typ == "wait":
        return {"op": "wait", "seconds": action.get("seconds", 1)}, None
    out = {}
    if typ == "click":
        clicks = int(action.get("clicks") or 1)
        button = action.get("button") or "left"
        out["op"] = "double_click" if clicks == 2 else ("secondary_click" if button == "right" else "click")
    elif typ == "type":
        text = action.get("text") or ""
        hits = text_sensitive(text)
        if hits:
            return None, "sensitive_input:" + ",".join(hits)
        if not text:
            return None, "missing_input_text"
        out = {"op": "type", "text": text}
    elif typ == "key":
        keys = [str(x).lower() for x in (action.get("keys") or [])]
        if not keys:
            return None, "missing_keys"
        out = {"op": "press_key", "key": keys[0]} if len(keys) == 1 else {"op": "shortcut", "keys": keys}
    elif typ == "scroll":
        out = {"op": "scroll", "direction": action.get("direction"), "amount": action.get("amount")}
    elif typ == "drag":
        start = scaled_point(action.get("start_coordinate"), scale, width, height)
        end = scaled_point(action.get("coordinate"), scale, width, height)
        if not start or not end:
            return None, "target_outside_image"
        out = {"op": "drag", "start_point": start, "point": end}
    if typ != "drag" and action.get("coordinate") is not None:
        point = scaled_point(action.get("coordinate"), scale, width, height)
        if not point:
            return None, "target_outside_image"
        out["point"] = point
    if typ in ("click", "scroll") and "point" not in out:
        return None, "missing_target_geometry"
    return out, None


def message_text(message):
    parts = message.get("content") or []
    if isinstance(parts, str):
        return parts
    texts = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "text":
            texts.append(part.get("text") or "")
    return "\n".join(x for x in texts if x).strip()


def compact_target(target):
    if target.get("op") != "batch":
        return dict(target)
    return {"op": "batch", "actions": [dict(x) for x in target.get("actions", [])]}


def episode_id_for(trajectory_id, row_index):
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(trajectory_id or "unknown")).strip("-") or "unknown"
    return f"gui360-{clean[:72]}-{stable_hash({'trajectory': trajectory_id, 'row': row_index})[:8]}"


def convert_trajectory(row, row_index, shard_name, max_steps=None):
    metadata = json.loads(row.get("metadata") or "{}")
    others = metadata.get("others") or {}
    trajectory_id = others.get("id") or f"row-{row_index}"
    episode_id = episode_id_for(trajectory_id, row_index)
    try:
        messages = json.loads(row.get("messages") or "[]")
    except Exception:
        return None, {"reason": "messages_parse_failure", "episode_id": episode_id, "trajectory_id": trajectory_id}
    if not messages:
        return None, {"reason": "messages_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    instruction = message_text(messages[0])
    if not instruction:
        return None, {"reason": "instruction_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    images = row.get("images") or []
    decisions = []
    recent = []
    assistant_steps = [m for m in messages if m.get("role") == "assistant" and (m.get("tool_calls") or message_text(m).strip().lower() in ("done", "done."))]
    if max_steps:
        assistant_steps = assistant_steps[:max_steps]
    if not assistant_steps:
        return None, {"reason": "actions_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    for step_index, message in enumerate(assistant_steps, 1):
        if step_index > len(images):
            return None, {"reason": "alignment_failure_image_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
        image_entry = images[step_index - 1]
        image_bytes = image_entry.get("bytes") if isinstance(image_entry, dict) else None
        if not image_bytes:
            return None, {"reason": "image_bytes_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
        decision_id = f"{episode_id}-d{step_index:02d}"
        try:
            compressed = compress_image_bytes(image_bytes, max_width=768, quality=50)
        except Exception:
            return None, {"reason": "image_decode_failure", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
        blob = content_address_blob(compressed["data"], ".webp")
        width, height, scale = compressed["width"], compressed["height"], compressed["scale"]
        actions = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            arguments = function.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except Exception:
                    arguments = {}
            for raw in arguments.get("actions") or []:
                target, err = convert_action(raw, scale, width, height)
                if err:
                    quarantine(err, {"episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id})
                    continue
                actions.append(target)
        if not actions and message_text(message).strip().lower() in ("done", "done."):
            target = {"op": "report_result", "result": "done"}
        elif not actions:
            return None, {"reason": "no_supported_actions", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
        else:
            target = actions[0] if len(actions) == 1 else {"op": "batch", "actions": actions}
        privacy = scan_image_privacy(PROJECT_ROOT / blob["path"])
        if not privacy["pass"]:
            return None, {"reason": "privacy_excluded", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
        stats = image_stats(PROJECT_ROOT / blob["path"])
        frame_id = f"{decision_id}-frame-{blob['sha256'][:10]}"
        obs = {
            "frame_id": frame_id,
            "image": blob["path"],
            "image_sha256": blob["sha256"],
            "size_px": [width, height],
            "pixel_density": 1,
            "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "source_pixels_scaled_to_image_pixels"},
            "controls": [],
            "environment": {"os": others.get("os"), "application_domain": others.get("source_id"), "resolution": others.get("resolution")},
            "capture_monotonic_ms": None,
            "png_stats": stats,
        }
        grade_b_ok = bool(stats.get("valid")) and not stats.get("blank")
        record = {
            "schema_version": "slipstream.decision.v1",
            "decision_id": decision_id,
            "episode_id": episode_id,
            "step": step_index,
            "input": {"goal": instruction, "recent": recent[-4:], "observation": obs},
            "target": target,
            "provenance": {
                "source_id": DATASET,
                "source_revision": REVISION,
                "original_trace_id": trajectory_id,
                "original_step_id": step_index,
                "source_shard": shard_name,
                "primary_origin": "public_desktop",
                "actor": "public_postvalidated_agent",
                "human_demonstration": False,
                "license": "MIT",
                "attribution": "GUI-360 authors and cua-lite converters",
                "permission": "admit_official_train_grade_b_after_checks",
                "model_generated_portions_removed": ["inline_reasoning", "screen_parsing_reasoning", "assistant_text_except_actions"],
            },
            "task": {
                "family": "public_desktop_gui360_use",
                "application_domain": others.get("source_id"),
                "os": others.get("os"),
                "leakage_group": f"gui360-trajectory-{trajectory_id}",
                "split_group": "gui360-train",
                "instruction_revision": 1,
            },
            "audit_only": {
                "pre_frame": frame_id,
                "post_frame": None,
                "check": "gui360_license_alignment_geometry_privacy_v1",
                "expected": {"alignment": "assistant_step_matches_same_indexed_image", "license": "MIT", "official_split": "train"},
                "observed": {"image_width": width, "image_height": height, "privacy": privacy, "source_resolution": others.get("resolution")},
                "step_verified": grade_b_ok,
                "episode_verified": None,
                "grade": "B" if grade_b_ok else "Excluded",
                "timings": {"dispatch_ms": None},
            },
            "dedup": {"key": stable_hash({"source": DATASET, "trajectory": trajectory_id, "step": step_index, "frame": blob["sha256"], "target": target})},
        }
        decisions.append(record)
        recent.append(compact_target(target))
    if len(decisions) != len(assistant_steps):
        return None, {"reason": "conversion_incomplete", "episode_id": episode_id, "trajectory_id": trajectory_id}
    for i, rec in enumerate(decisions):
        if i + 1 < len(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
        rec["audit_only"]["episode_verified"] = True
    summary = {
        "schema_version": "slipstream.episode.v1",
        "episode_id": episode_id,
        "task": {"family": "public_desktop_gui360_use", "instruction": instruction, "leakage_group": f"gui360-trajectory-{trajectory_id}", "split_group": "gui360-train"},
        "actor": "public_postvalidated_agent",
        "start": None,
        "end": None,
        "termination_reason": "source_trajectory_converted",
        "final_verdict": "curated",
        "error": None,
        "decision_count": len(decisions),
        "accepted_decision_count": len(decisions),
        "grade_counts": {"B": len(decisions)},
        "source": {"dataset": DATASET, "revision": REVISION, "upstream": UPSTREAM, "shard": shard_name, "trajectory_id": trajectory_id, "os": others.get("os"), "application_domain": others.get("source_id")},
    }
    return {"episode_id": episode_id, "decisions": decisions, "summary": summary, "trajectory_id": trajectory_id}, None


def import_gui360_shard(start_shard=None, shard_count=1, max_trajectories=None):
    receipt = ensure_receipt()
    cursor_path = PROJECT_ROOT / "state" / "gui360_cursor.json"
    if start_shard is None:
        start_shard = int(read_json(cursor_path, {}).get("next_shard", 0))
    funnel = Counter()
    episodes_written = []
    decisions_written = 0
    shards_done = 0
    next_shard = start_shard
    for shard_index in range(start_shard, min(SHARD_COUNT, start_shard + shard_count)):
        shard_name = f"desktop/use/train/use/shard-{shard_index:05d}-of-00363.parquet"
        path = hf_download(shard_name)
        rows = pq.read_table(path).to_pylist()
        if max_trajectories:
            rows = rows[:max_trajectories]
        for row_index, row in enumerate(rows):
            funnel["trajectories_seen"] += 1
            converted, error = convert_trajectory(row, row_index, shard_name)
            if error:
                funnel[error["reason"].split(":", 1)[0]] += 1
                quarantine(error["reason"], error)
                continue
            episode_dir = DATA_ROOT / "episodes" / "public_desktop_gui360" / converted["episode_id"]
            episode_dir.mkdir(parents=True, exist_ok=True)
            payload = "".join(json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for x in converted["decisions"]).encode("utf-8")
            write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
            write_json_atomic(episode_dir / "episode.json", converted["summary"])
            episodes_written.append({"episode_id": converted["episode_id"], "decisions": len(converted["decisions"])})
            decisions_written += len(converted["decisions"])
            funnel["decisions_written"] += len(converted["decisions"])
            funnel["episodes_written"] += 1
        shards_done += 1
        next_shard = shard_index + 1
    write_json_atomic(cursor_path, {"schema_version": "slipstream.gui360_cursor.v1", "next_shard": next_shard, "updated_at": utc_now()})
    result = {
        "ok": decisions_written > 0,
        "dataset": DATASET,
        "revision": REVISION,
        "start_shard": start_shard,
        "next_shard": next_shard,
        "shards_read": shards_done,
        "receipt": receipt,
        "funnel": dict(funnel),
        "episodes": episodes_written,
        "decisions_written": decisions_written,
    }
    write_json_atomic(DATA_ROOT / "source" / "gui360" / f"import-{start_shard:05d}-{next_shard-1:05d}.json", result)
    return result
