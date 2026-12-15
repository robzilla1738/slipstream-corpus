import json
import os
import resource
import time
from pathlib import Path

from util import PROJECT_ROOT, REPORTS_ROOT, read_json, read_jsonl, sha256_bytes, stable_json, utc_now, write_json_atomic

MODEL_REPO = "Qwen/Qwen3.5-2B-Base"
MODEL_REVISION = "b1485b2fa6dfa1287294f269f5fb618e03d52d7c"
METADATA_FILES = [
    "LICENSE",
    "README.md",
    "config.json",
    "merges.txt",
    "preprocessor_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "video_preprocessor_config.json",
    "vocab.json",
]
SYSTEM_INSTRUCTION = (
    "You are Slipstream, a fast macOS and web computer-use action model. "
    "Use only the supplied goal, recent actions, image, and visible candidate controls. "
    "Return exactly one compact action object."
)


def pin_metadata():
    from huggingface_hub import hf_hub_download
    files = {}
    for name in METADATA_FILES:
        path = hf_hub_download(MODEL_REPO, filename=name, revision=MODEL_REVISION)
        data = Path(path).read_bytes()
        files[name] = {"sha256": sha256_bytes(data), "bytes": len(data)}
    import transformers, huggingface_hub, torch, PIL
    lock = {
        "schema_version": "slipstream.preprocessing_lock.v1",
        "model_repo": MODEL_REPO,
        "revision": MODEL_REVISION,
        "retrieved_at": utc_now(),
        "weights_downloaded": False,
        "files": files,
        "packages": {
            "transformers": transformers.__version__,
            "huggingface_hub": huggingface_hub.__version__,
            "torch": torch.__version__,
            "pillow": PIL.__version__,
        },
    }
    lock_path = PROJECT_ROOT / "preprocessing" / "qwen3.5-2b-base.lock.json"
    previous = read_json(lock_path, {}) or {}
    comparable_new = {k: v for k, v in lock.items() if k != "retrieved_at"}
    comparable_old = {k: v for k, v in previous.items() if k != "retrieved_at"}
    if previous.get("retrieved_at") and comparable_old == comparable_new:
        lock["retrieved_at"] = previous["retrieved_at"]
    write_json_atomic(lock_path, lock)
    return lock


def load_processors():
    from transformers import AutoProcessor, AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(MODEL_REPO, revision=MODEL_REVISION)
    processor = AutoProcessor.from_pretrained(MODEL_REPO, revision=MODEL_REVISION)
    return tokenizer, processor


def compact_action(target):
    from action_contract import serialize_action
    return serialize_action(target)


def observation_user_payload(rec, hybrid=True):
    obs = rec["input"]["observation"]
    controls = []
    if hybrid:
        for c in obs.get("controls", []):
            controls.append({
                "ref": c.get("ref"),
                "role": c.get("role"),
                "label": c.get("label"),
                "value": c.get("value"),
                "box": c.get("box"),
                "disabled": c.get("disabled", False),
            })
    return {
        "goal": rec["input"]["goal"],
        "recent": rec["input"].get("recent", []),
        "image_size_px": obs.get("size_px"),
        "controls": controls,
    }


