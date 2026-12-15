# Slipstream corpus data card (frozen 2026-12-15 release candidate)

## Summary
211,393 verified decisions (train 140,639 / dev 28,379 / eval 42,375) across
30,351 episodes of real macOS GUI operation: controlled web fixtures, native
Mac applications, cross-app handoffs, and public desktop/web imports. Built for
supervised fine-tuning of Qwen3.5-2B-Base as a computer-use operator.

## Composition (train split)
| origin | rows | notes |
|---|---|---|
| controlled_web | 72,362 | synthetic operations fixtures, shuffled field order |
| public_desktop | 29,775 | GUI-360 imports (point-coordinate actions) |
| native_mac | 19,928 | NativeOps synthetic app, TextEdit, Finder, workbench |
| cross_app | 7,582 | browser↔TextEdit handoffs with environmental noise |
| grounding | 7,474 | localization supervision |
| public_web | 3,518 | webchain imports |

## Collection and verification method
- Every episode executed by a programmatic actor against live applications;
  final outcomes verified against independent environment state (server-side
  artifacts, filesystem state), never by actor self-report alone.
- Grades: A = full verification pass; B = minor capture defects; C/excluded
  rows never enter the export.
- Deduplication: content keys across decision, frame and goal level;
  split stickiness prevents cross-split leakage (export-eligible rows only).
- Pre-shuffle episodes (254,129 rows) superseded and excluded: they carried a
  positional shortcut (76% of actions predictable ignoring pixels). Replacement
  episodes shuffle field order per episode; post-fix fill-step predictability
  ~50%, near the structural floor of fixed submit/validate steps.

## Action contract (v2, spec item 2)
- Model-facing serialization strips `control_key`, `edit_index`, `context`,
  selectors, fixture IDs and generator annotations — in JSON views, line DSL,
  histories, feedback, nested batches and sequences. They remain only in
  canonical episode records as private audit metadata.
- Every target `ref` resolves to exactly one control in the same observation
  (audited 3,062/3,062). Executors resolve refs to controls at dispatch time.

## Visual grounding (spec item 3/4)
- Set-of-marks v2: refs rendered as legible chips on vision-view images with
  per-image coordinate transform inference (screen-absolute vs image-pixel vs
  source-scale historically mixed; inference verified visually across web,
  native fullscreen and window captures).
- Hybrid/structured control boxes normalized to true image pixels.
- Vision rows with wholly-offscreen targets are excluded (such rows remain in
  hybrid/structured where textual offscreen positions are legitimate and the
  DOM executor can reveal them).
- Sequences split at any point requiring fresh observation; no sequence asks
  for a ref absent from the first frame.

## Known limitations (honest register)
1. Template concentration: controlled web and NativeOps are synthetic fixture
   families; layout diversity within families is limited. Real-app diversity
   (item 6) improved during the freeze (native 10.7k→19.9k) but remains the
   weakest axis. Only ~70 Finder rows.
2. Cross-app frames contain genuine macOS environmental noise: notification
   banners, a screen-recording permission dialog, menu-bar state. This is
   documented rather than hidden; it is the cost of real desktop capture.
3. ~27% of cross-app observations lack AX controls; those rows train
   vision-only without marks fallback.
4. Eval split (42k) is larger than dev (28k) — an artifact of split-stickiness
   snowballing during regeneration; harmless for training but nonstandard.
5. Eval pack covers 6 base task families; timed/long/concurrent verification
   is environment-backed but the matrix over outcome types is thinner than
   the spec ideal.
6. The blind audit (item 8) is automated consistency checking plus agent
   visual review of stratified frames — not human review. Labelled as such.
7. gui360/webchain imports use point coordinates without refs or marks.

## Audit summary (spec items 8/9)
- Automated stratified audit: 999 decisions, 99.5% clean alignment; zero
  defects in native/cross/public groups; sole residue 5 offscreen-target rows
  (handled by vision filtering). See reports/blind-audit.json.
- Eval harness: correct/wrong/missing/partial matrix passes 32/32 including
  the grid-checker fix (166 cases that could reject correct results).
- Release validation: checksums, image decode, action parse, ref resolution,
  split disjointness, view joins, corruption injection — see
  src/release_validate.py output in the final report.

## Usage rights
Synthetic fixtures and generated content: no external rights concerns.
Public imports: see SOURCES.md/ATTRIBUTION.md for provenance and licensing.
