import json
import random
import subprocess
import time
import traceback
from pathlib import Path

from util import (
    DATA_ROOT,
    PROJECT_ROOT,
    compress_image_bytes,
    content_address_blob,
    monotonic_ms,
    image_stats,
    sha256_bytes,
    stable_hash,
    utc_now,
    write_bytes_atomic,
    write_json_atomic,
)


def osascript(script: str, timeout=10):
    proc = subprocess.run(["osascript"], input=script.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return {"returncode": proc.returncode, "stdout": proc.stdout.decode("utf-8", "replace"), "stderr": proc.stderr.decode("utf-8", "replace")}


def require_osascript(script: str, timeout=10):
    result = osascript(script, timeout)
    if result["returncode"] != 0:
        raise RuntimeError(result["stderr"].strip() or "osascript failed")
    return result["stdout"]


def capture_screen(episode_dir, episode_id, step):
    out = episode_dir / "capture.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(out)], check=True, timeout=10)
    data = out.read_bytes()
    out.unlink()
    try:
        compressed = compress_image_bytes(data, max_width=768, quality=50)
        data = compressed["data"]
        ext = ".webp"
    except Exception:
        compressed = None
        ext = ".png"
    blob = content_address_blob(data, ext)
    frame_id = f"{episode_id}-native-f{step:02d}-{blob['sha256'][:10]}"
    path = PROJECT_ROOT / blob["path"]
    stats = image_stats(path)
    return {
        "frame_id": frame_id,
        "image": blob["path"],
        "image_sha256": blob["sha256"],
        "size_px": [stats.get("width"), stats.get("height")],
        "source_size_px": [compressed["source_width"], compressed["source_height"]] if compressed else [stats.get("width"), stats.get("height")],
        "storage_format": compressed["format"] if compressed else "PNG",
        "pixel_density": 2 if (compressed["source_width"] if compressed else stats.get("width", 0)) > 1600 else 1,
        "coordinate_space": {"origin": "top-left", "units": "image_pixels", "display": "primary", "box_format": "[left,top,right,bottom)"},
        "controls": [],
        "capture_monotonic_ms": monotonic_ms(),
        "png_stats": stats,
    }


def generate_textedit_task(seed: int, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"textedit-{seed:08x}"
    topics = ["panel schedule", "pipe layout", "duct package", "beam detail", "pour sequence", "fixture matrix"]
    topic = topics[seed % len(topics)]
    old = f"The {topic} remains marked for revision {seed % 20 + 1}."
    new = f"The {topic} is confirmed at revision {seed % 20 + 1}."
    before = [
        f"Synthetic coordination note {seed}-A.",
        f"Do not alter the surrounding alpha line {seed}.",
    ]
    after = [
        f"Do not alter the surrounding omega line {seed}.",
        f"End of synthetic note {seed}.",
    ]
    content = "\n".join(before + [old] + after) + "\n"
    expected = "\n".join(before + [new] + after) + "\n"
    return {
        "schema_version": "task.native_textedit.v1",
        "episode_id": episode_id,
        "seed": seed,
        "family": "native_mac_textedit_documents",
        "primary_origin": "native_mac",
        "instruction": f"Change the sentence about the {topic} so it says it is confirmed, save the document, and leave every other sentence unchanged. Synthetic note bundle {seed}.",
        "old_sentence": old,
        "new_sentence": new,
        "initial_content": content,
        "expected_content": expected,
        "leakage_group": f"textedit-seedgroup-{seed % 19}",
        "split_group": f"textedit-seed-{seed % 19}",
    }


def document_text():
    return require_osascript('tell application "TextEdit" to get text of front document', timeout=10).rstrip("\n") + "\n"


def close_textedit_document(filename):
    safe = filename.replace('\\', '\\\\').replace('"', '\\"')
    osascript(f'tell application "TextEdit" to close (every document whose name is "{safe}") saving no', timeout=5)


def collect_textedit_episode(seed=7000, episode_id=None):
    task = generate_textedit_task(seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / "native_mac_textedit_documents" / episode_id
    fixture_dir = PROJECT_ROOT / "state" / "native_fixtures" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir.mkdir(parents=True, exist_ok=True)
    target = fixture_dir / "target.txt"
    neighbor = fixture_dir / "neighbor.txt"
    neighbor_content = f"Neighbor file {seed} must remain unchanged.\n"
    write_bytes_atomic(target, task["initial_content"].encode("utf-8"))
    write_bytes_atomic(neighbor, neighbor_content.encode("utf-8"))
    neighbor_hash_before = sha256_bytes(neighbor.read_bytes())
    started = utc_now()
    decisions = []
    final_ok = False
    error = None
    timings = {"actions": []}
    try:
        # Keep synthetic target foregrounded and remove unrelated simulator interference known to exist on fresh VMs.
        osascript('tell application "Simulator" to quit', timeout=3)
        subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
        time.sleep(1.5)
        require_osascript('tell application "System Events" to tell process "TextEdit" to set frontmost to true', timeout=5)
        time.sleep(0.4)
        planned = [
            {"op": "replace_text", "find": task["old_sentence"], "text": task["new_sentence"]},
            {"op": "shortcut", "keys": ["cmd", "s"]},
            {"op": "report_result", "result": "saved"},
        ]
        recent = []
        reopened_proof = None
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step)
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "replace_text":
                script = f'''
tell application "System Events" to tell process "TextEdit" to set frontmost to true
delay 0.2
tell application "System Events"
  keystroke "f" using command down
  delay 0.45
  keystroke {json.dumps(action["find"])}
  delay 0.45
  key code 36
  delay 0.4
  key code 53
  delay 0.4
  keystroke {json.dumps(action["text"])}
end tell
'''
                require_osascript(script, timeout=15)
                time.sleep(0.4)
                observed_text = document_text()
                step_ok = observed_text == task["expected_content"]
                expected = {"document_text": task["expected_content"]}
                observed = {"document_text": observed_text}
            elif action["op"] == "shortcut":
                require_osascript('tell application "System Events" to keystroke "s" using command down', timeout=5)
                time.sleep(0.8)
                disk_text = target.read_text()
                step_ok = disk_text == task["expected_content"]
                expected = {"saved_bytes_sha256": sha256_bytes(task["expected_content"].encode("utf-8"))}
                observed = {"saved_bytes_sha256": sha256_bytes(target.read_bytes())}
            else:
                # Independent final proof: close and reopen the exact synthetic file, then compare bytes and neighbor integrity.
                close_textedit_document(target.name)
                time.sleep(0.6)
                subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
                time.sleep(0.8)
                disk_text = target.read_text()
                neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash_before
                step_ok = disk_text == task["expected_content"] and neighbor_ok
                expected = {"reopened_content_sha256": sha256_bytes(task["expected_content"].encode("utf-8")), "neighbor_sha256": neighbor_hash_before}
                observed = {"reopened_content_sha256": sha256_bytes(target.read_bytes()), "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
                reopened_proof = {"expected": expected, "observed": observed, "ok": step_ok}
            dispatch_ms = monotonic_ms() - dispatch_start
            target_repr = dict(action)
            decision_id = f"{episode_id}-d{step:02d}"
            record = {
                "schema_version": "slipstream.decision.v1",
                "decision_id": decision_id,
                "episode_id": episode_id,
                "step": step,
                "input": {
                    "goal": task["instruction"],
                    "recent": recent[-4:],
                    "observation": obs,
                },
                "target": target_repr,
                "provenance": {
                    "source_id": "generated:native_textedit_fixture",
                    "source_revision": "native_textedit.v1",
                    "primary_origin": "native_mac",
                    "actor": "scripted_expert",
                    "synthetic": True,
                    "human_demonstration": False,
                    "permission": "original_generated_fixture",
                },
                "task": {
                    "family": task["family"],
                    "seed": seed,
                    "leakage_group": task["leakage_group"],
                    "split_group": task["split_group"],
                    "instruction_revision": 1,
                },
                "audit_only": {
                    "pre_frame": obs["frame_id"],
                    "post_frame": None,
                    "check": "textedit_document_state_v1",
                    "expected": expected,
                    "observed": observed,
                    "invariants": {"neighbor_sha256_before": neighbor_hash_before},
                    "step_verified": bool(step_ok),
                    "episode_verified": None,
                    "grade": "A" if step_ok else "C",
                    "timings": {"dispatch_ms": dispatch_ms},
                },
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target_repr, "step": step})},
            }
            decisions.append(record)
            recent.append({k: v for k, v in target_repr.items() if k in ("op", "keys", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not step_ok:
                break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            if i + 1 < len(decisions):
                rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    ended = utc_now()
    if decisions:
        payload = "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode("utf-8")
        write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
    summary = {
        "schema_version": "slipstream.episode.v1",
        "episode_id": episode_id,
        "task": {k: task[k] for k in ("family", "seed", "instruction", "leakage_group", "split_group")},
        "actor": "scripted_expert",
        "start": started,
        "end": ended,
        "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"),
        "final_verdict": "pass" if final_ok else "fail",
        "error": error,
        "decision_count": len(decisions),
        "accepted_decision_count": len(decisions) if final_ok else 0,
        "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)},
        "timings": timings,
        "fixture": {"target": str(target.relative_to(PROJECT_ROOT)), "neighbor": str(neighbor.relative_to(PROJECT_ROOT))},
        "reopened_proof": reopened_proof if 'reopened_proof' in locals() else None,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}
