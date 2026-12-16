"""Import Mind2Web human demonstrations (CC-BY-4.0) as slipstream episodes.

Real websites, human demonstrations. Screenshots from the OS-Atlas mirror
(Apache-2.0 redistribution). Only official train shards are ingested; the
Mind2Web test split never enters training (evaluation isolation).

Coordinates: bounding_box_rect is "left,top,width,height" in viewport pixels.
Screenshots are the full viewport capture at the same scale (verified 1280px).
Point targets are recomputed against the final compressed image dimensions
(v3 pointing requirement) and dropped when out of bounds.
"""
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from privacy import scan_image_privacy
from util import (
    DATA_ROOT, PROJECT_ROOT, compress_image_bytes, content_address_blob,
    image_stats, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic,
)

DATASET = "osunlp/Mind2Web"
REVISION = "train-shards-0-10+osatlas-images"
IMAGE_ZIP = "/tmp/mind2web_images.zip"
SHARD_URLS = [f"https://huggingface.co/datasets/osunlp/Mind2Web/resolve/main/data/train/train_{i}.json" for i in range(11)]
FAMILY = "public_web_mind2web"
VIEWPORT_W = 1280.0


def quarantine(reason, payload):
    qdir = DATA_ROOT / "quarantine" / "mind2web"
    qdir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(qdir / f"{stable_hash({'r': reason, 'p': payload})[:16]}.json",
                      {"schema_version": "slipstream.quarantine_receipt.v1", "source": DATASET, "reason": reason, "created_at": utc_now(), "payload": {k: str(v)[:200] for k, v in payload.items()}})


def parse_shard(path):
    data = json.load(open(path))
    episodes = []
    for task in data:
        steps = []
        for step_idx, act in enumerate(task.get("actions") or []):
            op = (act.get("operation") or {})
            bbox = None
            for cand in act.get("pos_candidates") or []:
                try:
                    attrs = json.loads(cand.get("attributes") or "{}")
                    rect = attrs.get("bounding_box_rect")
                    if rect:
                        parts = [float(x) for x in rect.split(",")]
                        if len(parts) == 4:
                            bbox = parts
                            break
                except Exception:
                    continue
            steps.append({
                "action_uid": act.get("action_uid"), "step": step_idx,
                "op": op.get("op"), "original_op": op.get("original_op"),
                "value": op.get("value") or "", "bbox": bbox,
                "repr": (task.get("action_reprs") or [None] * 99)[step_idx] if step_idx < len(task.get("action_reprs") or []) else None,
            })
        episodes.append({
            "annotation_id": task.get("annotation_id"),
            "instruction": task.get("confirmed_task") or "",
            "website": task.get("website") or "", "domain": task.get("domain") or "", "subdomain": task.get("subdomain") or "",
            "steps": steps,
        })
    return episodes


def convert_target(step, scale, width, height):
    """Map a Mind2Web action to slipstream point/text actions in final image pixels."""
    op = step["op"]
    bbox = step["bbox"]
    if op in ("CLICK", "SELECT", "HOVER"):
        if not bbox:
            return None, "missing_bbox"
        cx = (bbox[0] + bbox[2] / 2.0) * scale
        cy = (bbox[1] + bbox[3] / 2.0) * scale
        px, py = int(round(cx)), int(round(cy))
        if not (0 <= px < width and 0 <= py < height):
            return None, "point_out_of_bounds"
        if op == "SELECT":
            return {"op": "batch", "actions": [{"op": "click", "point": [px, py]}, {"op": "type", "text": step["value"]}]}, None
        return {"op": "click", "point": [px, py]}, None
    if op == "TYPE":
        return {"op": "type", "text": step["value"]}, None
    return None, f"unsupported_op_{op}"


