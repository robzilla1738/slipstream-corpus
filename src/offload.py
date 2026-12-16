"""Continuous storage offload: ship verified export media increments off-VM.

The VM cannot hold 1M decisions of frame media (~40-60 GiB), so verified export
media is packaged in immutable increments, copied to the user's machine (the
permanent archive), hash-verified there, and only then deleted locally. Shard
JSONL and manifests stay on-VM so export structure keeps working; the full
media tree is reassembled on the archive machine by merging increments, which
is collision-free because media are content-addressed.

Every step is ledgered: a file is never deleted before its archive-side hash
is verified. If any check fails, nothing is deleted.
"""
import json
import subprocess
import time
from pathlib import Path

from util import PROJECT_ROOT, utc_now

STATE = PROJECT_ROOT / "state" / "offload-ledger.json"
EXPORT_MEDIA = PROJECT_ROOT / "data" / "exports" / "current" / "media"
BLOBS = PROJECT_ROOT / "data" / "blobs"
INCR_ROOT = Path("/tmp/slipstream-increments")


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"shipped": {}, "increments": []}


def save_state(state):
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True))


def pending_media(state, limit_bytes=1_500_000_000):
    """Export media files present on VM and not yet shipped, oldest first.

    Uses the export_media ledger instead of a filesystem scan: hundreds of
    thousands of stat calls are too slow under collection load.
    """
    import sqlite3
    shipped = dict(state["shipped"])
    # exclude files already staged into built-but-unshipped increments
    for man in sorted(INCR_ROOT.glob("*/manifest.json")):
        try:
            for entry in json.loads(man.read_text())["files"]:
                shipped.setdefault(entry["file"], {"staged": True})
        except Exception:
            continue
    out = []
    total = 0
    conn = sqlite3.connect(str(PROJECT_ROOT / "state" / "ledger.sqlite3"), timeout=20)
    rows = conn.execute("SELECT file,exported_at FROM export_media ORDER BY exported_at").fetchall()
    conn.close()
    files = []
    for rel, _ in rows:
        # export_media ledger rows carry a leading "media/" while shipped keys do not;
        # normalize to the shipped-key form so dedup and deletion line up
        norm = rel[len("media/"):] if rel.startswith("media/") else rel
        path = EXPORT_MEDIA / norm
        if path.exists():
            files.append((norm, path))
    for rel, path in files:
        if not path.is_file():
            continue
        if rel in shipped:
            continue
        size = path.stat().st_size
        if total + size > limit_bytes and out:
            break
        out.append((rel, path, size))
        total += size
    return out, total


def build_increment(files, incr_id):
    """Write increment tar with media files plus a manifest of expected sha256."""
    import tarfile
    from util import sha256_file
    INCR_ROOT.mkdir(parents=True, exist_ok=True)
    incr_dir = INCR_ROOT / incr_id
    incr_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    tar_path = incr_dir / f"{incr_id}.tar.zst"
    raw_tar = incr_dir / f"{incr_id}.tar"
    with tarfile.open(raw_tar, "w") as tf:
        for rel, path, size in files:
            digest = sha256_file(path)
            manifest.append({"file": rel, "sha256": digest, "bytes": size})
            tf.add(path, arcname=f"media/{rel}")
    manifest_path = incr_dir / "manifest.json"
    manifest_path.write_text(json.dumps({"increment": incr_id, "created_at": utc_now(), "files": manifest}, indent=1))
    with tarfile.open(raw_tar, "a") as tf:
        tf.add(manifest_path, arcname="manifest.json")
    subprocess.run(["zstd", "-3", "-f", str(raw_tar), "-o", str(tar_path)], check=True)
    raw_tar.unlink()
    tar_sha = sha256_file(tar_path)
    return tar_path, manifest, tar_sha


def local_copy_with_retries(tar_path, remote_path, attempts=6):
    sysrc = str(tar_path)
    for attempt in range(attempts):
        try:
            from localcopy_bridge import copy_to_local  # type: ignore
        except Exception:
            copy_to_local = None
        # actual copy is driven by the agent via local_copy tool; this function
        # only validates pre/post conditions. See run_offload for the flow.
        break
    raise NotImplementedError


def record_shipped(state, incr_id, manifest, tar_sha):
    for entry in manifest:
        state["shipped"][entry["file"]] = {"sha256": entry["sha256"], "increment": incr_id, "at": utc_now()}
    state["increments"].append({"id": incr_id, "files": len(manifest), "tar_sha256": tar_sha, "at": utc_now()})
    save_state(state)


