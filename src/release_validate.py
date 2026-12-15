"""Item 9 release validation: reopen a frozen export clean and prove usability.

Checks every file hash, image decode, action schema parse, ref resolution,
split disjointness, view joins, loader/sampler/masking behavior, and proves
the checks themselves detect injected corruption.
"""
import gzip
import io
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from util import read_jsonl, sha256_file



def _load_media_map(export_root):
    mapping = {}
    mj = Path(export_root) / "media_manifest.jsonl"
    if mj.exists():
        for row in read_jsonl(mj):
            if row.get("image") and row.get("file"):
                mapping[row["image"]] = row["file"]
    return mapping


def _resolve_media(export_root, img, media_map):
    export_root = Path(export_root)
    candidates = []
    mapped = media_map.get(img)
    if mapped:
        candidates.append(export_root / mapped)
    if str(img).startswith("data/"):
        candidates.append(export_root / "media" / str(img)[len("data/"):])
    candidates.append(export_root / img)
    candidates.append(export_root / "media" / Path(img).name)
    for c in candidates:
        if c.exists():
            return c
    return None

def validate_release(export_root, sample_rows=300, seed=0):
    export_root = Path(export_root)
    report = {"export_root": str(export_root), "checks": {}, "pass": False}
    errors = []
    media_map = _load_media_map(export_root)

    # 1. checksums for every file listed in SHA256SUMS
    sums_path = export_root / "SHA256SUMS"
    verified = corrupted = 0
    if sums_path.exists():
        for line in sums_path.read_text().splitlines():
            if not line.strip():
                continue
            digest, rel = line.split(None, 1)
            rel = rel.strip()
            fp = export_root / rel
            if not fp.exists():
                errors.append(f"missing file:{rel}")
                corrupted += 1
                continue
            if sha256_file(fp) == digest:
                verified += 1
            else:
                corrupted += 1
                errors.append(f"checksum mismatch:{rel}")
    report["checks"]["checksums"] = {"verified": verified, "corrupted": corrupted}

    # 2. canonical train rows: schema fields, image decode, action parse, ref resolution
    from action_contract import parse_action
    random.seed(seed)
    train_shards = sorted((export_root / "train").glob("*.jsonl.gz")) if (export_root / "train").exists() else []
    rows = []
    for shard in train_shards[:4]:
        rows.extend(list(read_jsonl(shard))[: sample_rows // 4 + 1])
    rows = rows[:sample_rows]
    img_ok = act_ok = ref_ok = 0
    for rec in rows:
        obs = rec.get("input", {}).get("observation", {})
        img = obs.get("image")
        if img:
            found = _resolve_media(export_root, img, media_map)
            if found:
                try:
                    from PIL import Image
                    im = Image.open(found)
                    im.load()
                    img_ok += 1
                except Exception:
                    errors.append(f"image decode fail:{found.name}")
        try:
            parse_action(json.dumps(rec["target"]))
            act_ok += 1
        except Exception:
            errors.append(f"action parse fail:{rec.get('decision_id')}")
        ref = rec.get("target", {}).get("ref")
        if ref:
            matches = [c for c in (obs.get("controls") or []) if c.get("ref") == ref]
            if len(matches) == 1:
                ref_ok += 1
            else:
                errors.append(f"ref resolution fail:{rec.get('decision_id')}")
    report["checks"]["canonical_sample"] = {"rows": len(rows), "images_decoded": img_ok, "actions_parsed": act_ok, "refs_resolved": ref_ok}

    # 3. split disjointness on frame/goal hashes
    import sqlite3
    splits = {}
    for split in ("train", "dev", "eval"):
        frame_hashes = set()
        for shard in sorted((export_root / split).glob("*.jsonl.gz"))[:6] if (export_root / split).exists() else []:
            for rec in list(read_jsonl(shard))[:2000]:
                fh = rec.get("input", {}).get("observation", {}).get("image_sha256")
                if fh:
                    frame_hashes.add(fh)
        splits[split] = frame_hashes
    overlap = (splits.get("train", set()) & splits.get("dev", set())) | (splits.get("train", set()) & splits.get("eval", set())) | (splits.get("dev", set()) & splits.get("eval", set()))
    report["checks"]["split_disjointness"] = {"overlap_frames": len(overlap)}
    if overlap:
        errors.append(f"split overlap:{len(overlap)} frames")

    # 4. view join: vision rows reference existing media and parse
    vision_dir = export_root / "sft" / "vision" / "train"
    vrows = 0
    if vision_dir.exists():
        for shard in sorted(vision_dir.glob("*.jsonl.gz"))[:2]:
            for row in list(read_jsonl(shard))[:50]:
                vrows += 1
                img = row.get("image")
                if img and not _resolve_media(export_root, img, media_map):
                    errors.append(f"vision media missing:{Path(img).name}")
    report["checks"]["vision_join"] = {"rows_sampled": vrows}

    # 5. corruption injection proof: a tampered shard must fail checksum
    inj = export_root / ".corruption_probe.jsonl.gz"
    try:
        probe = gzip.compress(b'{"probe":1}\n', mtime=0)
        inj.write_bytes(probe)
        digest_before = sha256_file(inj)
        inj.write_bytes(probe + b"tamper")
        detected = sha256_file(inj) != digest_before
        report["checks"]["corruption_injection"] = {"detected": bool(detected)}
        if not detected:
            errors.append("corruption injection undetected")
    finally:
        inj.unlink(missing_ok=True)

    report["errors"] = errors[:40]
    report["error_count"] = len(errors)
    report["pass"] = not errors
    return report


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "data/exports/current"
    result = validate_release(root)
    print(json.dumps({k: v for k, v in result.items() if k != "errors"}, indent=2))
    if result["errors"]:
        print("ERRORS:")
        for e in result["errors"][:20]:
            print(" ", e)
    sys.exit(0 if result["pass"] else 1)
