# Slipstream training handoff

Consumer-facing contract for training on the exported corpus. Everything here is
verifiable from the export itself; when in doubt trust `SHA256SUMS` and
`views-manifest.json` over this document.

## 1. What you receive

```
data/exports/current/          (or a frozen release directory)
  train/  dev/  eval/          canonical decision shards, jsonl.gz (+ parquet)
  sft/
    vision/                    image + goal + feedback -> action      (set-of-marks images)
    hybrid/                    image + textual control list -> action
    structured/                textual control list only -> action    (no image)
    line_dsl/                  hybrid content, compact one-line action syntax
    recovery/                  subset of rows involving correction/recovery
    sequences/                 short multi-action sequences with re-observation boundary
  media/                       content-addressed webp frames (hardlinkable)
  media_manifest.jsonl         image path -> portable media file mapping
  SHA256SUMS                   sha256 for every immutable shard and media file
  views-manifest.json          per-view row counts and shard checksums
  curriculum-manifest.json     suggested 4-pool sampling curriculum
  sample-pack/                 24-row self-contained inspection pack
data/exports/evaluation/       sealed evaluation pack (cases + media; answers stay sealed)
```

Canonical shards and media are immutable and append-only. Verify integrity with
`sha256sum -c SHA256SUMS` (or the repo verifier) before training.

## 2. Decision semantics

One canonical decision is: **goal + observation + recent history + execution
feedback -> one target action**. Rows are deterministic and deduplicated by
`decision_id`; episode order is by `step`.

Key row fields (vision/hybrid):

- `goal` — natural language task instruction for the episode.
- `recent` — last actions taken (op + control/point), up to 4.
- `execution_feedback` — outcomes of recent steps: verification pass/fail and
  dispatch latency; `null` for older rows.
- `held_modifiers` — modifier keys currently held (e.g. `["shift"]`).
- `frame_state` — `settled`/`transient`/`unknown`; transient frames follow
  disturbances and expect re-observation rather than action.
- `image`, `image_sha256`, `size_px` — the observation frame.
- `action` — the supervised target (see contract below).
- `controls` (hybrid/structured/line_dsl) — flattened interactive elements with
  `ref`, `role`, `label`, `box` (image pixels, `[left,top,right,bottom)`).

## 3. Action contract (`slipstream.action.v1`)

```json
{"op": "type",  "control_key": "request_id", "ref": "e7v9vp", "text": "AR-7710-00043"}
{"op": "click", "control_key": "submit", "ref": "euntyw"}
{"op": "select", "control_key": "vendor", "ref": "e3qwca", "value": "Beacon Plumbing"}
{"op": "click", "point": [512, 344]}
{"op": "shortcut", "keys": ["cmd", "s"], "release": "all"}
{"op": "key_down", "key": "shift"}   /   {"op": "key_up", "key": "shift"}
{"op": "batch", "actions": [{"op": "press_key", "key": "enter"}, {"op": "press_key", "key": "escape"}]}
{"op": "observe", "reason": "stale_frame_reobservation"}
{"op": "report_result", "result": "submitted"}
```

- `ref` is the per-page element token. **In vision rows the ref is readable in the
  image itself** (set-of-marks chips, see §4). In hybrid/structured rows it appears
  in the textual control list. Public-import rows (gui360/webchain provenance) use
  coordinate `point` actions instead of refs — no marks needed.
- `release` on shortcuts: `all` (default) releases every modifier after the chord;
  `none` keeps them held (watch `held_modifiers` in later rows); `keys` releases a subset.
- `batch` is a short atomic burst; the following frame is always a fresh observation.

## 4. Set-of-marks vision grounding

Vision and sequence images carry small labelled chips drawn at each interactive
control: the chip text **is the ref** the target action cites. The model must read
the chip of the element it wants to act on — this is intentional and is what makes
the labels learnable from pixels alone. Rows with `marks: "set_of_refs.v1"` are
marked; rows without the field are either point-action public imports (no refs)
or frames without flattenable controls (a minority of cross-app frames).

Do not strip or downscale below chip legibility when preprocessing: chips are
rendered for 768px-wide frames and survive the standard resize. If you re-render
frames at higher resolution from source media, re-render marks instead of scaling.

