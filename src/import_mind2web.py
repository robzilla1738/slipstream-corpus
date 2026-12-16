"""Import Mind2Web human demonstrations (CC-BY-4.0) as slipstream episodes.

Real websites, human demonstrations, screenshots from OS-Atlas mirror
(Apache-2.0 redistribution of the same images). Actions: CLICK/TYPE/SELECT
with viewport pixel bounding boxes. Only official train shards are ingested;
test-split tasks never enter training (evaluation isolation).

Streaming: annotation shards are ~600MB each (raw_html bloat). We download
one at a time, extract compact action records, and delete the shard.
"""
import json
import os
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from util import DATA_ROOT, PROJECT_ROOT, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic

IMAGE_ZIP = "/tmp/mind2web_images.zip"
SHARD_URLS = [f"https://huggingface.co/datasets/osunlp/Mind2Web/resolve/main/data/train/train_{i}.json" for i in range(11)]
OUT_FAMILY = "public_web_mind2web"


def parse_shard(path):
    """Extract compact per-action records from a train shard, dropping raw_html."""
    rows = []
    data = json.load(open(path))
    for task in data:
        ann_id = task.get("annotation_id")
        instruction = task.get("confirmed_task") or ""
        website = task.get("website") or ""
        domain = task.get("domain") or ""
        subdomain = task.get("subdomain") or ""
        for step_idx, act in enumerate(task.get("actions") or []):
            op = (act.get("operation") or {})
            uid = act.get("action_uid")
            bbox = None
            for cand in act.get("pos_candidates") or []:
                try:
                    attrs = json.loads(cand.get("attributes") or "{}")
                    rect = attrs.get("bounding_box_rect")
                    if rect:
                        parts = [float(x) for x in rect.split(",")]
                        if len(parts) == 4:
                            bbox = parts
                            break
                except Exception:
                    continue
            rows.append({
                "annotation_id": ann_id, "action_uid": uid, "step": step_idx,
                "instruction": instruction, "website": website, "domain": domain, "subdomain": subdomain,
                "op": op.get("op"), "value": op.get("value") or "", "bbox": bbox,
                "image_name": f"{ann_id}-{uid}.jpg",
            })
    return rows


def main(limit_shard=0):
    z = zipfile.ZipFile(IMAGE_ZIP)
    names = set(os.path.basename(n) for n in z.namelist() if n.endswith(".jpg"))
    prefix = [n for n in z.namelist() if n.endswith("mind2web_images/")][0]
    print(f"zip images: {len(names)}")
    shard_path = "/tmp/m2w_train_shard.json"
    if not os.path.exists(shard_path):
        subprocess.run(["curl", "-sL", "-o", shard_path, SHARD_URLS[limit_shard]], check=True, timeout=600)
    rows = parse_shard(shard_path)
    print(f"shard {limit_shard}: {len(rows)} actions")
    matched = sum(1 for r in rows if r["image_name"] in names)
    print(f"image-matched actions: {matched}")
    # sample-verify one image dimension
    if matched:
        r0 = next(r for r in rows if r["image_name"] in names)
        data = z.read(prefix + r0["image_name"])
        print("sample image bytes:", len(data), "| bbox:", r0["bbox"], "| op:", r0["op"])
    return rows, z, prefix, names


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
