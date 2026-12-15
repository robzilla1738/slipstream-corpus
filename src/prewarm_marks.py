"""Parallel pre-warmer for set-of-marks frame rendering.

Iterates episode observation sidecars, renders marked frame variants in worker
processes and stores them in the persistent marks cache so export rebuilds hit
cache instead of re-rendering serially.
"""
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path


def iter_observations():
    """Yield observation payloads from canonical episode decisions.

    Observation sidecars are pruned after indexing, so the episode decision
    records are the durable source of truth.
    """
    from util import DATA_ROOT
    from util import read_jsonl
    for ep in sorted((DATA_ROOT / "episodes").glob("*/*/decisions.jsonl")):
        try:
            for rec in read_jsonl(ep):
                obs = (rec.get("input") or {}).get("observation") or {}
                if obs.get("image") and obs.get("controls"):
                    yield obs
        except Exception:
            continue


def render_one(obs):
    try:
        from setmarks import marked_observation_image
        return 1 if marked_observation_image(obs) else 0
    except Exception:
        return 0


def prewarm(workers=6, limit=None):
    obs_list = list(iter_observations())
    if limit:
        obs_list = obs_list[:limit]
    started = time.time()
    done = 0
    with Pool(workers) as pool:
        for n in pool.imap_unordered(render_one, obs_list, chunksize=8):
            done += n
    elapsed = time.time() - started
    return {"frames_marked": done, "total": len(obs_list), "seconds": round(elapsed, 1)}


if __name__ == "__main__":
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
    print(json.dumps(prewarm(workers, limit)))