def build_messages(rec, hybrid=True):
    payload = observation_user_payload(rec, hybrid)
    user_text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    user = {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": user_text}]}
    system = {"role": "system", "content": SYSTEM_INSTRUCTION}
    assistant = {"role": "assistant", "content": compact_action(rec["target"])}
    return [system, user], assistant


def load_image(rec):
    from PIL import Image
    image_path = PROJECT_ROOT / rec["input"]["observation"]["image"]
    return Image.open(image_path).convert("RGB")


def process_text_image(processor, text, image):
    return processor(text=[text], images=[image], return_tensors="pt")


def prepare_example(rec, tokenizer, processor, max_total_tokens=8192, image_loader=None):
    image = image_loader(rec) if image_loader else load_image(rec)
    prefix_messages, assistant = build_messages(rec, hybrid=True)
    prefix_text = tokenizer.apply_chat_template(prefix_messages, tokenize=False, add_generation_prompt=True)
    full_text = tokenizer.apply_chat_template(prefix_messages + [assistant], tokenize=False, add_generation_prompt=False)
    if not full_text.startswith(prefix_text):
        raise ValueError("chat template prefix mismatch")
    supervised_text = full_text[len(prefix_text):]
    action = compact_action(rec["target"])
    if not supervised_text.startswith(action):
        raise ValueError("supervised span does not start with canonical action")
    full = process_text_image(processor, full_text, image)
    prefix = process_text_image(processor, prefix_text, image)
    input_ids = full["input_ids"]
    prefix_len = int(prefix["input_ids"].shape[1])
    total_len = int(input_ids.shape[1])
    if total_len > max_total_tokens:
        raise ValueError(f"example exceeds max_total_tokens: {total_len}>{max_total_tokens}")
    if prefix_len >= total_len:
        raise ValueError("no supervised tokens remain")
    import torch
    labels = input_ids.clone()
    labels[:, :prefix_len] = -100
    supervised_ids = labels[0][labels[0] != -100]
    if len(supervised_ids) == 0:
        raise ValueError("empty supervised span")
    decoded = tokenizer.decode(supervised_ids, skip_special_tokens=False)
    decoded_action = decoded.split("<|im_end|>", 1)[0]
    roundtrip_ok = decoded_action == action
    image_token_count = int((input_ids == 248056).sum().item())
    grid = full.get("image_grid_thw")
    return {
        "decision_id": rec["decision_id"],
        "full": full,
        "labels": labels,
        "prefix_len": prefix_len,
        "total_len": total_len,
        "supervised_len": int(len(supervised_ids)),
        "decoded_action": decoded_action,
        "canonical_action": action,
        "roundtrip_ok": roundtrip_ok,
        "image_token_count": image_token_count,
        "image_grid_thw": grid.tolist() if grid is not None else None,
        "image_size": list(image.size),
    }


def collate(examples, pad_token_id=248044):
    import torch
    max_len = max(ex["input_ids"].shape[1] for ex in examples)
    input_ids = []
    attention = []
    labels = []
    for ex in examples:
        ids = ex["input_ids"][0]
        lab = ex["labels"][0]
        pad = max_len - ids.shape[0]
        input_ids.append(torch.nn.functional.pad(ids, (0, pad), value=pad_token_id))
        attention.append(torch.nn.functional.pad(torch.ones_like(ids), (0, pad), value=0))
        labels.append(torch.nn.functional.pad(lab, (0, pad), value=-100))
    pixel_values = torch.cat([ex["pixel_values"] for ex in examples], dim=0) if all("pixel_values" in ex for ex in examples) else None
    grids = torch.cat([ex["image_grid_thw"] for ex in examples], dim=0) if all("image_grid_thw" in ex for ex in examples) else None
    batch = {"input_ids": torch.stack(input_ids), "attention_mask": torch.stack(attention), "labels": torch.stack(labels)}
    if pixel_values is not None:
        batch["pixel_values"] = pixel_values
    if grids is not None:
        batch["image_grid_thw"] = grids
    return batch


def flat_features(prepared):
    out = dict(prepared["full"])
    out["labels"] = prepared["labels"]
    out["input_ids"] = prepared["full"]["input_ids"]
    return out


def point_transform(width, height):
    from transformers.models.qwen2_vl.image_processing_qwen2_vl import smart_resize
    factor = 16 * 2
    resized_h, resized_w = smart_resize(height, width, factor=factor, min_pixels=65536, max_pixels=16777216)
    return {
        "input": [width, height],
        "resized": [resized_w, resized_h],
        "x_scale": resized_w / width,
        "y_scale": resized_h / height,
    }


def iter_canonical_decisions(limit=None):
    root = PROJECT_ROOT / "data" / "episodes"
    by_family = {}
    for path in sorted(root.glob("*/*/decisions.jsonl")):
        for rec in read_jsonl(path):
            grade = rec.get("audit_only", {}).get("grade")
            verified = rec.get("audit_only", {}).get("episode_verified") is True or grade == "B"
            if grade in ("A", "B") and rec.get("audit_only", {}).get("step_verified") and verified:
                by_family.setdefault(rec.get("task", {}).get("family", "unknown"), []).append(rec)
    yielded = 0
    round_index = 0
    while True:
        any_yielded = False
        for family in sorted(by_family):
            rows = by_family[family]
            if round_index < len(rows):
                yield rows[round_index]
                yielded += 1
                any_yielded = True
                if limit and yielded >= limit:
                    return
        if not any_yielded:
            return
        round_index += 1


def iter_export_decisions(root, limit=None):
    from loader import SlipstreamDataset
    ds = SlipstreamDataset(root)
    by_family = {}
    row_count = 0
    for rec in ds.iter_decisions("train"):
        row_count += 1
        family = rec.get("task", {}).get("family", "unknown")
        if family not in by_family:
            by_family[family] = rec
        if len(by_family) >= (limit or 0) or row_count >= 1000:
            break
    records = list(by_family.values())
    if limit and len(records) < limit:
        for rec in ds.iter_decisions("train"):
            if len(records) >= limit:
                break
            if all(x.get("decision_id") != rec.get("decision_id") for x in records):
                records.append(rec)
    return ds, records[:limit] if limit else records


def run_cpu_preprocessing_check(sample_count=6, batch_size=2, export_root=None, write_report=True):
    started = time.time()
    pin = pin_metadata()
    tokenizer, processor = load_processors()
    export_root = Path(export_root) if export_root else PROJECT_ROOT / "data" / "exports" / "current"
    image_loader = None
    input_source = "canonical_episodes"
    if (export_root / "manifest.json").exists() and (export_root / "media_manifest.jsonl").exists():
        try:
            export_ds, records = iter_export_decisions(export_root, limit=sample_count)
            image_loader = export_ds.load_image
            input_source = "portable_export"
        except Exception:
            records = []
    else:
        records = []
    if not records:
        records = list(iter_canonical_decisions(limit=sample_count))
    if not records:
        raise RuntimeError("no export-eligible canonical decisions available")
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    prepared = []
    errors = []
    for rec in records:
        try:
            ex = prepare_example(rec, tokenizer, processor, image_loader=image_loader)
            prepared.append(ex)
        except Exception as exc:
            errors.append({"decision_id": rec.get("decision_id"), "error": str(exc)})
    if errors or not prepared:
        raise RuntimeError(f"preparation failed: {errors}")
    flattened = [flat_features(x) for x in prepared]
    batch = collate(flattened[: min(batch_size, len(flattened))])
    lengths = sorted(x["total_len"] for x in prepared)
    vision = sorted(x["image_token_count"] for x in prepared)
    rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    ids = batch["input_ids"]
    labels = batch["labels"]
    checks = {
        "all_roundtrip_actions": all(x["roundtrip_ok"] for x in prepared),
        "assistant_supervised_token_present": bool((labels != -100).sum().item() > 0),
        "attention_shape_agrees": batch["attention_mask"].shape == ids.shape,
        "label_shape_agrees": labels.shape == ids.shape,
        "image_grid_present": "image_grid_thw" in batch,
        "pixel_values_present": "pixel_values" in batch,
        "no_weight_files_downloaded": pin["weights_downloaded"] is False,
        "padding_masked": bool((labels[batch["attention_mask"] == 0] == -100).all().item()) if bool((batch["attention_mask"] == 0).any().item()) else True,
    }
    transforms = [point_transform(*x["image_size"]) for x in prepared]
    report = {
        "schema_version": "slipstream.preprocessing_compatibility.v1",
        "created_at": utc_now(),
        "model_repo": MODEL_REPO,
        "revision": MODEL_REVISION,
        "cpu_preprocessing_verified": all(checks.values()),
        "sample_count": len(prepared),
        "input_source": input_source,
        "batch_size_tested": min(batch_size, len(flattened)),
        "elapsed_seconds": round(time.time() - started, 3),
        "token_lengths": {"min": lengths[0], "max": lengths[-1], "median": lengths[len(lengths)//2]},
        "visual_tokens": {"min": vision[0], "max": vision[-1], "median": vision[len(vision)//2]},
        "memory": {"ru_maxrss_before_mb": round(rss_before / 1024 / 1024, 1), "ru_maxrss_after_mb": round(rss_after / 1024 / 1024, 1), "delta_mb": round((rss_after - rss_before) / 1024 / 1024, 1), "ru_maxrss_unit_note": "macOS ru_maxrss bytes normalized to MiB"},
        "batch_shapes": {k: list(v.shape) for k, v in batch.items()},
        "point_transforms": transforms,
        "checks": checks,
        "errors": errors,
        "notes": [
            "CPU preprocessing only; no model weights, optimizer, gradient, forward pass, training, endpoint, or student benchmark used.",
            "The official Qwen chat template emits an empty think block in the assistant prefix; that prefix is fully masked. Supervision starts at the canonical compact action and includes the template end boundary.",
        ],
    }
    if write_report:
        write_json_atomic(REPORTS_ROOT / "preprocessing-compatibility.json", report)
    return report
