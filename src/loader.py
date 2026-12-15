import json
from pathlib import Path

from PIL import Image

from util import read_json, read_jsonl, sha256_file

# split_for_group lives in pipeline; importing it here would make the loader depend
# on the builder's scan machinery. Export verification only checks stored split
# membership against the manifest and internal consistency.


def export_root(path=None):
    return Path(path or Path(__file__).resolve().parents[1] / "data" / "exports" / "current")


class SlipstreamDataset:
    """Portable reader for an exported Slipstream shard root.

    The loader uses only the export directory: JSONL/Parquet rows plus hardlinked
    or copied content-addressed media. Canonical rows keep their original blob
    references; media_manifest.json maps those references into this portable root.
    """

    def __init__(self, root):
        self.root = Path(root)
        self.manifest = read_json(self.root / "manifest.json", {})
        media_json = read_json(self.root / "media_manifest.json", {}) or {}
        self.media = media_json.get("media", {}) if media_json else {}
        media_jsonl = self.root / "media_manifest.jsonl"
        if media_jsonl.exists():
            for row in read_jsonl(media_jsonl):
                if row.get("image"):
                    self.media[row["image"]] = {"file": row.get("file"), "sha256": row.get("sha256")}
        if not self.manifest or not self.media:
            raise FileNotFoundError(f"incomplete Slipstream export at {self.root}")

    def shard_paths(self, split="train", fmt="jsonl"):
        out = []
        for shard in self.manifest.get("splits", {}).get(split, {}).get("shards", []):
            name = shard["file"] if fmt == "jsonl" else shard.get("parquet_file")
            if name:
                out.append(self.root / name)
        return out

    def iter_decisions(self, split="train"):
        for path in self.shard_paths(split, "jsonl"):
            yield from read_jsonl(path)

    def view_paths(self, view="vision", split="train"):
        root = self.root / "sft" / view / split
        return sorted(root.glob("*.jsonl.gz")) + sorted(root.glob("*.jsonl"))

    def iter_view(self, view="vision", split="train"):
        for path in self.view_paths(view, split):
            yield from read_jsonl(path)

    def image_path(self, rec):
        original = rec["input"]["observation"]["image"]
        mapped = self.media.get(original)
        if not mapped:
            raise FileNotFoundError(f"media reference missing from portable manifest: {original}")
        return self.root / mapped["file"]

    def load_image(self, rec):
        path = self.image_path(rec)
        digest = sha256_file(path)
        if digest != rec["input"]["observation"].get("image_sha256"):
            raise ValueError(f"image hash mismatch for {rec.get('decision_id')}")
        img = Image.open(path)
        img.verify()
        return Image.open(path).convert("RGB")


def robustness_selftest(root):
    """Exercise portable media loading and deliberate corruption detection.

    The temporary copy contains only export metadata and one mapped image. That is
    enough to prove references are portable and that load_image rejects a changed
    payload by checksum without duplicating the complete corpus.
    """
    import shutil
    import tempfile
    root = Path(root)
    source = SlipstreamDataset(root)
    rec = next(source.iter_decisions("train"))
    original_media = source.image_path(rec)
    with tempfile.TemporaryDirectory(prefix="slipstream-robustness-") as tmp:
        tmp = Path(tmp)
        for name in ("manifest.json", "media_manifest.json", "media_manifest.jsonl"):
            path = root / name
            if path.exists():
                shutil.copy2(path, tmp / name)
        rel = source.media[rec["input"]["observation"]["image"]]["file"]
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original_media, target)
        portable = SlipstreamDataset(tmp)
        img = portable.load_image(rec)
        portable_ok = img.size[0] > 0 and img.size[1] > 0
        payload = bytearray(target.read_bytes())
        payload[-1] ^= 1
        target.write_bytes(bytes(payload))
        try:
            portable.load_image(rec)
            corruption_detected = False
        except ValueError:
            corruption_detected = True
    return {"portable_subset_loads": bool(portable_ok), "corruption_detected": bool(corruption_detected), "pass": bool(portable_ok and corruption_detected), "sample_decision": rec.get("decision_id")}


def verify_export(root, full=True):
    root = Path(root)
    result = {"root": str(root), "errors": [], "checks": {}, "rows": {}, "full_image_scan": bool(full), "images_checked": 0}
    try:
        ds = SlipstreamDataset(root)
    except Exception as exc:
        return {"root": str(root), "errors": [f"open:{exc}"], "checks": {"open": False}, "rows": {}}
    result["checks"]["open"] = True
    sums_path = root / "SHA256SUMS"
    if not sums_path.exists():
        result["errors"].append("missing:SHA256SUMS")
    else:
        bad = []
        for line in sums_path.read_text().splitlines():
            if not line.strip():
                continue
            digest, rel = line.split(None, 1)
            path = root / rel
            if not path.exists() or sha256_file(path) != digest:
                bad.append(rel)
        result["checks"]["sha256sums"] = not bad
        if bad:
            result["errors"].append({"bad_sha256sums": bad[:20]})
    for split, info in ds.manifest.get("splits", {}).items():
        expected = info.get("rows", 0)
        count = 0
        ids = set()
        for rec in ds.iter_decisions(split):
            count += 1
            if rec.get("decision_id") in ids:
                result["errors"].append(f"duplicate_in_export:{rec.get('decision_id')}")
            ids.add(rec.get("decision_id"))
            try:
                if full or count <= 3:
                    ds.load_image(rec)
                    result["images_checked"] += 1
            except Exception as exc:
                result["errors"].append(f"image:{rec.get('decision_id')}:{exc}")
        result["rows"][split] = count
        if count != expected:
            result["errors"].append(f"row_count:{split}:expected_{expected}_got_{count}")
    result["checks"]["row_counts"] = not any(str(x).startswith("row_count:") for x in result["errors"])
    result["checks"]["images"] = not any(str(x).startswith("image:") for x in result["errors"])
    result["checks"]["portable_media_refs"] = all(not str(v.get("file", "")).startswith("/") and ".." not in Path(str(v.get("file", ""))).parts for v in ds.media.values())
    if full and not result["errors"]:
        try:
            result["robustness"] = robustness_selftest(root)
            result["checks"]["portability_corruption_selftest"] = result["robustness"]["pass"]
        except Exception as exc:
            result["errors"].append(f"robustness:{exc}")
            result["checks"]["portability_corruption_selftest"] = False
    result["pass"] = not result["errors"] and all(result["checks"].values())
    return result


class SlipstreamSampler:
    """Deterministic streaming sampler over exported training views.

    Canonical decision IDs are deduplicated across all requested views by default,
    so a decision present in vision, hybrid and structured form is not oversampled
    merely because multiple views exist. Shard order is seeded; row order inside a
    shard remains immutable for reproducibility.
    """

    def __init__(self, root, seed=0):
        self.dataset = SlipstreamDataset(root)
        self.seed = seed

    def iter_rows(self, split="train", views=("vision",), shuffle=True, deduplicate=True):
        import random
        seen = set()
        for view in views:
            paths = self.dataset.view_paths(view, split)
            if shuffle:
                paths = list(paths)
                random.Random((self.seed, view, split).__repr__()).shuffle(paths)
            for path in paths:
                for row in read_jsonl(path):
                    decision_id = row.get("decision_id") or row.get("sequence_id")
                    if deduplicate and decision_id in seen:
                        continue
                    if deduplicate:
                        seen.add(decision_id)
                    yield row
