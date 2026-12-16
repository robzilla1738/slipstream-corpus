import json
import random
import subprocess
import time
import traceback
from pathlib import Path

from feedback import execution_feedback, step_outcome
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


def window_capture_info(owner):
    helper = PROJECT_ROOT / "state" / "bin" / "windowinfo"
    source = PROJECT_ROOT / "fixtures" / "native" / "windowinfo.swift"
    try:
        if source.exists() and (not helper.exists() or helper.stat().st_mtime < source.stat().st_mtime):
            helper.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["/usr/bin/swiftc", str(source), "-o", str(helper)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        proc = subprocess.run([str(helper), owner], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
        if proc.returncode == 0:
            parts = proc.stdout.decode().strip().split()
            if len(parts) >= 5:
                return {"window_id": parts[0], "bounds": [float(x) for x in parts[1:5]]}
    except Exception:
        pass
    return None


def fast_capture_binary():
    helper = PROJECT_ROOT / "state" / "bin" / "capturewindow"
    source = PROJECT_ROOT / "fixtures" / "native" / "capturewindow.swift"
    try:
        if source.exists() and (not helper.exists() or helper.stat().st_mtime < source.stat().st_mtime):
            helper.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["/usr/bin/swiftc", str(source), "-o", str(helper)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        return helper if helper.exists() else None
    except Exception:
        return None


def capture_screen(episode_dir, episode_id, step, window_owner=None, ax_owner=None, frame_state="settled", frame_state_reason="collector_observed_idle"):
    out = episode_dir / "capture.png"
    window = window_capture_info(window_owner) if window_owner else None
    fast = fast_capture_binary()
    captured = False
    if fast:
        if window:
            x, y, width, height = window["bounds"]
        else:
            x = y = width = height = 0
        cmd = [str(fast), str(x), str(y), str(width), str(height), str(out)]
        if window_owner:
            cmd.append(window_owner)
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        captured = proc.returncode == 0 and out.exists() and out.stat().st_size > 0
    if not captured:
        cmd = ["/usr/sbin/screencapture", "-x"]
        if window:
            cmd.extend(["-l", window["window_id"]])
        cmd.append(str(out))
        subprocess.run(cmd, check=True, timeout=10)
    data = out.read_bytes()
    out.unlink()
    if window:
        # Window-filter captures can include black padding beyond the window
        # bounds; the window itself is anchored at the top-left of the canvas.
        # Crop to the exact window pixel size so coordinates and storage stay tight.
        try:
            import io
            from PIL import Image
            img = Image.open(io.BytesIO(data))
            wl = max(int(round(window["bounds"][2])), 1)
            hl = max(int(round(window["bounds"][3])), 1)
            scale = img.width / wl if wl else 1
            if scale > 1.01 and abs(scale - round(scale)) < 0.05:
                scale = round(scale)
            target_w = min(img.width, int(round(wl * scale)))
            target_h = min(img.height, int(round(hl * scale)))
            if target_w < img.width or target_h < img.height:
                img = img.crop((0, 0, target_w, target_h))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                data = buf.getvalue()
        except Exception:
            pass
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
    obs = {
        "frame_id": frame_id,
        "image": blob["path"],
        "image_sha256": blob["sha256"],
        "size_px": [stats.get("width"), stats.get("height")],
        "source_size_px": [compressed["source_width"], compressed["source_height"]] if compressed else [stats.get("width"), stats.get("height")],
        "storage_format": compressed["format"] if compressed else "PNG",
        "pixel_density": 2 if (compressed["source_width"] if compressed else stats.get("width", 0)) > 1600 else 1,
        "coordinate_space": {"origin": "top-left", "units": "image_pixels", "display": "primary", "box_format": "[left,top,right,bottom)"},
        "capture_window_owner": window_owner if window else None,
        "capture_window_bounds": window["bounds"] if window else None,
        "controls": [],
        "capture_monotonic_ms": monotonic_ms(),
        "png_stats": stats,
    }
    from feedback import annotate_native_observation
    annotate_native_observation(obs, frame_state=frame_state, frame_state_reason=frame_state_reason)
    if ax_owner:
        from axflatten import attach_ax_accessibility
        attach_ax_accessibility(obs, ax_owner, replace_controls=True)
    return obs


def generate_textedit_task(seed: int, episode_id=None):
    rng = random.Random(seed)
    episode_id = episode_id or f"textedit-{seed:08x}"
    topics = ["panel schedule", "pipe layout", "duct package", "beam detail", "pour sequence", "fixture matrix"]
    topic = topics[seed % len(topics)]
    task_type = ["rewrite", "insert_after", "word_change"][seed % 3]
    before = [
        f"Synthetic coordination note {seed}-A.",
        f"Do not alter the surrounding alpha line {seed}.",
    ]
    after = [
        f"Do not alter the surrounding omega line {seed}.",
        f"End of synthetic note {seed}.",
    ]
    if task_type == "insert_after":
        marker = f"The {topic} remains marked for revision {seed % 20 + 1}."
        insertion = f"Inspection for the {topic} completed on shift {(seed % 3) + 1}."
        old = marker
        new = marker + "\n" + insertion
        content = "\n".join(before + [marker] + after) + "\n"
        expected = "\n".join(before + [marker, insertion] + after) + "\n"
        instruction = f"In the synthetic note, insert a new line immediately after the sentence about the {topic}: \"{insertion[:-1]}\" — save the document, and leave every other sentence unchanged. Synthetic note bundle {seed}."
    elif task_type == "word_change":
        status_words = ["pending", "queued", "flagged", "deferred", "held", "open"]
        word = status_words[seed % len(status_words)]
        old = f"The {topic} remains {word} for revision {seed % 20 + 1}."
        new = old.replace(word, "confirmed")
        # find/replace targets only the single status word, not the whole sentence
        old = word
        new = "confirmed"
        full_old = f"The {topic} remains {word} for revision {seed % 20 + 1}."
        full_new = full_old.replace(word, "confirmed")
        content = "\n".join(before + [full_old] + after) + "\n"
        expected = "\n".join(before + [full_new] + after) + "\n"
        instruction = f"In the synthetic note, change the word \"{word}\" in the sentence about the {topic} to \"confirmed\", save the document, and leave every other word unchanged. Synthetic note bundle {seed}."
    else:
        old = f"The {topic} remains marked for revision {seed % 20 + 1}."
        new = f"The {topic} is confirmed at revision {seed % 20 + 1}."
        content = "\n".join(before + [old] + after) + "\n"
        expected = "\n".join(before + [new] + after) + "\n"
        instruction = f"Change the sentence about the {topic} so it says it is confirmed, save the document, and leave every other sentence unchanged. Synthetic note bundle {seed}."
    return {
        "schema_version": "task.native_textedit.v1",
        "episode_id": episode_id,
        "seed": seed,
        "family": "native_mac_textedit_documents",
        "primary_origin": "native_mac",
        "instruction": instruction,
        "task_type": task_type,
        "old_sentence": old,
        "new_sentence": new,
        "initial_content": content,
        "expected_content": expected,
        "leakage_group": f"textedit-seedgroup-{seed % 19}",
        "split_group": f"textedit-seed-{seed % 19}",
    }


def document_text():
    return require_osascript('tell application "TextEdit" to get text of front document', timeout=10).rstrip("\n") + "\n"


def textedit_ax_state():
    # Scan every window: episodes share the TextEdit process, and the find bar may
    # belong to any of them; reading only window 1 mis-detects when windows pile up.
    script = '''tell application "System Events" to tell process "TextEdit"
  set find_open to false
  set find_value to ""
  set selected_text to ""
  repeat with w in windows
    try
      if exists button "Done" of scroll area 1 of w then
        set find_open to true
        try
          set find_value to value of text field 1 of scroll area 1 of w
        end try
      end if
    end try
  end repeat
  repeat with w in windows
    if selected_text is "" then
      try
        set selected_text to value of attribute "AXSelectedText" of text area 1 of scroll area 1 of w
      end try
    end if
  end repeat
  return {find_open:find_open, find_value:find_value, selected_text:selected_text}
end tell'''
    out = require_osascript(script, timeout=25).strip()
    # AppleScript record output is stable enough for the controlled booleans/text:
    # `find_open:true, find_value:x, selected_text:y`. Text values cannot contain
    # top-level `, find_value:` in this synthetic corpus.
    result = {"find_open": False, "find_value": "", "selected_text": ""}
    if out.startswith("find_open:"):
        parts = out.split(", find_value:", 1)
        result["find_open"] = parts[0].endswith("true")
        if len(parts) == 2:
            value, sep, sel = parts[1].partition(", selected_text:")
            result["find_value"] = value
            result["selected_text"] = sel if sep else ""
    return result


def close_textedit_document(filename):
    safe = filename.replace('\\', '\\\\').replace('"', '\\"')
    osascript(f'tell application "TextEdit" to close (every document whose name is "{safe}") saving no', timeout=25)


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
        osascript('tell application "TextEdit"' + chr(10) + 'repeat with d in documents' + chr(10) + 'set n to name of d' + chr(10) + 'if n is "target.txt" or n is "neighbor.txt" or n is "handoff.txt" or n starts with "textedit-" then close d saving no' + chr(10) + 'end if' + chr(10) + 'end repeat' + chr(10) + 'end tell', timeout=25)
        time.sleep(0.4)
        subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
        time.sleep(1.5)
        require_osascript('tell application "System Events" to tell process "TextEdit" to set frontmost to true', timeout=25)
        time.sleep(0.4)
        planned = [
            {"op": "shortcut", "keys": ["cmd", "f"], "release": "all"},
            {"op": "type", "text": task["old_sentence"], "context": "find_field"},
            {"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "press_key", "key": "escape"}]},
            {"op": "type", "text": task["new_sentence"], "context": "document_selection"},
            {"op": "shortcut", "keys": ["cmd", "s"], "release": "all"},
            {"op": "report_result", "result": "saved"},
        ]
        recent = []
        outcomes = []
        reopened_proof = None
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, ax_owner="TextEdit")
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "shortcut" and action["keys"] == ["cmd", "f"]:
                require_osascript('tell application "System Events" to keystroke "f" using command down', timeout=25)
                time.sleep(0.45)
                ax = textedit_ax_state()
                step_ok = ax["find_open"] is True
                expected = {"find_open": True}
                observed = {"find_open": ax["find_open"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "find_field":
                require_osascript('tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=30)
                time.sleep(0.35)
                ax = textedit_ax_state()
                step_ok = ax["find_value"] == action["text"]
                expected = {"find_value": action["text"]}
                observed = {"find_value": ax["find_value"], "ax": ax}
            elif action["op"] == "batch":
                require_osascript('tell application "System Events" to key code 36\ndelay 0.35\ntell application "System Events" to key code 53', timeout=30)
                time.sleep(0.45)
                ax = textedit_ax_state()
                step_ok = ax["selected_text"] == task["old_sentence"]
                expected = {"selected_text": task["old_sentence"]}
                observed = {"selected_text": ax["selected_text"], "ax": ax}
            elif action["op"] == "type" and action.get("context") == "document_selection":
                segments = action["text"].split("\n")
                parts = []
                for si, seg in enumerate(segments):
                    if seg:
                        parts.append('tell application "System Events" to keystroke ' + json.dumps(seg))
                    if si < len(segments) - 1:
                        parts.append('tell application "System Events" to key code 36')
                    if si < len(segments) - 1:
                        parts.append('delay 0.2')
                require_osascript('\n'.join(parts) if parts else 'tell application "System Events" to keystroke ' + json.dumps(action["text"]), timeout=30)
                time.sleep(0.45)
                observed_text = document_text()
                step_ok = observed_text == task["expected_content"]
                expected = {"document_text": task["expected_content"]}
                observed = {"document_text": observed_text}
            elif action["op"] == "shortcut" and action["keys"] == ["cmd", "s"]:
                require_osascript('tell application "System Events" to keystroke "s" using command down', timeout=25)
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
                close_textedit_document(target.name)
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
                    "execution_feedback": execution_feedback(outcomes),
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
            outcomes.append(step_outcome(step, target_repr, step_ok, dispatch_ms=dispatch_ms))
            recent.append({k: v for k, v in target_repr.items() if k in ("op", "keys", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not step_ok:
                break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            if i + 1 < len(decisions):
                rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok:
                rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    ended = utc_now()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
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


def collect_textedit_batch(episodes=3, start_seed=90000):
    results = []
    for i in range(episodes):
        seed = start_seed + i * 31
        try:
            results.append(collect_textedit_episode(seed=seed))
        except Exception as exc:
            results.append({"episode_id": f"textedit-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    return {
        "episodes": len(results),
        "ok_episodes": sum(1 for r in results if r.get("ok")),
        "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")),
        "results": results,
    }
