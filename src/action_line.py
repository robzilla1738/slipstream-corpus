import json

from action_contract import ActionContractError, parse_action, serialize_action, validate_action


def _format_value(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    raise ActionContractError(f"unsupported line-dsl value type:{type(value).__name__}")


def serialize_action_line(target):
    from action_contract import public_action
    action = validate_action(public_action(dict(target)))
    parts = [action["op"]]
    for key in sorted(k for k in action if k != "op"):
        if not key.replace("_", "").isalnum() or key[0].isdigit():
            raise ActionContractError(f"invalid line-dsl key:{key}")
        parts.append(key + "=" + _format_value(action[key]))
    return " ".join(parts)


def split_line(line):
    tokens = []
    buf = []
    quote = False
    escape = False
    depth = 0
    for ch in line.strip():
        if escape:
            buf.append(ch); escape = False; continue
        if ch == "\\" and quote:
            buf.append(ch); escape = True; continue
        if ch == '"':
            buf.append(ch); quote = not quote; continue
        if not quote:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            if ch.isspace() and depth == 0:
                if buf:
                    tokens.append("".join(buf)); buf = []
                continue
        buf.append(ch)
    if quote or depth != 0:
        raise ActionContractError("unterminated line-dsl value")
    if buf:
        tokens.append("".join(buf))
    return tokens


def parse_action_line(line):
    tokens = split_line(line)
    if not tokens:
        raise ActionContractError("empty line-dsl action")
    action = {"op": tokens[0]}
    for token in tokens[1:]:
        if "=" not in token:
            raise ActionContractError(f"line-dsl argument missing '=':{token}")
        key, raw = token.split("=", 1)
        try:
            value = json.loads(raw)
        except Exception as exc:
            raise ActionContractError(f"invalid line-dsl value for {key}:{raw[:40]}") from exc
        action[key] = value
    return validate_action(action)


def roundtrip_action_line(target):
    return parse_action_line(serialize_action_line(target)) == target


def action_line_to_json(line):
    return serialize_action(parse_action_line(line))
