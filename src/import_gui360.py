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
UPSTREAM_REVISION = "1c46362efaae836c601004e77b98a1aba89a530f"
SHARD_COUNT = 363
SUPPORTED_ACTIONS = {"click", "type", "key", "scroll", "drag", "wait"}


def hf_download(filename):
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(DATASET, filename=filename, revision=REVISION, repo_type="dataset"))


def hf_download_upstream(filename):
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(UPSTREAM, filename=filename, revision=UPSTREAM_REVISION, repo_type="dataset"))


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
    receipt_dir = DATA_ROOT / "source" / "gui360"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    readme = hf_download("README.md")
    upstream_readme = hf_download_upstream("README.md")
    receipt = {
        "schema_version": "slipstream.source_receipt.v1",
        "source_id": DATASET,
        "canonical_url": f"https://huggingface.co/datasets/{DATASET}",
        "revision": REVISION,
        "retrieved_at": utc_now(),
        "license": "MIT (see upstream vyokky/GUI-360)",
        "license_evidence": {
            "cua_lite_README.md": {"sha256": sha256_file(readme), "bytes": readme.stat().st_size, "note": "mirror card says license: other and does not supply separate terms"},
            "upstream_README.md": {"sha256": sha256_file(upstream_readme), "bytes": upstream_readme.stat().st_size, "revision": UPSTREAM_REVISION, "note": "upstream vyokky/GUI-360 card declares license: mit"},
        },
        "upstream_lineage": "cua-lite conversion of GUI-360 desktop/use train trajectories; inline reasoning fields are not imported; permission relies on the pinned upstream MIT declaration",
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
    # cua-lite/GUI-360 documents coordinates as normalized [0, 1000] integers,
    # independent of the source screenshot resolution. Convert directly into
    # the stored image's pixel coordinate space.
    if not isinstance(point, list) or len(point) != 2:
        return None
    try:
        x = round(float(point[0]) / 1000.0 * width, 3)
        y = round(float(point[1]) / 1000.0 * height, 3)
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




def compact_grounding_instruction(text):
    """Convert GUI-360 grounding step rationales into compact locate queries.

    The upstream grounding prompt often contains first-person planning or
    justification. That prose is not an admissible user goal. We retain only a
    deterministic visual-target extraction; rows that cannot be confidently
    rewritten are rejected instead of importing chain-of-thought-like text.
    Keyboard- and scroll-only rationales are rejected because a single point is
    not a defensible visual target for those actions.
    """
    t = " ".join(str(text or "").split())
    if not t:
        return None
    m = re.search(r"select '([^']+)' from the '([^']+)'([^.,;]*)", t, re.I)
    if m:
        tail = " ".join(m.group(3).strip().split())
        return f"Locate the '{m.group(1)}' option in the '{m.group(2)}'{(' ' + tail) if tail else ''}."
    m = re.search(r"(?:input|type|enter) '([^']+)' into(?: the)? ([^.,;]+)", t, re.I)
    if m:
        dest = " ".join(m.group(2).strip().split())
        dest = re.split(r"\s+(?:to finish|to complete|so that|that will|which will)\b", dest, flags=re.I)[0]
        return f"Locate the input target for typing '{m.group(1)}' into {dest}."
    m = re.search(r"(?:click|press)(?:ing)?(?: the)? '([^']+)'(?:\s+(button|option|tab|icon|link|checkbox|menu item|cell|control|dropdown arrow))?", t, re.I)
    if m:
        noun = (" " + m.group(2)) if m.group(2) else ""
        cm = re.search(r"in the '([^']+)' (dialog|window|pane|panel|menu|tab)", t, re.I)
        cont = f" in the '{cm.group(1)}' {cm.group(2)}" if cm else ""
        return f"Locate the '{m.group(1)}'{noun}{cont}."
    m = re.search(r"select cell ([A-Z]+[0-9]+)", t, re.I)
    if m:
        return f"Locate cell {m.group(1).upper()}."
    if len(t) < 150 and re.match(r"^(Click|Select|Locate)\b", t) and not re.search(r"\b(because|since|this will|next logical|to proceed|I need|I should|I will)\b", t, re.I):
        body = t.split(".")[0]
        body = re.sub(r"^(Click|Select)\s+", "Locate ", body, flags=re.I)
        return body + "."
    return None


def episode_id_for(trajectory_id, row_index, adapter=2):
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(trajectory_id or "unknown")).strip("-") or "unknown"
    return f"gui360-{clean[:66]}-{stable_hash({'trajectory': trajectory_id, 'row': row_index, 'adapter': adapter})[:8]}-a{adapter}"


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
            "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "gui360_normalized_0_1000_scaled_to_image_pixels"},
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
                "adapter_revision": 2,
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
                "check": "gui360_license_alignment_geometry_privacy_v2",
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


