"""Slipstream v2 hybrid input contract and Qwen training adapter."""

import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SYSTEM = (
    "You operate a desktop or browser. Return one compact JSON action for the current "
    "observation. Use only current refs. A ref identifies a control, including controls "
    "the executor can scroll into view. For Tab, ref denotes the destination focus. "
    "Use integer image pixels from the top left for point actions. For a locate task, return locate and a point. Report a result only when supported by the observed state."
)


def compact(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def messages(prompt):
    return [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": [{"type": "image"}, {"type": "text", "text": prompt}],
        },
    ]


def processor():
    from transformers import AutoProcessor

    return AutoProcessor.from_pretrained(ROOT / "processor", local_files_only=True)


def collate(rows, processor):
    """Return a model-ready batch. Only the action and its terminator receive loss."""
    from PIL import Image

    tokenizer = processor.tokenizer
    texts, images, targets = [], [], []
    for row in rows:
        prompt = tokenizer.apply_chat_template(
            messages(row["prompt"]), tokenize=False, add_generation_prompt=True
        )
        target = row["action"] + "<|im_end|>"
        texts.append(prompt + target)
        targets.append(target)
        with Image.open(io.BytesIO(row["image"])) as picture:
            images.append(picture.convert("RGB"))
    batch = processor(
        text=texts, images=images, return_tensors="pt", padding=True, truncation=False
    )
    if batch["input_ids"].shape[1] > 8192:
        raise ValueError("Context exceeds 8192 tokens")
    labels = batch["input_ids"].new_full(batch["input_ids"].shape, -100)
    for i, ids in enumerate(tokenizer(targets, add_special_tokens=False)["input_ids"]):
        positions = batch["attention_mask"][i].nonzero().flatten()[-len(ids) :]
        actual = batch["input_ids"][i, positions]
        if actual.tolist() != ids:
            raise ValueError(f"Assistant token mismatch for {rows[i]['decision_id']}")
        labels[i, positions] = actual
    batch["labels"] = labels
    return batch