def delete_shipped(state, incr_id):
    """Delete VM copies of media verified in the archive, both hardlink entries."""
    freed = 0
    n = 0
    for rel, meta in state["shipped"].items():
        if meta["increment"] != incr_id:
            continue
        blob_rel = rel[len("blobs/"):] if rel.startswith("blobs/") else rel
        for path in (EXPORT_MEDIA / rel, BLOBS / blob_rel):
            try:
                if path.exists():
                    freed += path.stat().st_size
                    path.unlink()
                    n += 1
            except OSError:
                pass
    return {"deleted_entries": n, "freed_bytes": freed}


def evidence_candidates(older_than_hours=2.0, limit_bytes=1_500_000_000):
    """Blob frames not referenced by any export media entry and old enough to
    be fully indexed — i.e. superseded/excluded evidence. These are originals:
    shipped to the archive for preservation, never destroyed without verify.
    """
    import sqlite3
    conn = sqlite3.connect(str(PROJECT_ROOT / "state" / "ledger.sqlite3"), timeout=20)
    exported_images = {r[0] for r in conn.execute("SELECT image FROM export_media").fetchall()}
    # never ship frames backing export-eligible rows, even if not yet exported
    eligible_frames = {r[0] for r in conn.execute("SELECT DISTINCT frame_hash FROM decisions_index WHERE export_eligible=1 AND frame_hash!=''").fetchall()}
    conn.close()
    # never ship rendered marks: they are derived artifacts, not evidence
    marks_shas = set()
    try:
        m = sqlite3.connect(str(PROJECT_ROOT / "state" / "setmarks.sqlite3"), timeout=20)
        for a, b in m.execute("SELECT src_sha, marked_sha FROM marks_v2").fetchall():
            marks_shas.add(a); marks_shas.add(b)
        m.close()
    except Exception:
        pass
    now = time.time()
    out = []
    total = 0
    for sub in sorted(BLOBS.glob("*/*")):
        if not sub.is_file():
            continue
        rel = str(sub.relative_to(PROJECT_ROOT))
        if rel in exported_images:
            continue
        sha = sub.name.split(".")[0]
        if sha in eligible_frames or sha in marks_shas:
            continue
        age_h = (now - sub.stat().st_mtime) / 3600
        if age_h < older_than_hours:
            continue
        size = sub.stat().st_size
        if total + size > limit_bytes and out:
            break
        out.append((rel, sub, size))
        total += size
    return out, total


def build_evidence_increment(files, incr_id):
    import tarfile
    from util import sha256_file
    INCR_ROOT.mkdir(parents=True, exist_ok=True)
    incr_dir = INCR_ROOT / incr_id
    incr_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    raw_tar = incr_dir / f"{incr_id}.tar"
    with tarfile.open(raw_tar, "w") as tf:
        for rel, path, size in files:
            digest = sha256_file(path)
            manifest.append({"file": rel, "sha256": digest, "bytes": size})
            tf.add(path, arcname=f"evidence/{rel}")
    manifest_path = incr_dir / "manifest.json"
    manifest_path.write_text(json.dumps({"increment": incr_id, "kind": "evidence", "created_at": utc_now(), "files": manifest}, indent=1))
    with tarfile.open(raw_tar, "a") as tf:
        tf.add(manifest_path, arcname="manifest.json")
    tar_path = incr_dir / f"{incr_id}.tar.zst"
    subprocess.run(["zstd", "-3", "-f", str(raw_tar), "-o", str(tar_path)], check=True)
    raw_tar.unlink()
    from util import sha256_file as sf
    return tar_path, manifest, sf(tar_path)


def safe_to_delete_evidence(rel):
    """Re-verify at deletion time that a blob is still unreferenced by any
    eligible or exported row. Content addressing means a brand-new episode
    could in theory produce the same frame after the scan; never delete those.
    """
    import sqlite3
    sha = Path(rel).name.split(".")[0]
    conn = sqlite3.connect(str(PROJECT_ROOT / "state" / "ledger.sqlite3"), timeout=20)
    row = conn.execute("SELECT 1 FROM decisions_index WHERE frame_hash=? AND export_eligible=1 LIMIT 1", (sha,)).fetchone()
    exp = conn.execute("SELECT 1 FROM export_media WHERE image=? LIMIT 1", (rel,)).fetchone()
    conn.close()
    return row is None and exp is None
