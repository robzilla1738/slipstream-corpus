"""Construct the exact model input and target. Metadata stays outside the prompt."""

import json
import random
import unicodedata
from collections import Counter

from slipstream import compact


def clean_controls(controls, source):
    unique = []
    for c in controls:
        if source == "nativeops" and ("parent" in c or c["role"] == "window"):
            continue
        if c.get("role") in {
            "menu",
            "menu_item",
            "menu_bar",
            "menu_bar_item",
        } and not c.get("focused"):
            continue
        visible = {k: c[k] for k in ("role", "label", "value") if c.get(k)}
        for k in ("selected", "focused", "disabled"):
            if c.get(k):
                visible[k] = True
        if c.get("enabled") is False:
            visible["disabled"] = True
        if visible.get("value") == visible.get("label"):
            visible.pop("value", None)
        if visible:
            unique.append((c["ref"], visible))
    return unique


def present(controls, seed):
    shuffled = list(controls)
    random.Random(seed).shuffle(shuffled)
    shown = []
    mapping = {}
    reverse = {}
    refs = Counter(k for k, _ in shuffled)
    for i, (old, visible) in enumerate(shuffled, 1):
        new = f"r{i}"
        shown.append(dict(visible, ref=new))
        reverse[new] = old
        if refs[old] == 1:
            mapping[old] = new
    return shown, mapping, reverse


def clean_action(action, size, mapping=None, previous=None):
    out = {
        k: v
        for k, v in action.items()
        if k not in ("ref", "box", "context", "control_key", "edit_index", "actions")
    }
    if "ref" in action:
        out.pop("point", None)
        if mapping is not None:
            if action["ref"] not in mapping:
                raise ValueError("unresolved_target")
            out["ref"] = mapping[action["ref"]]
        elif previous:
            out.update({k: previous[k] for k in ("role", "label") if previous.get(k)})
    for field in ("point", "start_point"):
        if field in out:
            if len(out[field]) != 2 or not all(
                0 <= v < m for v, m in zip(out[field], size)
            ):
                if mapping is None:
                    out.pop(field)
                    continue
                raise ValueError("point_out_of_bounds")
            out[field] = [min(round(v), m - 1) for v, m in zip(out[field], size)]
    if "actions" in action:
        out["actions"] = [clean_action(a, size, mapping) for a in action["actions"]]
        if not out["actions"]:
            raise ValueError("empty_batch")
    return out


def make(r, history, source):
    controls = clean_controls(r.get("controls") or [], source)
    lookup = dict(controls)
    shown, mapping, reverse = present(controls, r["decision_id"])
    original = json.loads(r["action"])
    target = clean_action(original, r["size_px"], mapping)
    if "ref" in original:
        c = lookup[original["ref"]]
        if c.get("disabled"):
            raise ValueError("disabled_target")
        if sum(v == c for k, v in controls) != 1:
            raise ValueError("indistinguishable_target")
        if reverse[target["ref"]] != original["ref"]:
            raise ValueError("changed_target")
    recent = r.get("recent") or []
    prior = []
    for step, past in enumerate(recent, r["step"] - len(recent)):
        old = history.get(step, {})
        prev = old.get(past.get("ref"))
        prior.append(clean_action(past, r["size_px"], previous=prev))
    payload = {"goal": r["goal"], "controls": shown, "recent": prior}
    for key in ("held_modifiers", "frame_state"):
        if r.get(key) and r[key] != "unknown":
            payload[key] = r[key]
    fb = r.get("execution_feedback") or {}
    if fb.get("available"):
        outcomes = []
        for outcome in fb.get("recent_step_outcomes") or []:
            if outcome["step"] >= r["step"]:
                raise ValueError("future_outcome")
            outcomes.append(
                {k: outcome[k] for k in ("op", "result", "verified") if k in outcome}
            )
        if outcomes:
            payload["recent_outcomes"] = outcomes
        interruption = fb.get("interruption") or {}
        if interruption.get("interrupted"):
            payload["interruption"] = {
                k: interruption[k]
                for k in ("kind", "requires_reobservation", "stale_actions_dropped")
                if k in interruption
            }
    if source in ("gui360", "webchain", "agentnet", "webintosh"):
        payload.update(
            size_px=r["size_px"],
            platform={
                "gui360": "Windows",
                "webchain": "browser",
                "agentnet": "macOS",
                "webintosh": "Mac-style web desktop",
            }[source],
        )
    prompt = compact(payload)
    action = compact(target)
    # Qwen normalizes combining marks. JSON escapes preserve the exact text typed.
    if not unicodedata.is_normalized("NFC", action):
        action = json.dumps(
            target, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
        assert json.loads(action) == target
    if any(
        s in prompt + action
        for s in ("<|", "control_key", "edit_index", '"audit_only"', '"expected"')
    ):
        raise ValueError("reserved_marker")
    if not payload["goal"].strip():
        raise ValueError("missing_goal")
    return prompt, action
