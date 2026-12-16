# Dataset provenance and limitations

## Original v2 export

The source is the supplied slipstream-release-v2/extracted/exports/current directory. All 363,787 entries in its checksum list matched. All 95,056 entries in the separate v2 pilot list also matched. The pilot repeats training decisions and contributes no additional rows. The original 50K overlaps the new training split by 14,264 decision IDs. Older generated forms were superseded during the field-order repair. They were not added back. The release's export-verify.json concerns an older 312,925-row snapshot. This package uses fresh counts and independent checks from the actual delivered 211,393-row release.

The corpus contains 140,639 training decisions, 28,379 development decisions and 42,375 evaluation decisions. All 99,872 grade-A training records report successful step and episode verification. Grades are source labels. The former 80.7% grade-A figure combines all splits. The training split alone is 71.0% grade A.

The core uses the hybrid JSON view with clean frames. No canonical audit fields, future outcomes, fixture identifiers from metadata, timing side channels, hidden control keys or edit indices enter prompts or target JSON. Screenshot pixels can still include visible fixture text. The supplied training handoff contains stale examples with private keys. Follow contract.py and slipstream.py for the actual serialization.

References are assigned afresh per decision after a deterministic shuffle. Keep the reverse map in the executor. Where two unrelated controls have the same old ID, neither may be targeted ambiguously. At inference, assign unique runtime handles before presentation. Do not resolve an action through duplicate old handles. Past references are represented with their prior role and label when available. Only current references are valid targets. For native operations, the redundant accessibility tree and duplicate geometry are excluded. Where a current ref exists the executor uses it, including scrolling off-screen controls into view. Public point targets use integer top-left image pixels in the supplied size. A locate operation is a localization answer and should not be executed as a click.

## Issues found in the supplied views

- The NativeOps view had 9,185 target boxes shared with a later ref. Visual inspection confirmed overprinted target chips. Use the clean hybrid images rather than marked frames. A valid ref could still have an unusable visual label.
- 8,157 multi-action sequences ended with report_result, including 6,116 immediately following a click. The first run uses individual observed decisions and existing atomic batch actions. A state-changing click needs new evidence before an outcome report.
- 18 point targets outside the native frame also had a valid ref. The redundant point was removed. The two rows with duplicate candidate refs had unambiguous target refs.
- The optional public pool omits 435 rows with conflicting labels and 219 exact repeats after normalization. One Unicode text target requires a JSON escape for a combining mark. The decoded action preserves the original string exactly.
- The 685 off-screen web targets in the hybrid training split require a scroll-capable controller. Structured controls must be available at inference. The core is mostly synthetic. WebOps and NativeOps together provide 84,170 examples, and Finder supplies only 72. Single-action results alone will overstate generalization if similar templates recur.
- The separate v2 evaluation data contains two NativeOps episodes missing step 12. These are listed in receipts/triage.log. Keep them out of longitudinal success metrics pending review. Exact disjointness does not establish absence of near-duplicates.

## New public training data

[AgentNet, OpenCUA Authors](https://huggingface.co/datasets/xlangai/AgentNet/tree/d76ee50a63fad81cfdbe576416757d7c2091ed50) is pinned to d76ee50a63fad81cfdbe576416757d7c2091ed50. See licenses/AgentNet.txt for the MIT notice. Selected Darwin tasks from the training demonstrations had a reported successful outcome, alignment at least 9, efficiency at least 8, an allowed desktop application and no listed website. Use only contiguous click prefixes marked correct and nonredundant by the following step. Original task instructions, fresh screenshots, prior clicks and normalized-to-pixel targets are used. No chain of thought, future reflection or generated code is a model input. Downloaded both metadata files against upstream SHA-256 and selectively read the image archive with per-entry size, name, CRC and aspect checks. The final 695 examples span 182 Mac tasks. They do not assert 182 complete workflows.

[Webintosh, Chengheng Li-Chen](https://huggingface.co/datasets/Chengheng/Webintosh/tree/7709afcb895aa7a3e39e2aa10406b930ad3956f8) is pinned to 7709afcb895aa7a3e39e2aa10406b930ad3956f8. See licenses/Webintosh-Apache-2.0.txt. This is a web simulation of a Mac interface. Only positive descriptive targets matching an accessible name, with in-frame boxes and a minimum visible size, were eligible. One screen per selected training trajectory, up to six targets per screen. 5,016 training labels on 959 screens. The 57 held-out cases use separately sourced validation trajectories and unseen referring expressions. Original PNG and annotation hashes matched the pinned metadata. Coordinates were transformed using the logical image size and the actual resized frame. Labels are center points. Evaluation boxes stay outside model inputs. Both sources were resized and WebP encoded locally.

## Optional public pool from the supplied export

The extra pool contains 36,608 GUI-360 rows and 3,505 WebChain rows. See licenses/Original-v2-attribution.md for the original export's records, including the historical hold on the two newly pinned sources. Those two holds concerned the older export. Keep the source notes with the data. The optional Windows data has different shortcuts, interaction conventions and strongly repeated Office tasks. Its source mirror has a license metadata discrepancy. WebChain lacks independent full-episode verification. The default excludes both.

- [GUI-360](https://huggingface.co/datasets/cua-lite/GUI-360/tree/c6195ff35021eebb35b1335893c2b6aa824aeadf), revision c6195ff35021eebb35b1335893c2b6aa824aeadf. Pinned upstream vyokky/GUI-360 declares MIT per the supplied source register. Mirror metadata says other.
- [WebChain](https://huggingface.co/datasets/webagentlab/webchain/tree/59ab57fea3d6270c260b6603418afb93dee8c1ce), revision 59ab57fea3d6270c260b6603418afb93dee8c1ce, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Converted trace actions to compact JSON, removed redundant boxes and rounded coordinates.

## Handling

The data remains local. The source privacy report describes a sample. Neither those checks nor the local automated audit establish that every screenshot is free of personal information. Keep the package private. Review screenshot privacy and applicable source terms before external use or distribution. The full source downloads, curation scripts and triage CSV remain in the separate Slipstream-v2-review directory. No screenshot is sent to a remote training service by these preparation scripts.