def _trajectory_worker(item):
    row, row_index, shard_name, max_steps = item
    return convert_trajectory(row, row_index, shard_name, max_steps=max_steps)


def _grounding_worker(item):
    row, row_index, shard_name = item
    return convert_grounding_row(row, row_index, shard_name)


def parallel_map_rows(kind, rows, shard_name, max_steps=None, workers=3):
    import sys
    main_path = sys.argv[0] if sys.argv else ""
    stdin_spawn_unsafe = main_path in ("", "-", "<stdin>") or (main_path and not __import__("os").path.exists(main_path) and not main_path.endswith("unittest"))
    if workers <= 1 or len(rows) <= 1 or stdin_spawn_unsafe:
        if kind == "trajectory":
            return [convert_trajectory(row, i, shard_name, max_steps=max_steps) for i, row in enumerate(rows)]
        return [convert_grounding_row(row, i, shard_name) for i, row in enumerate(rows)]
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    n = min(workers, len(rows))
    with ctx.Pool(processes=n) as pool:
        if kind == "trajectory":
            items = [(row, i, shard_name, max_steps) for i, row in enumerate(rows)]
            return pool.map(_trajectory_worker, items, chunksize=1)
        items = [(row, i, shard_name) for i, row in enumerate(rows)]
        return pool.map(_grounding_worker, items, chunksize=4)


def parquet_row_chunks(path, batch_size):
    pf = pq.ParquetFile(path)
    for batch in pf.iter_batches(batch_size=batch_size):
        rows = batch.to_pylist()
        if rows:
            yield rows


def import_gui360_shard(start_shard=None, shard_count=1, max_trajectories=None, workers=3):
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
        trajectories_seen_this_shard = 0
        for rows in parquet_row_chunks(path, batch_size=4):
            if max_trajectories:
                remaining = max_trajectories - trajectories_seen_this_shard
                if remaining <= 0:
                    break
                rows = rows[:remaining]
            trajectories_seen_this_shard += len(rows)
            converted_rows = parallel_map_rows("trajectory", rows, shard_name, workers=workers)
            for row_index, (converted, error) in enumerate(converted_rows):
                funnel["trajectories_seen"] += 1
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
        evict_hf_file(path)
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


GROUNDING_SHARD_COUNT = 355