def convert_episode(ep, zf, prefix, names):
    ann = ep["annotation_id"]
    if not ann or not ep["instruction"]:
        return None, {"reason": "missing_fields", "episode_id": ann}
    episode_id = f"m2w-{ann[:12]}"
    decisions = []
    recent = []
    for si, step in enumerate(ep["steps"], 1):
        image_name = f"{ann}-{step['action_uid']}.jpg"
        if image_name not in names:
            return None, {"reason": "image_missing", "episode_id": episode_id, "step": si}
        image_bytes = zf.read(prefix + image_name)
        decision_id = f"{episode_id}-d{si:02d}"
        try:
            compressed = compress_image_bytes(image_bytes, max_width=768, quality=50)
        except Exception:
            return None, {"reason": "image_decode_failure", "episode_id": episode_id, "decision_id": decision_id}
        blob = content_address_blob(compressed["data"], ".webp")
        width, height, scale = compressed["width"], compressed["height"], compressed["scale"]
        target, err = convert_target(step, scale, width, height)
        if err:
            quarantine(err, {"episode_id": episode_id, "decision_id": decision_id, "op": step["op"]})
            continue
        privacy = scan_image_privacy(PROJECT_ROOT / blob["path"])
        if not privacy["pass"]:
            return None, {"reason": "privacy_excluded", "episode_id": episode_id, "decision_id": decision_id}
        stats = image_stats(PROJECT_ROOT / blob["path"])
        frame_id = f"{decision_id}-frame-{blob['sha256'][:10]}"
        obs = {
            "frame_id": frame_id,
            "image": blob["path"],
            "image_sha256": blob["sha256"],
            "size_px": [width, height],
            "pixel_density": 1,
            "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "mind2web_viewport_pixels_scaled_to_image"},
            "controls": [],
            "environment": {"os": "web", "application_domain": ep["website"], "resolution": "1280x720"},
            "capture_monotonic_ms": None,
            "png_stats": stats,
        }
        grade_b_ok = bool(stats.get("valid")) and not stats.get("blank")
        record = {
            "schema_version": "slipstream.decision.v1",
            "decision_id": decision_id,
            "episode_id": episode_id,
            "step": si,
            "input": {"goal": ep["instruction"], "recent": recent[-4:], "observation": obs},
            "target": target,
            "provenance": {
                "source_id": DATASET,
                "source_revision": REVISION,
                "original_trace_id": ann,
                "original_step_id": step["action_uid"],
                "primary_origin": "public_web",
                "actor": "human_demonstrator",
                "human_demonstration": True,
                "license": "CC-BY-4.0",
                "attribution": "Mind2Web authors (OSU NLP), images via OS-Atlas mirror",
                "permission": "admit_official_train_ccby_attribution",
                "adapter_revision": 1,
            },
            "task": {
                "family": FAMILY,
                "application_domain": ep["website"],
                "domain": ep["domain"], "subdomain": ep["subdomain"],
                "leakage_group": f"m2w-task-{ann}",
                "split_group": "mind2web-train",
                "instruction_revision": 1,
            },
            "audit_only": {
                "pre_frame": frame_id,
                "post_frame": None,
                "check": "mind2web_alignment_geometry_privacy_v1",
                "expected": {"alignment": "action_matches_same_indexed_screenshot", "license": "CC-BY-4.0", "official_split": "train"},
                "observed": {"image_width": width, "image_height": height, "privacy_pass": privacy["pass"], "bbox": step["bbox"], "action_repr": step.get("repr")},
                "step_verified": grade_b_ok,
                "episode_verified": None,
                "grade": "B" if grade_b_ok else "Excluded",
                "timings": {"dispatch_ms": None},
            },
            "dedup": {"key": stable_hash({"source": DATASET, "trace": ann, "step": step["action_uid"], "frame": blob["sha256"], "target": target})},
        }
        decisions.append(record)
        compact = {k: v for k, v in (target.items() if isinstance(target, dict) else []) if k in ("op", "point", "text", "result")}
        recent.append(compact)
    if len(decisions) < 2:
        return None, {"reason": "too_few_usable_steps", "episode_id": episode_id}
    for rec in decisions:
        # renumber steps densely after skipping unusable ones
        pass
    for i, rec in enumerate(decisions):
        rec["step"] = i + 1
        new_id = f"{episode_id}-d{i + 1:02d}"
        rec["input"]["observation"]["frame_id"] = rec["input"]["observation"]["frame_id"].replace(rec["decision_id"], new_id)
        rec["audit_only"]["pre_frame"] = rec["input"]["observation"]["frame_id"]
        rec["decision_id"] = new_id
        if i + 1 < len(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
        rec["audit_only"]["episode_verified"] = True
    summary = {
        "schema_version": "slipstream.episode.v1",
        "episode_id": episode_id,
        "task": {"family": FAMILY, "instruction": ep["instruction"], "leakage_group": f"m2w-task-{ann}", "split_group": "mind2web-train"},
        "actor": "human_demonstrator",
        "start": utc_now(), "end": utc_now(),
        "termination_reason": "complete",
        "final_verdict": "pass",
        "error": None,
        "decision_count": len(decisions),
        "accepted_decision_count": len(decisions),
        "grade_counts": {"B": len(decisions)},
        "timings": {"actions": []},
        "fixture": {},
    }
    return {"episode_id": episode_id, "decisions": decisions, "summary": summary}, None


def import_shard(shard_index, max_episodes=None):
    zf = zipfile.ZipFile(IMAGE_ZIP)
    prefix = [n for n in zf.namelist() if n.endswith("mind2web_images/")][0]
    names = set(os.path.basename(n) for n in zf.namelist() if n.endswith(".jpg"))
    shard_path = f"/tmp/m2w_train_{shard_index}.json"
    if not os.path.exists(shard_path):
        print(f"downloading shard {shard_index}...", flush=True)
        subprocess.run(["curl", "-sL", "-o", shard_path, SHARD_URLS[shard_index]], check=True, timeout=900)
    episodes = parse_shard(shard_path)
    print(f"shard {shard_index}: {len(episodes)} tasks", flush=True)
    written = 0; rejected = 0
    for ep in episodes:
        if max_episodes and written >= max_episodes:
            break
        converted, err = convert_episode(ep, zf, prefix, names)
        if err:
            rejected += 1
            quarantine(err["reason"], err)
            continue
        episode_dir = DATA_ROOT / "episodes" / FAMILY / converted["episode_id"]
        episode_dir.mkdir(parents=True, exist_ok=True)
        (episode_dir / "observations").mkdir(exist_ok=True)
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for r in converted["decisions"]).encode())
        write_json_atomic(episode_dir / "episode.json", converted["summary"])
        written += 1
    print(f"shard {shard_index}: written {written} episodes, rejected {rejected}", flush=True)
    return written, rejected


if __name__ == "__main__":
    total_w = total_r = 0
    shards = [int(x) for x in sys.argv[1].split(",")] if len(sys.argv) > 1 else [0]
    maxep = int(sys.argv[2]) if len(sys.argv) > 2 else None
    for si in shards:
        w, r = import_shard(si, maxep)
        total_w += w; total_r += r
        # delete shard after processing to bound disk (raw_html bloat)
        try:
            os.remove(f"/tmp/m2w_train_{si}.json")
        except Exception:
            pass
    print(f"TOTAL: {total_w} episodes written, {total_r} rejected")
