import json

ALLOWED_OPS = {
    "click", "double_click", "secondary_click", "hover", "drag", "scroll",
    "type", "replace_text", "press_key", "shortcut", "select", "focus_window",
    "observe", "wait_for", "batch", "report_result", "clarify", "stop", "finish", "locate",
}


class ActionContractError(ValueError):
    pass


def serialize_action(target):
    return json.dumps(target, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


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
    if op == "press_key" and not isinstance(target.get("key"), str):
        raise ActionContractError("press_key requires key")
    if op == "shortcut" and not isinstance(target.get("keys"), list):
        raise ActionContractError("shortcut requires keys")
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
    return parse_action(serialize_action(target)) == target
