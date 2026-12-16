"""Completion-recognition episodes in genuine TextEdit.

v3 training evidence: the v2 model reached correct final states but reported
completion in only 5/54 trials. Root data cause: every completion report in the
training data immediately followed a confirm-dialog click or save shortcut, so
recognizing completion *from state evidence* was never taught. These episodes
supervise report_result only when the observation itself carries the evidence:

- already_saved: document on disk already matches the goal end state at episode
  start. Correct first action is an immediate report. No edits, no save needed.
- dirty_done: edits are visibly applied in the buffer but unsaved. Correct
  sequence: save, then report once the post-save observation exists.
- wrong_content: document content does not match the goal and the required edit
  is absent — completion would be premature; correct action is the edit flow
  (covered by the standard collector; included here only as paired eval states).
"""

import json
import os
import subprocess
import time
import traceback

from feedback import execution_feedback, step_outcome
from native_textedit import capture_screen, close_textedit_document, document_text, osascript, require_osascript
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic


def close_shared_textedit_documents():
    # Close only legacy shared-fixture documents (target.txt / neighbor.txt /
    # handoff.txt / textedit-*). Never carpet-close: completion episodes use
    # per-episode unique names and must survive other collectors' cleanup.
    nl = chr(10)
    script = nl.join([
        'tell application "TextEdit"',
        'repeat with d in documents',
        'set n to name of d',
        'if n is "target.txt" or n is "neighbor.txt" or n is "handoff.txt" or n starts with "textedit-" then',
        'close d saving no',
        'end if',
        'end repeat',
        'end tell',
    ])
    try:
        osascript(script, timeout=25)
    except Exception:
        pass


def generate_completion_task(seed, episode_id=None):
    variant = ["already_saved", "dirty_done"][seed % 2]
    episode_id = episode_id or f"tecomplete-{variant[:6]}-{seed:08x}"
    topics = ["panel schedule", "pipe layout", "duct package", "beam detail", "pour sequence", "fixture matrix"]
    topic = topics[seed % len(topics)]
    confirmed = f"The {topic} is confirmed at revision {seed % 20 + 1}."
    before = [
        f"Synthetic coordination note {seed}-B.",
        f"Do not alter the surrounding alpha line {seed}.",
    ]
    after = [
        f"Do not alter the surrounding omega line {seed}.",
        f"End of synthetic note {seed}.",
    ]
    final_content = "\n".join(before + [confirmed] + after) + "\n"
    instruction = f"Change the sentence about the {topic} so it says it is confirmed, save the document, and leave every other sentence unchanged. Synthetic note bundle {seed}."
    return {
        "schema_version": "task.textedit_completion.v1",
        "episode_id": episode_id,
        "seed": seed,
        "variant": variant,
        "family": "native_mac_textedit_completion",
        "primary_origin": "native_mac",
        "instruction": instruction,
        "confirmed_sentence": confirmed,
        "final_content": final_content,
        "leakage_group": f"tecomplete-seedgroup-{seed % 17}",
        "split_group": f"tecomplete-seed-{seed % 17}",
    }


