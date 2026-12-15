"""Execution feedback and pointer/modifier contract helpers."""

import subprocess
from pathlib import Path

from util import PROJECT_ROOT, stable_hash

MODIFIER_MASKS = {
    "cmd": 0x100000,
    "shift": 0x20000,
    "option": 0x80000,
    "control": 0x40000,
    "fn": 0x800000,
}


def quartz_pointer_state():
    try:
        import Quartz
        flags = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState)
        event = Quartz.CGEventCreate(None)
        point = Quartz.CGEventGetLocation(event)
        held = [name for name, mask in MODIFIER_MASKS.items() if flags & mask]
        return {"position": [float(point.x), float(point.y)], "held_modifiers": held}
    except Exception:
        return {"position": None, "held_modifiers": []}


def annotate_native_observation(obs, frame_state="settled", frame_state_reason="collector_observed_idle"):
    state = quartz_pointer_state()
    width, height = obs.get("size_px") or [None, None]
    source_width, source_height = obs.get("source_size_px") or obs.get("size_px") or [None, None]
    crop = obs.get("capture_window_bounds") or [0.0, 0.0, 0.0, 0.0]
    position = state["position"]
    image_position = None
    inside = None
    if position and width and source_width and source_height:
        sx = width / source_width
        sy = height / source_height
        x = (position[0] - crop[0]) * sx
        y = (position[1] - crop[1]) * sy
        image_position = [round(x, 2), round(y, 2)]
        inside = 0 <= x < width and 0 <= y < height
    obs["cursor"] = {
        "position": image_position,
        "global_position": position,
        "inside_frame": inside,
        "coordinate_space": "image_pixels",
    }
    obs["held_modifiers"] = state["held_modifiers"]
    obs["frame_state"] = frame_state
    obs["frame_state_reason"] = frame_state_reason
    return obs


def annotate_browser_observation(obs, ready_state="complete", frame_state=None):
    if frame_state is None:
        frame_state = "settled" if ready_state == "complete" else "transient"
    obs["cursor"] = {"position": None, "global_position": None, "inside_frame": None, "coordinate_space": "image_pixels", "unavailable_reason": "browser_driver_pointer_position_not_exposed"}
    obs["held_modifiers"] = []
    obs["frame_state"] = frame_state
    obs["frame_state_reason"] = "document_ready_state_" + ready_state
    return obs


def execution_feedback(outcomes=None, interruption=None, available=True, reason=None):
    return {
        "schema_version": "slipstream.execution_feedback.v1",
        "available": bool(available),
        "unavailable_reason": reason,
        "recent_step_outcomes": list(outcomes or [])[-4:],
        "interruption": interruption or {"interrupted": False, "kind": "none", "stale_actions_dropped": 0, "requires_reobservation": False},
    }


def step_outcome(step, action, verified, dispatch_ms=None, result=None, error=None):
    return {
        "step": step,
        "op": action.get("op"),
        "verified": bool(verified),
        "result": result or ("state_verified" if verified else "verification_failed"),
        "dispatch_ms": dispatch_ms,
        "error": error,
    }


def imported_execution_feedback(note):
    return execution_feedback([], available=False, reason=note)


def compact_ref(seed, index):
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    digest = stable_hash({"ref_seed": seed, "index": index})
    value = int(digest[:8], 16)
    chars = []
    for _ in range(6):
        chars.append(alphabet[value % len(alphabet)])
        value //= len(alphabet)
    return "".join(chars)
