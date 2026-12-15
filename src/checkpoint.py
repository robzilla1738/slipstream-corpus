import json
import os
import shutil
import subprocess
from pathlib import Path

from util import DATA_ROOT, PROJECT_ROOT, read_json, read_jsonl, sha256_file, utc_now, write_bytes_atomic, write_json_atomic

CHECKPOINT_ROOT = DATA_ROOT / "checkpoints"


def link_or_copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def create_train_checkpoint(export_root=None, out_root=None, archive=True):
    export_root = Path(export_root or DATA_ROOT / "exports" / "current")
    created = utc_now().replace(":", "").replace("+", "Z")
    name = "slipstream-train-checkpoint-" + created.replace("-", "").replace("T", "-")[:15]
    out_root = Path(out_root or CHECKPOINT_ROOT / name)
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    source_manifest = read_json(export_root / "manifest.json", {}) or {}
    train_info = (source_manifest.get("splits") or {}).get("train") or {}
    shard_entries = train_info.get("shards") or []
    if not shard_entries:
        raise RuntimeError("no completed train export shards are available for checkpoint")
    rows = 0
    media_refs = {}
    source_media = {}
    media_manifest = export_root / "media_manifest.jsonl"
    if media_manifest.exists():
        for row in read_jsonl(media_manifest):
            if row.get("image"):
                source_media[row["image"]] = row
    copied_shards = []
    for entry in shard_entries:
        shard_rel = entry["file"]
        shard_src = export_root / shard_rel
        if not shard_src.exists():
            raise RuntimeError(f"manifest shard missing: {shard_rel}")
        link_or_copy(shard_src, out_root / shard_rel)
        copied_shards.append(dict(entry))
        if entry.get("parquet_file") and (export_root / entry["parquet_file"]).exists():
            link_or_copy(export_root / entry["parquet_file"], out_root / entry["parquet_file"])
        for rec in read_jsonl(shard_src):
            rows += 1
            image = rec.get("input", {}).get("observation", {}).get("image")
            if image and image in source_media:
                media_refs[image] = source_media[image]
    for row in media_refs.values():
        rel = row.get("file")
        src = export_root / rel
        if not src.exists():
            raise RuntimeError(f"checkpoint media missing: {rel}")
        link_or_copy(src, out_root / rel)
    shard_names = {entry["file"].split("/")[-1] for entry in copied_shards}
    for view_dir in sorted((export_root / "sft").glob("*/train")) if (export_root / "sft").exists() else []:
        for src in sorted(view_dir.iterdir()):
            base = src.name.replace(".meta.json", "")
            if base in shard_names or src.name in shard_names:
                link_or_copy(src, out_root / "sft" / view_dir.parent.name / "train" / src.name)
    if (export_root / "sample-pack").exists():
        for src in sorted((export_root / "sample-pack").iterdir()):
            if src.is_file():
                link_or_copy(src, out_root / "sample-pack" / src.name)
    for extra in ("curriculum-manifest.json", "views-manifest.json"):
        src = export_root / extra
        if src.exists():
            link_or_copy(src, out_root / extra)
    manifest = {
        "schema_version": "slipstream.train_checkpoint_manifest.v1",
        "created_at": utc_now(),
        "checkpoint_type": "train_only_interim",
        "rows": rows,
        "splits": {"train": {"rows": rows, "shards": copied_shards}},
        "source_export_created_at": source_manifest.get("created_at"),
        "media_count": len(media_refs),
        "exclusions": [
            "development and evaluation decision rows",
            "sealed evaluation pack answers and evaluator materials",
            "SQLite ledger, job state, raw upstream caches and local audit evidence",
            "owner applications, personal browsing and any non-Slipstream data",
        ],
    }
    write_json_atomic(out_root / "manifest.json", manifest)
    with open(out_root / "media_manifest.jsonl", "w", encoding="utf-8") as fh:
        for image, row in sorted(media_refs.items()):
            fh.write(json.dumps({"image": image, "file": row.get("file"), "sha256": row.get("sha256")}, sort_keys=True, separators=(",", ":")) + "\n")
    registry_src = PROJECT_ROOT / "config" / "source_registry.json"
    if registry_src.exists():
        link_or_copy(registry_src, out_root / "source_registry.json")
    registry = read_json(registry_src, {}) or {}
    attribution = ["# Slipstream train checkpoint attribution", "", "This interim train-only checkpoint contains original synthetic Slipstream fixture data and eligible training rows imported from the following public sources. Public rows remain subject to their upstream licenses.", ""]
    for src in registry.get("sources", []):
        if src.get("review_decision", "").startswith("admit"):
            attribution.append(f"- `{src.get('source_id')}` — {src.get('license')}; revision `{src.get('revision')}`; {src.get('canonical_url')}")
    attribution.extend(["", "Generated fixture data is original synthetic data created for Slipstream. Imported reasoning/prose outside the canonical action target is stripped where documented in source decisions."])
    write_bytes_atomic(out_root / "ATTRIBUTION.md", ("\n".join(attribution) + "\n").encode())
    readme = f"""# Slipstream train checkpoint {created}\n\nInterim train-only checkpoint, not the final accepted Slipstream-1M v1 release.\n\n- Train decisions: {rows}\n- Unique referenced media files: {len(media_refs)}\n- Export source timestamp: {source_manifest.get('created_at')}\n\nThe archive contains canonical train JSONL shards, optional Parquet copies, train-split SFT view shards, referenced media, sample pack metadata, attribution and source registry. It deliberately excludes dev/eval rows, sealed evaluation answers, ledgers, raw upstream caches and local job state.\n\nThis checkpoint is published for reproducibility/backup while collection continues. It has not passed final Slipstream v1 release acceptance.\n"""
    write_bytes_atomic(out_root / "README.md", readme.encode())
    sums = []
    for path in sorted(p for p in out_root.rglob("*") if p.is_file() and p.name != "SHA256SUMS"):
        sums.append(f"{sha256_file(path)}  {path.relative_to(out_root)}")
    write_bytes_atomic(out_root / "SHA256SUMS", ("\n".join(sums) + "\n").encode())
    archive_path = None
    if archive:
        CHECKPOINT_ROOT.mkdir(parents=True, exist_ok=True)
        tar_path = CHECKPOINT_ROOT / (name + ".tar")
        archive_path = CHECKPOINT_ROOT / (name + ".tar.zst")
        for path in (tar_path, archive_path):
            if path.exists():
                path.unlink()
        subprocess.run(["tar", "-cf", str(tar_path), "-C", str(out_root), "."], check=True)
        subprocess.run(["zstd", "-T0", "-3", "-f", str(tar_path), "-o", str(archive_path)], check=True)
        tar_path.unlink()
    return {"name": name, "root": str(out_root), "archive": str(archive_path) if archive_path else None, "rows": rows, "media_count": len(media_refs), "source_export_created_at": source_manifest.get("created_at"), "created_at": created}