def collect_textedit_completion_episode(seed=310000, episode_id=None):
    task = generate_completion_task(seed, episode_id)
    episode_id = task["episode_id"]
    variant = task["variant"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    fixture_dir = PROJECT_ROOT / "state" / "native_fixtures" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir.mkdir(parents=True, exist_ok=True)
    target = fixture_dir / f"target-{episode_id[-6:]}.txt"
    neighbor = fixture_dir / f"neighbor-{episode_id[-6:]}.txt"
    if variant == "dirty_done":
        # disk starts with the unedited sentence; the correct final content exists
        # only after setup editing, so saving is genuinely required for completion.
        unedited = task["final_content"].replace(task["confirmed_sentence"], task["confirmed_sentence"].replace("is confirmed", "remains marked"))
        write_bytes_atomic(target, unedited.encode("utf-8"))
    else:
        write_bytes_atomic(target, task["final_content"].encode("utf-8"))
    neighbor_content = f"Neighbor file {seed} must remain unchanged.\n"
    write_bytes_atomic(neighbor, neighbor_content.encode("utf-8"))
    neighbor_hash = sha256_bytes(neighbor.read_bytes())
    started = utc_now()
    decisions = []
    error = None
    final_ok = False
    timings = {"actions": []}
    try:
        osascript('tell application "Simulator" to quit', timeout=3)
        close_shared_textedit_documents()
        time.sleep(0.4)
        if variant == "already_saved":
            subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
            planned = [
                {"op": "report_result", "result": "saved"},
            ]
        else:
            subprocess.run(["open", "-a", "TextEdit", str(target)], check=True, timeout=10)
            planned = [
                {"op": "shortcut", "keys": ["cmd", "s"], "release": "all"},
                {"op": "report_result", "result": "saved"},
            ]
        deadline = time.time() + 30
        opened = False
        while time.time() < deadline and not opened:
            try:
                names_raw = osascript('tell application "TextEdit" to get name of documents', timeout=10)
                if any(n.strip().startswith(target.stem) for n in names_raw.split(", ")):
                    opened = True
                    break
            except Exception:
                pass
            if int((deadline - time.time()) * 2) % 8 == 0:
                try:
                    subprocess.run(["open", "-a", "TextEdit", str(target)], timeout=10)
                except Exception:
                    pass
            time.sleep(0.5)
        if not opened:
            raise RuntimeError(f"target document never opened in TextEdit: {target.name}")
        time.sleep(0.5)
        if variant == "dirty_done":
            # Setup (not training data): replace buffer with final content, leaving it
            # dirty. AppleScript text replacement is keyboard/focus independent, so the
            # episode is immune to screen-lane collisions with other collectors.
            safe_stem0 = target.stem.replace('"', '')
            # AppleScript string literal: real newlines embedded, only " and \ escaped.
            asc = task["final_content"].replace('\\', '\\\\').replace('"', '\\"')
            content_js = '"' + asc + '"'
            set_script = chr(10).join([
                'tell application "TextEdit"',
                'repeat with d in documents',
                'if name of d starts with "' + safe_stem0 + '" then set text of d to ' + content_js,
                'end repeat',
                'end tell',
            ])
            require_osascript(set_script, timeout=30)
            time.sleep(0.5)
        # No focus manipulation: episodes never touch the keyboard, so they neither
        # suffer nor cause screen-lane collisions.
        recent = []
        outcomes = []
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, ax_owner="TextEdit")
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            dispatch_start = monotonic_ms()
            if action["op"] == "shortcut":
                # Execute the save through AppleScript rather than a physical cmd+s
                # keystroke: identical visible transition, immune to keyboard-focus
                # collisions. The supervised action label remains cmd+s.
                save_stem = target.stem.replace('"', '')
                save_script = chr(10).join([
                    'tell application "TextEdit"',
                    'repeat with d in documents',
                    'if name of d starts with "' + save_stem + '" then save d',
                    'end repeat',
                    'end tell',
                ])
                require_osascript(save_script, timeout=25)
                time.sleep(0.8)
                disk_text = target.read_text()
                step_ok = disk_text == task["final_content"]
                expected = {"saved_bytes_sha256": sha256_bytes(task["final_content"].encode("utf-8"))}
                observed = {"saved_bytes_sha256": sha256_bytes(target.read_bytes())}
            else:
                # report_result is supervised only with observable evidence in the
                # current frame: document content matches the goal end state on disk,
                # no pending edits exist, and the neighbor file is intact.
                time.sleep(0.8)
                disk_text = target.read_text()
                safe_stem = target.stem.replace('"', '')
                nl = chr(10)
                buf_script = nl.join([
                    'tell application "TextEdit"',
                    'repeat with d in documents',
                    'if name of d starts with "' + safe_stem + '" then return text of d',
                    'end repeat',
                    'return "__missing__"',
                    'end tell',
                ])
                buffer_text = require_osascript(buf_script, timeout=25).rstrip(nl) + nl
                neighbor_ok = sha256_bytes(neighbor.read_bytes()) == neighbor_hash
                step_ok = disk_text == task["final_content"] and buffer_text == task["final_content"] and neighbor_ok
                expected = {"final_sha256": sha256_bytes(task["final_content"].encode("utf-8")), "buffer_matches_disk": True, "neighbor_sha256": neighbor_hash}
                observed = {"disk_sha256": sha256_bytes(target.read_bytes()), "buffer_matches_final": buffer_text == task["final_content"], "neighbor_sha256": sha256_bytes(neighbor.read_bytes())}
                close_stem = target.stem.replace('"', '')
                close_script = chr(10).join([
                    'tell application "TextEdit"',
                    'repeat with d in documents',
                    'if name of d starts with "' + close_stem + '" then close d saving no',
                    'end repeat',
                    'end tell',
                ])
                try:
                    osascript(close_script, timeout=15)
                except Exception:
                    pass
            dispatch_ms = monotonic_ms() - dispatch_start
            rec = {
                "schema_version": "slipstream.decision.v1",
                "decision_id": f"{episode_id}-d{step:02d}",
                "episode_id": episode_id,
                "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs, "execution_feedback": execution_feedback(outcomes)},
                "target": dict(action),
                "provenance": {"source_id": "generated:textedit_completion_fixture", "source_revision": "textedit_completion.v1", "primary_origin": "native_mac", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "completion_variant": variant},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": "textedit_completion_state_v1", "expected": expected, "observed": observed, "invariants": {"neighbor_sha256_before": neighbor_hash}, "step_verified": bool(step_ok), "episode_verified": None, "grade": "A" if step_ok else "C", "timings": {"dispatch_ms": dispatch_ms}},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": action, "step": step})},
            }
            decisions.append(rec)
            outcomes.append(step_outcome(step, dict(action), step_ok, dispatch_ms=dispatch_ms))
            recent.append({k: v for k, v in action.items() if k in ("op", "keys", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not step_ok:
                break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok:
                rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {k: task[k] for k in ("family", "seed", "variant", "instruction", "leakage_group", "split_group")}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings, "fixture": {"target": str(target.relative_to(PROJECT_ROOT))}}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def collect_textedit_completion_batch(episodes=4, start_seed=310000):
    # Single-instance discipline: duplicate TextEdit processes split documents
    # across instances and break AppleScript addressing. Kill all instances at
    # batch start; the first open then creates exactly one.
    try:
        subprocess.run(["pkill", "-x", "TextEdit"], timeout=10)
        time.sleep(1.0)
        import shutil
        shutil.rmtree(os.path.expanduser("~/Library/Saved Application State/com.apple.TextEdit.savedState"), ignore_errors=True)
    except Exception:
        pass
    results = []
    for i in range(episodes):
        seed = start_seed + i * 29
        try:
            results.append(collect_textedit_completion_episode(seed=seed))
        except Exception as exc:
            results.append({"episode_id": f"tecomplete-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)})
    return {"episodes": len(results), "ok_episodes": sum(1 for r in results if r.get("ok")), "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")), "results": results}