def convert_grounding_row(row, row_index, shard_name):
    metadata = json.loads(row.get("metadata") or "{}")
    others = metadata.get("others") or {}
    trajectory_id = others.get("id") or f"grounding-row-{row_index}"
    episode_id = episode_id_for("grounding-" + str(trajectory_id), row_index, adapter=3)
    try:
        messages = json.loads(row.get("messages") or "[]")
    except Exception:
        return None, {"reason": "messages_parse_failure", "episode_id": episode_id, "trajectory_id": trajectory_id}
    if len(messages) < 2 or not row.get("images"):
        return None, {"reason": "grounding_fields_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    raw_instruction = message_text(messages[0])
    instruction = compact_grounding_instruction(raw_instruction)
    if not instruction or text_sensitive(instruction):
        return None, {"reason": "instruction_not_compactly_groundable_or_sensitive", "episode_id": episode_id, "trajectory_id": trajectory_id}
    assistant = messages[1]
    calls = assistant.get("tool_calls") or []
    coordinate = None
    for call in calls:
        fn = call.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        if fn.get("name") == "point" and isinstance(args.get("coordinate"), list):
            coordinate = args["coordinate"]
            break
    if coordinate is None:
        return None, {"reason": "point_action_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    image_entry = row["images"][0]
    image_bytes = image_entry.get("bytes") if isinstance(image_entry, dict) else None
    if not image_bytes:
        return None, {"reason": "image_bytes_missing", "episode_id": episode_id, "trajectory_id": trajectory_id}
    decision_id = f"{episode_id}-d01"
    try:
        compressed = compress_image_bytes(image_bytes, max_width=768, quality=50)
    except Exception:
        return None, {"reason": "image_decode_failure", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
    blob = content_address_blob(compressed["data"], ".webp")
    width, height, scale = compressed["width"], compressed["height"], compressed["scale"]
    point = scaled_point(coordinate, scale, width, height)
    if not point:
        return None, {"reason": "target_outside_image", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
    privacy = scan_image_privacy(PROJECT_ROOT / blob["path"])
    if not privacy["pass"]:
        return None, {"reason": "privacy_excluded", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
    stats = image_stats(PROJECT_ROOT / blob["path"])
    if not stats.get("valid") or stats.get("blank"):
        return None, {"reason": "invalid_or_blank_image", "episode_id": episode_id, "decision_id": decision_id, "trajectory_id": trajectory_id}
    frame_id = f"{decision_id}-frame-{blob['sha256'][:10]}"
    target = {"op": "locate", "point": point}
    record = {
        "schema_version": "slipstream.decision.v1",
        "decision_id": decision_id,
        "episode_id": episode_id,
        "step": 1,
        "input": {"goal": instruction, "recent": [], "observation": {
            "frame_id": frame_id,
            "image": blob["path"],
            "image_sha256": blob["sha256"],
            "size_px": [width, height],
            "pixel_density": 1,
            "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "gui360_normalized_0_1000_scaled_to_image_pixels"},
            "controls": [],
            "environment": {"os": others.get("os"), "application_domain": others.get("source_id"), "resolution": others.get("resolution")},
            "capture_monotonic_ms": None,
            "png_stats": stats,
        }},
        "target": target,
        "provenance": {
            "source_id": DATASET,
            "source_revision": REVISION,
            "original_trace_id": trajectory_id,
            "original_step_id": 1,
            "source_shard": shard_name,
            "primary_origin": "grounding",
            "actor": "public_postvalidated_agent",
            "human_demonstration": False,
            "license": "MIT",
            "attribution": "GUI-360 authors and cua-lite converters",
            "permission": "admit_official_train_grade_b_after_checks",
            "adapter_revision": 3,
            "model_generated_portions_removed": ["assistant_prose", "chain_of_thought_fields", "first_person_step_rationale"],
        },
        "task": {
            "family": "public_desktop_gui360_grounding",
            "application_domain": others.get("source_id"),
            "os": others.get("os"),
            "leakage_group": f"gui360-grounding-{trajectory_id}",
            "split_group": "gui360-grounding-train",
            "instruction_revision": 2,
        },
        "audit_only": {
            "pre_frame": frame_id,
            "post_frame": frame_id,
            "check": "gui360_grounding_license_alignment_geometry_privacy_v3",
            "expected": {"alignment": "single_point_action_matches_single_image", "license": "MIT", "official_split": "train"},
            "observed": {"image_width": width, "image_height": height, "privacy": privacy, "source_resolution": others.get("resolution"), "source_coordinate": coordinate},
            "step_verified": True,
            "episode_verified": True,
            "grade": "B",
            "timings": {"dispatch_ms": None},
        },
        "dedup": {"key": stable_hash({"source": DATASET, "grounding_trajectory": trajectory_id, "frame": blob["sha256"], "target": target})},
    }
    summary = {
        "schema_version": "slipstream.episode.v1",
        "episode_id": episode_id,
        "task": {"family": "public_desktop_gui360_grounding", "instruction": instruction, "leakage_group": f"gui360-grounding-{trajectory_id}", "split_group": "gui360-grounding-train"},
        "actor": "public_postvalidated_agent",
        "start": None,
        "end": None,
        "termination_reason": "single_step_grounding_converted",
        "final_verdict": "curated",
        "error": None,
        "decision_count": 1,
        "accepted_decision_count": 1,
        "grade_counts": {"B": 1},
        "source": {"dataset": DATASET, "revision": REVISION, "upstream": UPSTREAM, "shard": shard_name, "trajectory_id": trajectory_id, "os": others.get("os"), "application_domain": others.get("source_id")},
    }
    return {"episode_id": episode_id, "decisions": [record], "summary": summary, "trajectory_id": trajectory_id}, None


def unfold_grounding_rows(rows):
    unfolded = []
    for row in rows:
        members = []
        try:
            members = json.loads(row.get("_folded") or "[]")
        except Exception:
            members = []
        if not members:
            unfolded.append(row)
            continue
        for member in members:
            item = dict(row)
            item["messages"] = member.get("messages") or item.get("messages")
            item["metadata"] = member.get("metadata") or item.get("metadata")
            unfolded.append(item)
    return unfolded


def import_gui360_grounding_shard(start_shard=None, shard_count=1, max_rows=None, workers=4):
    receipt = ensure_receipt()
    cursor_path = PROJECT_ROOT / "state" / "gui360_grounding_cursor.json"
    if start_shard is None:
        start_shard = int(read_json(cursor_path, {}).get("next_shard", 0))
    funnel = Counter()
    episodes_written = []
    decisions_written = 0
    shards_done = 0
    next_shard = start_shard
    for shard_index in range(start_shard, min(GROUNDING_SHARD_COUNT, start_shard + shard_count)):
        shard_name = f"desktop/grounding.point/train/point/shard-{shard_index:05d}-of-00355.parquet"
        path = hf_download(shard_name)
        rows_seen_this_shard = 0
        for raw_rows in parquet_row_chunks(path, batch_size=24):
            if max_rows:
                remaining = max_rows - rows_seen_this_shard
                if remaining <= 0:
                    break
                raw_rows = raw_rows[:remaining]
            rows_seen_this_shard += len(raw_rows)
            rows = unfold_grounding_rows(raw_rows)
            converted_rows = parallel_map_rows("grounding", rows, shard_name, workers=workers)
            for row_index, (converted, error) in enumerate(converted_rows):
                funnel["rows_seen"] += 1
                if error:
                    funnel[error["reason"].split(":", 1)[0]] += 1
                    quarantine(error["reason"], error)
                    continue
                episode_dir = DATA_ROOT / "episodes" / "public_desktop_gui360_grounding" / converted["episode_id"]
                episode_dir.mkdir(parents=True, exist_ok=True)
                payload = (json.dumps(converted["decisions"][0], sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
                write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
                write_json_atomic(episode_dir / "episode.json", converted["summary"])
                episodes_written.append({"episode_id": converted["episode_id"], "decisions": 1})
                decisions_written += 1
                funnel["decisions_written"] += 1
                funnel["episodes_written"] += 1
        evict_hf_file(path)
        shards_done += 1
        next_shard = shard_index + 1
    write_json_atomic(cursor_path, {"schema_version": "slipstream.gui360_grounding_cursor.v1", "next_shard": next_shard, "updated_at": utc_now()})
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
    write_json_atomic(DATA_ROOT / "source" / "gui360" / f"grounding-import-{start_shard:05d}-{next_shard-1:05d}-{decisions_written}-rows.json", result)
    return result
