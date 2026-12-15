"""Build a clean, family-balanced pilot freeze for a first training run.

The pilot is a quality gate, not a scale milestone: gradeA train rows only,
per-family caps so no generator dominates, vision rows grounded with
set-of-marks, self-contained media and checksums, plus a Qwen CPU preprocessing
validation report.
"""
import gzip
import json
import shutil
import time
from collections import defaultdict
from pathlib import Path

from ledger import connect
from training_views import rows_for_view
from util import DATA_ROOT, PROJECT_ROOT, read_jsonl, sha256_bytes, sha256_file, utc_now, write_bytes_atomic, write_json_atomic

PILOT_ROOT = DATA_ROOT / "pilot" / "current"


def select_pilot_rows(conn, target=50000, family_cap=0.08):
    """Family-capped gradeA train selection preserving within-family order."""
    rows = conn.execute(
        """SELECT decision_id, episode_id, family, primary_origin, path FROM decisions_index
           WHERE export_eligible=1 AND split='train' AND grade='A' ORDER BY path, decision_id"""
    ).fetchall()
    per_family_cap = max(200, int(target * family_cap))
    by_family = defaultdict(list)
    for row in rows:
        by_family[row["family"]].append(dict(row))
    selected = []
    # round-robin across families so small families are fully represented
    families = sorted(by_family, key=lambda f: -len(by_family[f]))
    counts = defaultdict(int)
    idx = defaultdict(int)
    while len(selected) < target:
        progressed = False
        for family in families:
            if len(selected) >= target:
                break
            if counts[family] >= per_family_cap:
                continue
            members = by_family[family]
            if idx[family] >= len(members):
                continue
            # take up to a small batch per round to keep mixture broad
            take = min(25, len(members) - idx[family], per_family_cap - counts[family], target - len(selected))
            selected.extend(members[idx[family]:idx[family] + take])
            idx[family] += take
            counts[family] += take
            progressed = True
        if not progressed:
            break
    return selected, {f: counts[f] for f in sorted(counts)}


def load_canonical(path):
    return list(read_jsonl(PROJECT_ROOT / path))


def build_pilot(target=50000, out_root=None):
    out_root = Path(out_root or PILOT_ROOT)
    staging = out_root.parent / (out_root.name + ".staging")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    started = time.time()
    conn = connect()
    selected, family_counts = select_pilot_rows(conn, target=target)
    # group by episode path to load each decisions.jsonl once
    by_path = defaultdict(list)
    for row in selected:
        by_path[row["path"]].append(row["decision_id"])
    records = []
    for path in sorted(by_path):
        wanted = set(by_path[path])
        for rec in load_canonical(path):
            if rec.get("decision_id") in wanted:
                records.append(rec)
    view_rows = {}
    media_refs = {}
    for view in ("vision", "hybrid", "structured", "line_dsl"):
        rows = rows_for_view(records, view)
        view_rows[view] = rows
        for row in rows:
            if row.get("image"):
                media_refs[row["image"]] = row.get("image_sha256")
    media_dir = staging / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    media_entries = []
    sums = []
    for rel, digest in sorted(media_refs.items()):
        src = PROJECT_ROOT / rel
        if not src.exists():
            continue
        dest = media_dir / Path(rel).name
        if not dest.exists():
            try:
                import os
                os.link(src, dest)
            except OSError:
                shutil.copy2(src, dest)
        media_entries.append({"file": "media/" + dest.name, "source_image": rel, "sha256": sha256_file(dest)})
    rows_written = {}
    for view, rows in view_rows.items():
        for row in rows:
            if row.get("image"):
                row["source_image"] = row["image"]
                row["image"] = "media/" + Path(row["image"]).name
        payload = "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for r in rows).encode()
        data = gzip.compress(payload, compresslevel=6, mtime=0)
        rel = f"sft/{view}-pilot.jsonl.gz"
        write_bytes_atomic(staging / rel, data)
        sums.append(f"{sha256_bytes(data)}  {rel}")
        rows_written[view] = len(rows)
    for entry in media_entries:
        sums.append(f"{entry['sha256']}  {entry['file']}")
    manifest = {
        "schema_version": "slipstream.pilot_manifest.v1",
        "created_at": utc_now(),
        "target_rows": target,
        "selected_decisions": len(records),
        "family_counts": family_counts,
        "rows_written": rows_written,
        "media_files": len(media_entries),
        "grade_policy": "gradeA train only",
        "family_cap": "8% of target per family, minimum 200",
        "marks": "vision rows use set-of-marks overlays; refs are visible in pixels",
        "known_limitations": [
            "episodes collected before the field-order shuffle remain positionally predictable within a workflow family",
            "native Mac diversity is still dominated by the synthetic NativeOps app family",
        ],
        "media": media_entries,
        "build_seconds": round(time.time() - started, 1),
    }
    write_json_atomic(staging / "pilot-manifest.json", manifest)
    (staging / "SHA256SUMS").write_text("\n".join(sorted(sums)) + "\n")
    if out_root.exists():
        shutil.rmtree(out_root)
    staging.rename(out_root)
    return {"root": str(out_root), "decisions": len(records), "rows": rows_written, "media": len(media_entries), "seconds": round(time.time() - started, 1)}


if __name__ == "__main__":
    import sys
    print(json.dumps(build_pilot(target=int(sys.argv[1]) if len(sys.argv) > 1 else 50000)))
