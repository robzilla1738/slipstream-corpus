import json

ALLOWED_OPS = {
    "click", "double_click", "secondary_click", "hover", "drag", "scroll",
    "type", "replace_text", "press_key", "key_down", "key_up", "shortcut", "select", "focus_window",
    "observe", "wait_for", "batch", "report_result", "clarify", "stop", "finish", "locate",
}


class ActionContractError(ValueError):
    pass


INTERNAL_KEYS = frozenset({
    "control_key", "edit_index", "context", "selector", "control_id",
    "fixture_id", "generator_key", "target_id", "dom_selector", "test_id",
})


def public_action(target):
    """Model-facing projection of a canonical target.

    Internal keys (control_key, edit_index, generator annotations, selectors)
    are executor-private audit metadata. They must never appear in model-facing
    inputs, histories, feedback, batches, sequences or answers, so the single
    canonical serializer strips them structurally here rather than relying on
    per-view string editing. Nested batch children are cleaned recursively.
    """
    if not isinstance(target, dict):
        return target
    out = {}
    for key, value in target.items():
        if key in INTERNAL_KEYS:
            continue
        if key == "actions" and isinstance(value, list):
            out[key] = [public_action(child) if isinstance(child, dict) else child for child in value]
        else:
            out[key] = value
    return out


def serialize_action(target):
    return json.dumps(public_action(target), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _number_list(value, length, name):
    if not isinstance(value, list) or len(value) != length or not all(isinstance(x, (int, float)) for x in value):
        raise ActionContractError(f"{name} must be a numeric list of length {length}")


def validate_action(target):
    if not isinstance(target, dict):
        raise ActionContractError("action must be an object")
    op = target.get("op")
    if op not in ALLOWED_OPS:
        raise ActionContractError(f"unsupported op:{op}")
    if "point" in target:
        _number_list(target["point"], 2, "point")
    if "box" in target:
        _number_list(target["box"], 4, "box")
    if op in ("type", "replace_text") and not isinstance(target.get("text"), str):
        raise ActionContractError(f"{op} requires text")
    if op == "select" and not isinstance(target.get("value"), str):
        raise ActionContractError("select requires value")
    if op in ("press_key", "key_down", "key_up") and not isinstance(target.get("key"), str):
        raise ActionContractError(f"{op} requires key")
    if op == "shortcut":
        keys = target.get("keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(x, str) and x for x in keys):
            raise ActionContractError("shortcut requires nonempty symbolic keys")
        release = target.get("release", "all")
        release_keys = target.get("release_keys")
        if release not in ("all", "none", "keys"):
            raise ActionContractError("shortcut release must be all, none or keys")
        if release == "keys" and (not isinstance(release_keys, list) or not all(x in keys for x in release_keys)):
            raise ActionContractError("shortcut release_keys must be symbolic keys from keys")
        if "hold_ms" in target and not isinstance(target["hold_ms"], (int, float)):
            raise ActionContractError("shortcut hold_ms must be numeric")
    if op == "focus_window" and not isinstance(target.get("app"), str):
        raise ActionContractError("focus_window requires app")
    if op == "batch":
        actions = target.get("actions")
        if not isinstance(actions, list) or not actions:
            raise ActionContractError("batch requires actions")
        for child in actions:
            validate_action(child)
    return target


def parse_action(serialized):
    try:
        value = json.loads(serialized)
    except Exception as exc:
        raise ActionContractError(f"invalid action json:{exc}") from exc
    return validate_action(value)


def roundtrip_action(target):
    return parse_action(serialize_action(target)) == public_action(target)

DISPATCH_CHANNELS = {
    "click": "pointer.click", "double_click": "pointer.double_click", "secondary_click": "pointer.secondary_click",
    "hover": "pointer.hover", "drag": "pointer.drag", "scroll": "pointer.scroll",
    "type": "keyboard.type", "replace_text": "keyboard.replace_text", "press_key": "keyboard.press_key", "key_down": "keyboard.key_down", "key_up": "keyboard.key_up", "shortcut": "keyboard.shortcut",
    "select": "control.select", "focus_window": "window.focus", "observe": "environment.observe", "wait_for": "environment.wait_for",
    "batch": "action.batch", "report_result": "episode.report_result", "clarify": "episode.clarify", "stop": "episode.stop",
    "finish": "episode.finish", "locate": "grounding.locate",
}


def dispatcher_mapping(target):
    """Map a validated Slipstream action to an executor channel and arguments.

    The executor boundary is intentionally explicit: training rows use the compact
    Slipstream vocabulary, while host-specific computer-use adapters implement
    these channels. Qwen3.5-2B-Base has no separate native computer-use action
    syntax; the chat-supervised assistant content is the same canonical compact
    action object, not a second hidden format.
    """
    action = validate_action(dict(target))
    op = action["op"]
    return {"channel": DISPATCH_CHANNELS[op], "arguments": {k: v for k, v in action.items() if k != "op"}, "action_contract": "slipstream.action.v1"}


def serialize_qwen_action(target):
    return serialize_action(target)


def parse_qwen_action(text):
    return parse_action(text)
