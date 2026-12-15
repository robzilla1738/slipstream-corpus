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
    from util import DATA_ROOT
    for ep in sorted((DATA_ROOT / "episodes").glob("*/*/observations/*.json")):
        yield ep


def render_one(path_str):
    try:
        path = Path(path_str)
        obs = json.loads(path.read_text())
        if not obs.get("image") or not obs.get("controls"):
            return 0
        from setmarks import marked_observation_image
        return 1 if marked_observation_image(obs) else 0
    except Exception:
        return 0


def prewarm(workers=6, limit=None):
    paths = [str(p) for p in iter_observations()]
    if limit:
        paths = paths[:limit]
    started = time.time()
    done = 0
    with Pool(workers) as pool:
        for n in pool.imap_unordered(render_one, paths, chunksize=16):
            done += n
    elapsed = time.time() - started
    return {"frames_marked": done, "total": len(paths), "seconds": round(elapsed, 1)}


if __name__ == "__main__":
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
    print(json.dumps(prewarm(workers, limit)))
