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

CALL_RE = re.compile(r"pyautogui\.(\w+)\(([^)]*)\)")
KEYMAP = {
    "enter": "enter", "return": "enter", "tab": "tab", "escape": "escape", "esc": "escape",
    "backspace": "backspace", "delete": "delete", "space": "space",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end", "pageup": "pageup", "pagedown": "pagedown",
}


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
