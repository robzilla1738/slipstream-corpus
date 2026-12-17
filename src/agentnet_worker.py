#!/usr/bin/env python3
"""Single import worker: processes episodes where index %% N == slice."""
import json, sys, os
sys.path.insert(0, os.path.dirname(__file__))
from import_agentnet import load_metadata, iter_trajectories, convert_trajectory
from util import write_bytes_atomic, write_json_atomic
from pathlib import Path

BASE = "/Users/devin/dataxfer/agentnet"
DATA_ROOT = Path("/Users/devin/repos/Slipstream/data")

def main():
    slice_spec = os.environ.get("SLICE", "0/1")
    w, n = (int(x) for x in slice_spec.split("/"))
    metadata = load_metadata(os.path.join(BASE, "meta_data_merged.jsonl"))
    exclude = set(json.load(open(os.path.join(BASE, "exclude_dhashes.json"))))
    image_dir = os.path.join(BASE, "images")

    def lookup(name):
        fp = os.path.join(image_dir, name)
        if not os.path.exists(fp):
            fp = os.path.join(image_dir, os.path.splitext(name)[0] + ".webp")
        if os.path.exists(fp):
            with open(fp, "rb") as f:
                return f.read()
        return None

    # Darwin first within each slice: sort rows so Darwin episodes come first
    rows = []
    for row in iter_trajectories(os.path.join(BASE, "agentnet.jsonl")):
        row["_meta"] = metadata.get(row.get("task_id")) or {}
        rows.append(row)
    rows.sort(key=lambda r: 0 if r["_meta"].get("system") == "Darwin" else 1)
    written = rejected = 0
    for idx, row in enumerate(rows):
        if idx % n != w:
            continue
        _tid = (row.get('task_id') or 'unknown').replace('_', '-')
        ep_id = f"agentnet-{_tid[:40]}"
        legacy_id = f"agentnet-{(row.get('task_id') or 'unknown')[:12]}"
        ep_root = DATA_ROOT / "episodes" / "public_desktop_agentnet"
        if (ep_root / ep_id / "decisions.jsonl").exists() or (ep_root / legacy_id / "decisions.jsonl").exists():
            continue
        accessed = []
        def tracking_lookup(name, _acc=accessed):
            data = lookup(name)
            if data:
                _acc.append(name)
            return data
        try:
            converted, err = convert_trajectory(row, tracking_lookup, exclude_dhashes=exclude)
        except Exception as exc:
            rejected += 1
            continue
        if err:
            rejected += 1
            continue
        episode_dir = DATA_ROOT / "episodes" / "public_desktop_agentnet" / converted["episode_id"]
        episode_dir.mkdir(parents=True, exist_ok=True)
        (episode_dir / "observations").mkdir(exist_ok=True)
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for r in converted["decisions"]).encode())
        write_json_atomic(episode_dir / "episode.json", converted["summary"])
        written += 1
        for name in accessed:
            for cand in (os.path.join(image_dir, name), os.path.join(image_dir, os.path.splitext(name)[0] + ".webp")):
                try:
                    os.remove(cand)
                except OSError:
                    pass
        if written % 50 == 0:
            print(f"w{w}: {written} written, {rejected} rejected", flush=True)
    print(f"w{w} DONE written={written} rejected={rejected}", flush=True)

if __name__ == "__main__":
    main()