## 5. Recommended loading

```python
from loader import SlipstreamSampler          # repo: src/loader.py
sampler = SlipstreamSampler(export_root, seed=0)
for row in sampler.iter_rows(split="train", views=("vision", "hybrid"),
                             shuffle=True, deduplicate=True):
    ...
```

- `deduplicate=True` (default) yields each canonical `decision_id` once across
  views — never oversample a decision because it exists in several views.
- The default sampler view is `vision`. `curriculum-manifest.json` proposes four
  equally weighted pools (target selection → structure fast paths → multi-step →
  recovery/cross-app).
- `line_dsl` rows serialize the same semantics as one line, e.g.
  `type control_key="request_id" ref="e7v9vp" text="AR-7710-00043"` — cheaper for
  a 2B decoder; parse with `src/action_line.py` before dispatch.

## 6. Qwen3.5-2B-Base preprocessing

`src/qwen_preprocess.py` is the pinned preprocessing lock: chat template,
image-token layout, supervised-span masking (prefix masked to -100, action tokens
supervised), roundtrip decode check. CPU validation passes on the export
(~1.7k tokens/example typical, hard limit 8192). Run
`PYTHONPATH=src .venv/bin/python src/slipstream.py preprocess-check` against any
new export before training.

## 7. Splits and leakage control

- Split assignment is by leakage group hash (5% eval / 10% dev / 85% train) with
  content stickiness: any frame/goal hash already present in one split inherits
  that split, so regenerated duplicates can never cross splits.
- Audited invariant at export time: zero cross-split `frame_hash`/`goal_hash`
  conflicts. The eval pack is independently generated with reserved seeds —
  no overlap with collection episodes.
- Legacy conservative overrides pin a small number of duplicate clusters entirely
  to holdout; they shrink train volume slightly by design.

## 8. Evaluation

`data/exports/evaluation/` contains 4,000 sealed cases across 8 categories
(visual target, browser workflow, native Mac, cross-app, recovery, concurrent
user, long workflow, timed challenge). Answers stay sealed — scoring runs through
`src/evalpack.py` harness functions, never by reading answers into the model.
The harness self-test (reference passes, broken behavior rejected) must pass
before any benchmark run.

## 9. Grades and provenance

- gradeA: outcome independently verified in the live environment. Controlled web,
  native Mac and cross-app rows are gradeA.
- gradeB: curated imports (gui360, webchain) with admission checks but no live
  outcome proof.
- Every row carries provenance: source id, actor (`scripted_expert` or upstream),
  synthetic flag. Generated fixtures use synthetic identities only; no human
  demonstration is claimed for generated rows.

## 10. Known limitations (read before training)

1. **Template concentration.** Controlled web fixtures are synthetic forms; a
   positional action lookup still predicts a large fraction of submit/confirm
   tail steps. Field order is shuffled per episode (since 2026-12-15) but layout
   diversity is limited. Treat benchmark accuracy on controlled fixtures as an
   upper bound, not evidence of general computer use.
2. **Cross-app grounding.** ~27% of cross-app frames lack flattened controls;
   vision rows there are unmarked and the browser half of cross episodes has no
   DOM control list in any view.
3. **Native diversity.** Native Mac volume is dominated by one synthetic
   application family (NativeOps); real-app coverage (TextEdit/Finder) is thin.
4. **Public imports are coordinate-only.** gui360/webchain rows predict points,
   not refs — mixing both action styles is intentional but you may want to
   weight or separate them.
5. **No dynamic environments.** Fixtures are static unless a row is explicitly a
   recovery/interruption variant; real-world noise (latency, popups, user
   interference) is only represented in the recovery/interruption subset.
6. **Pre-shuffle episodes.** Rows collected before the field-order shuffle retain
   positional predictability within their family. They are not excluded; the
   mixture still teaches correct perception, but the shortcut exists in data
   collected before 2026-12-15T17:00Z.

## 11. Pilot freeze

`data/pilot/current/` is a self-contained 50k-row gradeA family-capped subset
(vision/hybrid/structured/line_dsl + media + checksums) intended for the first
training pilot. Prefer it over sampling the full export for initial experiments:
its mixture is deliberate and validated end-to-end (checksums, marks, Qwen CPU
preprocessing).
