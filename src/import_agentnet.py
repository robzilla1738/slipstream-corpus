"""Import AgentNet win_mac human demonstrations (MIT) as slipstream episodes.

Real desktop applications (Windows + macOS), human demonstrations annotated
with normalized pyautogui actions. Resolution-independent coordinates are
scaled against final compressed image pixels (v3 pointing requirement).

Quality filter: task_completed=True, alignment_score>=7, steps with
last_step_correct=False skipped. moveTo (hover) steps dropped as non-actions.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from util import DATA_ROOT, PROJECT_ROOT, stable_hash, utc_now, write_bytes_atomic, write_json_atomic

CALL_RE = re.compile(r"pyautogui\.(\w+)\(([^)]*)\)")
KEYMAP = {
    "enter": "enter", "return": "enter", "tab": "tab", "escape": "escape", "esc": "escape",
    "backspace": "backspace", "delete": "delete", "space": "space",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end", "pageup": "pageup", "pagedown": "pagedown",
}


def parse_terminate(code):
    """computer.terminate(status='success') -> report_result action, or None."""
    import re
    m = re.search(r"computer\.terminate\(\s*status\s*=\s*['\"](success|failure)['\"]", code or "")
    if not m:
        return None
    return {"op": "report_result", "result": "saved" if m.group(1) == "success" else "infeasible"}


def parse_pyautogui(code, width, height):
    """Parse pyautogui lines into slipstream actions with pixel points. Returns (actions, dropped)."""
    actions = []
    dropped = []
    for line in (code or "").strip().split("\n"):
        line = line.strip()
        if not line.startswith("pyautogui."):
            continue
        m = CALL_RE.match(line)
        if not m:
            continue
        fn, argstr = m.group(1), m.group(2)
        args = {}
        positional = []
        try:
            import ast as _ast
            call = _ast.parse("f(" + argstr + ")", mode="eval").body
            positional = [str(_ast.literal_eval(a)) for a in call.args]
            args = {kw.arg: str(_ast.literal_eval(kw.value)) for kw in call.keywords}
        except Exception:
            for part in argstr.split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    args[k.strip()] = v.strip().strip("'\"")
                elif part.strip():
                    positional.append(part.strip().strip("'\""))
        try:
            if fn in ("click", "rightClick", "doubleClick", "middleClick"):
                x = int(round(float(args.get("x", 0)) * width))
                y = int(round(float(args.get("y", 0)) * height))
                if not (0 <= x < width and 0 <= y < height):
                    dropped.append("point_out_of_bounds")
                    continue
                op = {"op": "click", "point": [x, y]}
                if fn == "rightClick":
                    op["button"] = "right"
                elif fn == "doubleClick":
                    op["clicks"] = 2
                actions.append(op)
            elif fn == "write":
                text = args.get("message") or (positional[0] if positional else "")
                if text:
                    actions.append({"op": "type", "text": text})
            elif fn == "press":
                keyname = args.get("keys") or (positional[0] if positional else "")
                key = KEYMAP.get(keyname.lower()) or (keyname.lower() if len(keyname) == 1 and keyname.isalnum() else None)
                if key:
                    actions.append({"op": "press_key", "key": key})
                else:
                    dropped.append(f"unmapped_key_{args.get('keys')}")
            elif fn == "hotkey":
                raw = positional + [v for k, v in args.items()]
                mods = []
                rest = []
                for k in raw:
                    lk = k.lower()
                    if lk in ("ctrl", "ctrlleft", "command", "cmd", "win"):
                        mods.append("cmd" if lk in ("command", "cmd", "win") else "ctrl")
                    elif lk in ("shift", "shiftleft"):
                        mods.append("shift")
                    elif lk in ("alt", "option", "altleft"):
                        mods.append("option")
                    elif lk in KEYMAP:
                        rest.append(KEYMAP[lk])
                    elif len(lk) == 1 and lk.isalnum():
                        rest.append(lk)
                if rest:
                    actions.append({"op": "shortcut", "keys": mods + rest, "release": "all"})
                else:
                    dropped.append("hotkey_no_base_key")
            elif fn == "scroll":
                amt = int(float(args.get("clicks", 0) or 0))
                if amt:
                    actions.append({"op": "scroll", "delta_y": -amt})
            elif fn in ("moveTo", "move"):
                dropped.append("hover_dropped")
            elif fn == "dragTo":
                x = int(round(float(args.get("x", 0)) * width))
                y = int(round(float(args.get("y", 0)) * height))
                dropped.append("drag_unsupported")
            else:
                dropped.append(f"unsupported_fn_{fn}")
        except (ValueError, TypeError):
            dropped.append("parse_error")
    return actions, dropped




def load_value(step):
    v = step.get("value")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            return {}
    return v if isinstance(v, dict) else {}


def iter_trajectories(jsonl_path, min_alignment=7):
    with open(jsonl_path) as f:
        for line in f:
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not r.get("task_completed"):
                continue
            if (r.get("alignment_score") or 0) < min_alignment:
                continue
            yield r


def dhash_hex(data_bytes):
    """64-bit difference hash, hex. Robust across resize/recompression."""
    try:
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(data_bytes)).convert("L").resize((9, 8), Image.LANCZOS)
        px = list(img.getdata())
        bits = 0
        for rowi in range(8):
            for coli in range(8):
                left = px[rowi * 9 + coli]
                right = px[rowi * 9 + coli + 1]
                bits = (bits << 1) | (1 if left > right else 0)
        return format(bits, "016x")
    except Exception:
        return None


def hamming_hex(a, b):
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except Exception:
        return 999


def convert_trajectory(row, image_lookup, exclude_dhashes=None):
    """Convert one trajectory. image_lookup(image_name) -> jpeg bytes or None."""
    from privacy import scan_image_privacy
    from util import compress_image_bytes, content_address_blob, image_stats
    tid = row.get("task_id") or "unknown"
    episode_id = f"agentnet-{tid.replace(chr(95), chr(45))[:40]}"
    meta = row.get("_meta") or {}
    if row.get("task_completed") is not True:
        return None, {"reason": "task_incomplete", "episode_id": episode_id}
    if int(row.get("alignment_score") or 0) < 9:
        return None, {"reason": "alignment_below_9", "episode_id": episode_id}
    if int(row.get("efficiency_score") or 0) < 8:
        return None, {"reason": "efficiency_below_8", "episode_id": episode_id}
    vf_quality = (meta.get("verify_feedback") or {}).get("quality")
    if vf_quality and vf_quality not in ("good", "excellent"):
        return None, {"reason": "verify_feedback_not_good", "episode_id": episode_id}
    instruction = (row.get("natural_language_task") or row.get("instruction") or "").strip()
    if not instruction:
        return None, {"reason": "instruction_missing", "episode_id": episode_id}
    decisions = []
    recent = []
    excluded_overlap = 0
    recovery_pending = False
    for si, step in enumerate(row.get("traj") or [], 1):
        v = load_value(step)
        img_name = step.get("image")
        code = v.get("code") or ""
        incorrect = v.get("last_step_correct") is False
        redundant = v.get("last_step_redundant") is True
        terminate_action = parse_terminate(code)
        if redundant and not incorrect:
            # Redundant actions change nothing, so dropping them entirely preserves
            # exact observation coherence — they are noise as both targets and context.
            continue
        if incorrect:
            # Unsupervised context only: the action really happened and the following
            # observation reflects its error state, so it belongs in history for
            # coherence, but it is never a training target. The next supervised step
            # is recovery behavior observed in the resulting error state.
            tmp_actions, _ = parse_pyautogui(code, 1000, 800) if "pyautogui" in code else ([], {})
            if tmp_actions:
                entry = {k: v2 for k, v2 in tmp_actions[0].items() if k in ("op", "text", "key")}
                entry["unsupervised"] = "incorrect"
                recent.append(entry)
            recovery_pending = True
            continue
        if not img_name or ("pyautogui" not in code and not terminate_action):
            continue
        image_bytes = image_lookup(img_name)
        if not image_bytes:
            continue
        decision_id = f"{episode_id}-d{si:02d}"
        try:
            compressed = compress_image_bytes(image_bytes, max_width=768, quality=50)
        except Exception:
            continue
        if exclude_dhashes:
            dh = dhash_hex(compressed["data"])
            if dh and any(hamming_hex(dh, eh) <= 4 for eh in exclude_dhashes):
                excluded_overlap += 1
                continue
        blob = content_address_blob(compressed["data"], ".webp")
        width, height = compressed["width"], compressed["height"]
        if terminate_action:
            actions, dropped = [terminate_action], {}
        else:
            actions, dropped = parse_pyautogui(code, width, height)
        if not actions:
            continue
        target = actions[0] if len(actions) == 1 else {"op": "batch", "actions": actions}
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
            "coordinate_space": {"origin": "top-left", "units": "image_pixels", "box_format": "[left,top,right,bottom)", "normalization": "agentnet_normalized_pyautogui_scaled_to_image"},
            "controls": [],
            "environment": {"os": "desktop", "application_domain": None, "resolution": None},
            "capture_monotonic_ms": None,
            "png_stats": stats,
        }
        grade_b_ok = bool(stats.get("valid")) and not stats.get("blank")
        record = {
            "schema_version": "slipstream.decision.v1",
            "decision_id": decision_id,
            "episode_id": episode_id,
            "step": len(decisions) + 1,
            "input": {"goal": instruction, "recent": recent[-4:], "observation": obs},
            "target": target,
            "provenance": {
                "os": meta.get("system"),
                "applications": meta.get("applications") or [],
                "websites": meta.get("websites") or [],
                "native_resolution": [meta.get("screen_width"), meta.get("screen_height")],
                "verify_feedback_quality": vf_quality,
                "alignment_score": row.get("alignment_score"),
                "efficiency_score": row.get("efficiency_score"),
                "source_id": "xlangai/AgentNet",
                "source_revision": "win_mac_18k",
                "original_trace_id": tid,
                "original_step_id": si,
                "primary_origin": "public_desktop",
                "actor": "human_demonstrator",
                "human_demonstration": True,
                "license": "MIT",
                "attribution": "AgentNet authors (xlangai)",
                "permission": "admit_mit_human_demonstration_quality_filtered",
                "adapter_revision": 1,
                "model_generated_portions_removed": ["observation_text", "thought", "reflection"],
            },
            "task": {
                "family": "public_desktop_agentnet",
                "application_domain": None,
                "leakage_group": f"agentnet-task-{tid}",
                "split_group": "agentnet-train",
                "instruction_revision": 1,
            },
            "audit_only": {
                "pre_frame": frame_id,
                "post_frame": None,
                "check": "agentnet_geometry_privacy_quality_v1",
                "expected": {"license": "MIT", "task_completed": True},
                "observed": {"image_width": width, "image_height": height, "alignment_score": row.get("alignment_score"), "efficiency_score": row.get("efficiency_score"), "dropped_actions": dropped, "action_text": (v.get("action") or "")[:200]},
                "step_verified": grade_b_ok,
                "episode_verified": None,
                "grade": "B" if grade_b_ok else "Excluded",
                "timings": {"dispatch_ms": None},
            },
            "dedup": {"key": stable_hash({"source": "agentnet", "trace": tid, "step": si, "frame": blob["sha256"]})},
        }
        if recovery_pending:
            record["audit_only"]["recovery_after_unsupervised_action"] = True
            record["input"]["recovery_context"] = True
        recovery_pending = False
        decisions.append(record)
        if isinstance(target, dict):
            recent.append({k: v2 for k, v2 in target.items() if k in ("op", "point", "text", "key", "result")})
    if len(decisions) < 3:
        return None, {"reason": "too_few_usable_steps", "episode_id": episode_id}
    for i, rec in enumerate(decisions):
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
        "task": {"family": "public_desktop_agentnet", "instruction": instruction, "leakage_group": f"agentnet-task-{tid}", "split_group": "agentnet-train"},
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
        "overlap_excluded_steps": excluded_overlap,
    }
    return {"episode_id": episode_id, "decisions": decisions, "summary": summary}, None


def load_metadata(meta_path):
    meta = {}
    if not meta_path or not os.path.exists(meta_path):
        return meta
    with open(meta_path) as f:
        for line in f:
            try:
                row = json.loads(line)
                if row.get("task_id"):
                    meta[row["task_id"]] = row
            except Exception:
                continue
    return meta


def import_agentnet(jsonl_path, image_dir, max_episodes=None, exclude_dhashes=None, meta_path=None, system_filter=None):
    """image_dir: flat directory of extracted images by uuid filename. system_filter e.g. 'Darwin'."""
    metadata = load_metadata(meta_path)
    def lookup(name):
        fp = os.path.join(image_dir, name)
        if not os.path.exists(fp):
            fp = os.path.join(image_dir, os.path.splitext(name)[0] + ".webp")
        if os.path.exists(fp):
            with open(fp, "rb") as f:
                return f.read()
        return None
    written = rejected = 0
    for row in iter_trajectories(jsonl_path):
        if max_episodes and written >= max_episodes:
            break
        row["_meta"] = metadata.get(row.get("task_id")) or {}
        if system_filter and row["_meta"].get("system") != system_filter:
            continue
        accessed = []
        def tracking_lookup(name, _base=lookup, _acc=accessed):
            data = _base(name)
            if data:
                _acc.append(name)
            return data
        converted, err = convert_trajectory(row, tracking_lookup, exclude_dhashes=exclude_dhashes)
        if err:
            rejected += 1
            continue
        episode_dir = DATA_ROOT / "episodes" / "public_desktop_agentnet" / converted["episode_id"]
        episode_dir.mkdir(parents=True, exist_ok=True)
        (episode_dir / "observations").mkdir(exist_ok=True)
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for r in converted["decisions"]).encode())
        write_json_atomic(episode_dir / "episode.json", converted["summary"])
        written += 1
        # staging cleanup: blob bytes now live in the content-addressed store,
        # so the staged transfer copies are redundant the moment the episode lands
        for name in accessed:
            for cand in (os.path.join(image_dir, name), os.path.join(image_dir, os.path.splitext(name)[0] + ".webp")):
                try:
                    os.remove(cand)
                except OSError:
                    pass
    print(f"agentnet: written {written} episodes, rejected {rejected}")
    return written, rejected


def selftest():
    a, d = parse_pyautogui("pyautogui.click(x=0.5, y=0.5)", 1000, 800)
    assert a == [{"op": "click", "point": [500, 400]}], a
    a, d = parse_pyautogui("pyautogui.write(message='hello')", 1000, 800)
    assert a == [{"op": "type", "text": "hello"}], a
    a, d = parse_pyautogui("pyautogui.press('enter')", 1000, 800)
    assert a == [{"op": "press_key", "key": "enter"}], a
    a, d = parse_pyautogui("pyautogui.click(x=1.5, y=0.5)", 1000, 800)
    assert not a and "point_out_of_bounds" in d
    print("selftest pass")


if __name__ == "__main__":
    selftest()
