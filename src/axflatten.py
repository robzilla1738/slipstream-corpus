import json
import subprocess
from pathlib import Path

from feedback import compact_ref
from util import PROJECT_ROOT

AX_SOURCE = PROJECT_ROOT / "fixtures" / "native" / "AXFlatten.swift"
AX_BINARY = PROJECT_ROOT / "state" / "bin" / "AXFlatten"


def ensure_ax_binary():
    AX_BINARY.parent.mkdir(parents=True, exist_ok=True)
    if AX_BINARY.exists() and AX_BINARY.stat().st_mtime >= AX_SOURCE.stat().st_mtime:
        return AX_BINARY
    proc = subprocess.run(["/usr/bin/swiftc", str(AX_SOURCE), "-o", str(AX_BINARY), "-framework", "Cocoa", "-framework", "ApplicationServices"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError("AXFlatten compile failed: " + proc.stderr.decode("utf-8", "replace")[-1000:])
    return AX_BINARY


def flatten_app(app, timeout=4):
    binary = ensure_ax_binary()
    proc = subprocess.run([str(binary), app], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip() or "AX flatten failed")
    return json.loads(proc.stdout.decode("utf-8"))


def transform_box(box, obs):
    width, height = obs.get("size_px") or [0, 0]
    source_width, source_height = obs.get("source_size_px") or obs.get("size_px") or [width, height]
    crop = obs.get("capture_window_bounds") or [0.0, 0.0, 0.0, 0.0]
    sx = width / max(source_width, 1)
    sy = height / max(source_height, 1)
    x1 = (box[0] - crop[0]) * sx
    y1 = (box[1] - crop[1]) * sy
    x2 = (box[2] - crop[0]) * sx
    y2 = (box[3] - crop[1]) * sy
    if width and height and (x2 < 0 or y2 < 0 or x1 > width or y1 > height):
        return None
    return [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)]


def flattened_controls(flattened, obs):
    controls = []
    for index, node in enumerate(flattened.get("nodes", [])):
        box = transform_box(node["box"], obs) if node.get("box") else None
        if node.get("box") and box is None:
            continue
        control = {
            "key": "ax-" + node.get("key", str(index)),
            "ref": compact_ref(obs.get("frame_id", "ax"), index),
            "role": node.get("role"),
            "label": node.get("label") or node.get("value") or node.get("role"),
            "box": box,
            "parent": node.get("parent"),
            "ax": {
                "path": node.get("key"),
                "subrole": node.get("subrole"),
                "depth": node.get("depth"),
                "actions": node.get("actions"),
                "selected_text_range": node.get("selected_text_range"),
                "collapsed": node.get("collapsed"),
                "child_count": node.get("child_count"),
            },
        }
        for source, dest in (("value", "value"), ("enabled", "enabled"), ("focused", "focused"), ("selected", "selected")):
            if node.get(source) is not None:
                control[dest] = node.get(source)
        controls.append(control)
    return controls


def attach_ax_accessibility(obs, app, replace_controls=False, timeout=4):
    try:
        flattened = flatten_app(app, timeout=timeout)
        controls = flattened_controls(flattened, obs)
        obs["accessibility"] = {
            "schema_version": "slipstream.macos_ax_observation.v1",
            "flattener": flattened.get("schema_version"),
            "app": flattened.get("app"),
            "lossy": flattened.get("lossy"),
            "truncated": flattened.get("truncated"),
            "node_count": len(flattened.get("nodes", [])),
            "hierarchy": "collapsed_lossless_semantic_flattening",
        }
        obs["ax_controls"] = controls
        if replace_controls or not obs.get("controls"):
            obs["controls"] = controls
        else:
            obs["accessibility"]["supplemental_control_count"] = len(controls)
    except Exception as exc:
        obs["accessibility"] = {"schema_version": "slipstream.macos_ax_observation.v1", "app": app, "error": str(exc)[:300], "node_count": 0}
    return obs
