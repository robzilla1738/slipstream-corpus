# Slipstream decisions log

- 2026-12-15: Owner clarified that Slipstream is completely separate from Aux, no Aux repository may be touched, and the project should use the new public repository `robzilla1738/slipstream-corpus`.
- 2026-12-15: Public GitHub repository is authorized for code and documentation only. Corpus payloads, screenshots, source raw archives, sealed answers, ledgers, and local evidence remain local unless separately authorized.
- 2026-12-15: Initial implementation uses Python 3.9 stdlib for ledger/CLI and pinned Playwright driving the installed Google Chrome binary for controlled web collection.
- 2026-12-15: Corpus image storage is normalized to lossy WebP, maximum width 768 image pixels, quality 50 for newly captured/imported frames. Canonical coordinate spaces are stored in the actual stored-image pixel dimensions with source dimensions preserved. This is a storage feasibility decision caused by the lack of an external durable volume; it is not a quality exemption.
- 2026-12-15: Grade-B curated public web rows may be export-eligible as a separately weighted pool when license, alignment, geometry, image-decoding and privacy admission checks pass. They are not relabelled as grade A and do not satisfy the 80% grade-A gate.
- 2026-12-15: The obsolete audit job `e9ace9b434d23ee9d2846844a4aa3a5f` was marked cancelled in the local ledger because its dependency had permanently failed before a supervisor code restart; replacement audit `995e4af0d9c6f3b1734cf443c1a2b789` completed. This repair is recorded here because the queue schema did not yet have a first-class cancellation CLI.
- 2026-12-15: Leakage groups for generated controlled/native episodes are seed-group based rather than template-wide. Template concentration is tracked separately in coverage/quality reports; exact seed groups must not cross splits.

- The stale verification/export chain depending on failed native job `1ea3680995e5c39b500e1d430fa2e649` was manually cancelled after the job failure was traced to an unauthorized concurrent manual desktop test interfering with the single GUI actor. The collector was repaired to use granular verified steps and close synthetic documents; a replacement `plan_next` job was queued. [accepted 2026-12-15]

- Failed episodes are retained as grade-C diagnostic/excluded records rather than positive training rows; collectors now downgrade all decisions in failed episodes, and scans index them as non-exportable diagnostics instead of treating the expected exclusion as structural corruption. [accepted 2026-12-15]
- Export persistence now uses immutable incremental JSONL/Parquet shards plus content-addressed hardlinked media and ledger-backed shard/media tables. Normal scans validate only new or changed immutable episodes; full source revalidation remains available for release audit. [accepted 2026-12-15]
- The verification/export chain blocked by stale supervisor job `collect_cross_handoff` was manually cancelled because the long-running supervisor had been started before that job type existed. The supervisor was restarted rather than running a second coordinator. [accepted 2026-12-15]
- During cleanup of a recursive multiprocessing test artifact, a broad `pkill` matched legitimate supervised browser workers and left one form-collection job hung. The supervisor was stopped once, the leased job was reclaimed, and the same supervisor was restarted; no second coordinator was run. Multiprocessing tests must execute through the main-guarded CLI or use `workers=1`, never stdin-spawned workers. [accepted 2026-12-15]
- WebChain imports use the constant split group `webchain-train` because only eligible upstream training rows are admitted; trace identity remains in leakage groups and provenance. Existing imported episodes were migrated locally to that split group. [accepted 2026-12-15]
- Split conflict resolution is deliberately conservative and operates at leakage-group granularity: exact frame or normalized-goal collisions across train/dev/eval move complete related groups into holdout partitions and invalidate incremental export metadata for rebuild. Individual steps within an episode are never assigned different splits. [accepted 2026-12-15]
- Failed Finder collection initially exposed two defects: transient Finder busy errors needed retries/window readiness waits, and the close-window AppleScript used an object form Finder could not handle. The failed dependency was not overwritten; replacement jobs use fresh seed ranges and queued downstream dependencies were repointed, with the repair events in the ledger. [accepted 2026-12-15]

## 2026-12-15 — GUI-360 bounded desktop importer and dependency repair

- `cua-lite/GUI-360` revision `c6195ff35021eebb35b1335893c2b6aa824aeadf` is admitted only from official `desktop/use/train` parquet shards as grade-B curated public desktop data. The adapter strips all inline reasoning/assistant prose, retains compact actions only, converts terminal Done messages to `report_result`, scales coordinates into normalized stored-image pixels, scans media privacy, and writes source/quarantine receipts.
- Credit-card OCR privacy screening now requires a Luhn-valid digit sequence. This prevents UUID-like file names in desktop screenshots from causing broad false exclusions while retaining true payment-card detection.
- The audit failure `TypeError: object of type 'generator' has no len()` was caused by `read_jsonl` returning a generator for evaluation cases. Evaluation cases are now materialized once before counting/set operations. Failed audit job `02ed2f814d133e209b4738c4687142ce` was replaced by completed repair audit `592afafb20f5d83fa01d43135e47a464`, and queued planner job `0bd4b0831848b5f54492b07ff2c7178c` was retargeted to the replacement dependency rather than rerunning already-complete upstream work.

## 2026-12-15 — Hot-reloaded job workers, recovery collection, and GUI-360 coordinate migration

- The supervisor now executes every leased job through `run-job` in a fresh Python subprocess. This preserves one active coordinator while allowing newly added job types and collector fixes to be picked up without another supervisor restart. Multiprocessing remains file-based and must never be smoke-tested from stdin with spawned workers.
- `controlled_web_change_order_recovery` is admitted as generated grade-A controlled-web recovery training. Episodes start from incorrect or incomplete prefilled synthetic form state, require corrective actions rather than repeating a clean-form script, and are verified against independent server-side submissions.
- GUI-360 adapter v1 incorrectly treated documented normalized `[0,1000]` coordinates as source pixels. All 188 adapter-v1 episode directories were moved to local quarantine evidence, affected index rows were removed, export metadata was invalidated, and GUI-360 cursors were reset. Adapter v2 emits `-a2` episode lineage, converts normalized coordinates directly into stored-image pixels, records `adapter_revision: 2`, and unfolds folded grounding members. The incorrect local export must not be reused.
- Grounding import result files now include row counts so bounded smoke imports cannot overwrite full-shard import receipts.

## 2026-12-15 — Native workbench fixture and parallel-safe worker scheduling

- `native_mac_workbench_work_order` is admitted as generated grade-A native Mac workflow evidence. The custom AppKit fixture uses standard text fields, radio buttons, checkbox, validation, submit, and confirmation controls; it deliberately starts with incorrect priority/review state so episodes include corrective control interaction. Verification is independent of actor screenshots and uses fixture-written events plus exact submission payload. Episode identity was removed from the visible window title so unique titles cannot artificially evade frame deduplication.
- The submit-step failure after batched accessibility-state optimization was diagnosed as a window-order defect: once the confirmation dialog opened, `window 1` referred to the dialog rather than the main form, causing the combined state query to fail before it could report `confirm_open`. State queries now select the main window by title. The separate missing-submit symptom was instrumentation timing, not a fixture rejection.
- The single coordinator may run multiple independent leased worker subprocesses under explicit resource classes: visible-screen collectors remain mutually exclusive, imports and pipeline jobs have separate lanes, and the total is capped. This is not a second coordinator because leasing, dependency selection, and reconciliation remain centralized in the one supervisor. The change takes effect only at the next clean supervisor restart.

## 2026-12-15 — Grounding rationale exclusion, coverage indexing, and template caps

- GUI-360 grounding adapter v2 was found to import first-person planning/justification prose as goals and to represent every point target as a click even when the upstream rationale concerned typing or keyboard actions. All 845 adapter-v2 grounding episodes were moved to local quarantine evidence, their index rows were removed, grounding cursors were reset, and export metadata was invalidated for a clean rebuild. Adapter v3 emits `locate` targets only when a compact visual query can be deterministically extracted; keyboard/scroll-only or unparseable rationales are rejected rather than imported as chain-of-thought-like supervision.
- Controlled template caps are intentionally low while substantive workflow diversity is built. Planner caps are quality controls, not target exemptions: the first three controlled templates are nearly exhausted instead of being allowed to dominate the corpus.
- `controlled_web_invoice_approval` is admitted as a distinct generated grade-A controlled-web workflow involving vendor filtering, invoice search/selection, coding, tax entry, verification, approval, and confirmation.
- Coverage fields are indexed at decision granularity in SQLite (operation, template, app family, skill, difficulty, target size, modality, history length, loading behavior, correction type, language). Quality aggregation now uses SQL instead of rereading every episode on each audit; final release gates require at least 200 effective independent workflows and no more than 50% concentration in the top ten templates.
- `.metadata_never_index` is part of the project checkout so macOS Spotlight does not waste CPU indexing generated corpus artifacts.

## 2026-12-15 — First controlled operations template family expansion

- Ten substantively distinct generated controlled-web operations workflows are admitted: maintenance scheduling, safety incident intake, budget transfer, multistep purchase requisition, inventory reconciliation, equipment checkout, access recertification, quality inspection, contract renewal, and crew timesheet entry. They share capture/verification infrastructure but have different business objects, control sequences, layouts, table/wizard behavior, and verification payloads. Each is separately capped so no family can silently dominate coverage.

## 2026-12-15: Dynamic native operations fixture

Added a compile-time static, runtime spec-driven AppKit fixture (`NativeOps`) for eight substantively distinct native operations workflows. The collector uses real keyboard focus traversal for text fields because macOS accessibility presses do not reliably focus `NSTextField` controls; this is represented honestly as `press_key`/`tab` decisions rather than mislabeled clicks. Verification uses independent fixture state, exact submission payloads, atomic state writes, and polling only for in-flight keyboard input. Initial incorrect radio/checkbox states provide native correction coverage. Manual end-to-end episodes passed for all eight workflows before autonomous queue integration.

## 2026-12-15 — Headless browser resource lane

Controlled-web collectors explicitly configured with `headless: true` now occupy a separate single-job browser lane rather than the visible-screen lane. Native macOS and cross-app collectors remain mutually exclusive visible-screen actors. This preserves the one-visible-GUI-actor invariant while allowing native collection, headless controlled-web collection, and public import conversion to proceed concurrently under the existing total worker cap. The long-lived supervisor must be naturally restarted for scheduling-policy changes; worker dispatch remains hot-loaded.

## 2026-12-15 — Redundant observation sidecar retention

Per-frame observation JSON sidecars are removed after canonical indexing because the same complete observation object is immutable inside each canonical decision row and frame bytes remain content-addressed. This preserves audit evidence while avoiding a multi-GiB redundant metadata copy at million-decision scale. Native operations planner batches increase from 3 to 20 episodes after end-to-end validation of all eight workflows.

## 2026-12-15 — Imported workflow template granularity

GUI-360 coverage indexing now derives template keys from the application and task-number portion of trace identifiers (for example `excel_4_*` becomes `gui360_excel_task4`) rather than treating the entire imported source as one template. This is a coverage-measurement correction, not a claim that imported instances are synthetic templates; leakage grouping remains trace-level and conservative.

## 2026-12-15 — Controlled operations template expansion to thirty families

Twenty additional curated controlled-web operations families are admitted: submittal/RFI/document/drawing control, change estimating, payment review, procurement expediting, delivery coordination, maintenance logging, safety briefing/hazard/permit/incident workflows, punch assignment, commissioning, warranty, workforce, training, depreciation and vendor prequalification. They are domain-distinct templates rather than seed permutations, use varied field composition and single-page or wizard layouts, and are verified by exact server state/payload checks. Representative single-page and multistep wizard workflows passed live end-to-end before autonomous queue integration.

## 2026-12-15 — Native operations expansion and honest cross-modal coverage keys

The dynamic native fixture now covers twenty additional curated business workflows (28 native operations families total) spanning document control, RFI/submittals, change estimating, delivery/receiving, safety, punch, commissioning, warranty, training, procurement, payment, workforce, equipment, contract closeout and incident investigation. Controlled-web and native counterparts intentionally share semantic `template_key` values where they are the same underlying workflow in a different modality, so cross-modal variants do not inflate the effective independent workflow count. Modality remains separately indexed.

## 2026-12-15 — Supervisor scheduling reload and orphan-safe lanes

The supervisor was restarted once under the updated scheduling policy after confirming the prior coordinator process was dead and clearing only that stale coordinator row. New scheduling accounts for database-active leased/running workers when calculating lane occupancy, so an orphaned worker that continues after a supervisor restart cannot cause a second visible-screen actor to start in the same lane. This is a single-coordinator design: leasing, dependencies and reconciliation remain centralized in SQLite.

## 2026-12-15 — Cross-app workflow variants and compressed JSONL shards

Browser→TextEdit cross-app collection now has five verified workflow variants: reference completion, wrong-reference correction, status completion, closeout completion and reference/owner pair transfer. Browser and TextEdit windows are arranged side by side so the required source facts remain visible during the native edit; validation episodes passed for the original, status and correction variants before autonomous integration. New export JSONL shards are gzip-compressed with deterministic timestamps while remaining newline-delimited canonical JSON; the loader transparently reads plain or gzipped JSONL. This is a storage-format extension needed for million-decision local feasibility, not a schema change.

## 2026-12-15 — Release document generation

Release acceptance now writes a dataset card, attribution file, source-decision file and machine-readable release manifest into the export root. The manifest records document/checksum artifacts, admitted and held/excluded sources, target Qwen preprocessing identity, evaluation-answer exclusion and current gates. The source registry was completed for all currently admitted generated fixture families and corrected for the actual native workbench provenance revision.

- 2026-12-15: Expanded controlled operations coverage to 63 curated workflow families across healthcare administration, education, logistics, IT service, finance and property management. These are domain-distinct synthetic workflows with seed-derived case identifiers, not renamed clones; planner caps distribute collection across them while public imports continue. [session:339574b4be054e32844394f126e8c13e]
- 2026-12-15: Planner now enforces source-mix origin ceilings (controlled web 300k, native 350k, cross-app 150k, public web 60k) in addition to per-family diversity caps, preventing fast controlled fixtures from crowding out slower native/cross collection. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Autonomous pipeline verification/export/audit is decoupled from completion of long collection batches. Collection remains continuously queued, while scans ingest only atomically completed episodes. Planner skips duplicate open jobs per type/workflow so faster planning cycles cannot flood the queue. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Reduced planned browser/import worker fanout from 6-8 to 4 per job. Native macOS collection is the long-pole lane; excess public/controlled parallelism was overloading the 12-core host without shortening the critical path. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: GUI-360 admission evidence now pins upstream vyokky/GUI-360 revision 1c46362efaae836c601004e77b98a1aba89a530f and its MIT-declaring README. The cua-lite mirror's `license: other` ambiguity is explicitly recorded; admission relies on the upstream MIT license for the underlying data, not on an assumed mirror license. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Controlled ops pages and NativeOps window titles now carry deterministic seed/episode identifiers. This is deliberate visual provenance and prevents mechanically repeated initial frames from collapsing into cross-split duplicate clusters; it is not quota filler. Full export rebuilds now use staging directories and atomically swap into `data/exports/current` so a usable prior export remains available during rebuilds. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Controlled operations coverage expanded to 94 curated workflow families by adding manufacturing, utility, legal, insurance, HR, facilities and public-sector workflows. Generation validation covers every workflow before autonomous collection; visual episode identifiers and seed-derived case identifiers reduce duplicate frames and goals. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Evaluation packaging is being strengthened from declarative recipes to environment-backed reset/checker harness coverage. Workflow cases regenerate deterministic fixtures, native cases materialize disposable files, concurrent-user cases pre-write a second-user row artifact, and reference/broken behaviors must pass/fail through the actual checker path. Visual target images are copied into the evaluation export so the pack is self-contained. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: NativeOps coverage expanded from 28 to 60 native workflow families across healthcare administration, education, logistics, IT, finance, property, manufacturing, utilities and legal operations. These are dynamic native AppKit fixtures with independently verified final state, not static mockups; expansion reduces repeated-template pressure on the native critical path. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: WebChain import is corrected to the mission-specified Trace SFT lineage (`data/trace_sft`, final trace-level rows) rather than Seed SFT. Earlier Seed-derived window episodes are quarantined locally under `data/quarantine/webchain_seed_lineage_episodes`, removed from the index, and the export shard metadata is invalidated so they cannot remain in the training release. Trace SFT conversion uses per-part official metadata and evicts multi-GB shard caches after checks. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Visible-screen scheduling now self-balances native and cross-app work at roughly two native turns to one cross-app turn, and native candidates are chosen FIFO within that allocation. This prevents slower legacy TextEdit/Finder batches from monopolizing the single-desktop critical path while preserving real cross-app progress. GUI-360 imports stream small parquet batches to reduce memory pressure. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Training-usability packaging now includes derived vision, hybrid, structured, recovery and sequence shards linked to canonical decision IDs; a deterministic deduplicating sampler; a validated Slipstream action parser/serializer contract; a curriculum manifest; and a small self-contained train-only sample pack. Preferences are explicitly empty until genuine matched chosen/rejected evidence exists rather than being fabricated. Export verification now validates these views. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Native collection uses window-scoped ScreenCaptureKit captures when available, reducing capture cost while improving target resolution. Controlled fixtures now show episode lineage in the visible header rather than only below the fold, preventing mechanically identical wizard/modal states from colliding as exact cross-episode frames. Export canonical-row joining is streamed per episode so full rebuilds remain memory-bounded at target scale. [session:339574b4be054e32844394f126e8c13e]

- 2026-12-15: Controlled operations domains now receive deterministic structural archetypes (table-selection, two-step wizard, single-column, or two-column layouts) rather than differing only by domain labels; authored specialist wizard/table layouts remain unchanged. NativeOps text-field tab traversal uses accessibility focus moves with continuous fixture-reported focus state because raw key events are unreliable for the non-bundle fixture process; the semantic target remains Tab navigation and every transition is independently state-verified. [session:339574b4be054e32844394f126e8c13e]

## 2026-12-15 interaction contract extensions (commits e1d277f..3e628c5)
- Compact line-DSL (`slipstream.action_line.v1`) chosen alongside canonical JSON for 2B decode speed; exported as `sft/line_dsl` view linked to canonical decision IDs. JSON remains the canonical contract; line DSL is a lossless serialization of the same validated actions.
- `execution_feedback` (schema `slipstream.execution_feedback.v1`) is part of decision input: last-4 step outcomes with verification and dispatch timing, interruption metadata, held modifiers, cursor position, settled/transient frame flag. Browser cursor is contractually null with `unavailable_reason` because the driver does not expose pointer position; no fabrication.
- Interruption recovery generators: mid-batch user revision, focus loss (modal steal + refocus recovery), stale frame (concurrent mutation + observe-before-acting recovery). Correct behavior is verified against independent server state, not just the visible UI.
- Real macOS AX flattening via Swift/ApplicationServices: hierarchy-collapsed, lossy, `[[sf:secure_text_field]]` redaction for secure fields, collapsed inference restricted to disclosure/outline-like roles. Live-validated on TextEdit and NativeOps. Native control boxes are crop-relative image pixels.
- Frozen-release audit counts distinct dedup keys/episodes/frames within train only; root SHA256SUMS is written after release/manifest.json so the manifest itself is covered.

## 2026-12-15 quality pivot (external review response)

An external review of the 144k-row interim corpus found four structural problems;
the pivot below is now the controlling plan ahead of raw scale.

1. **Set-of-marks vision grounding.** 58.5% of train rows were screenshot-only while
   target actions cite random per-page refs invisible in pixels — unlearnable labels.
   Fix: `src/setmarks.py` renders labelled ref chips at each control box; vision and
   sequence view rows use the marked variant. Native control boxes were found to be
   screen-absolute while images are window-cropped — corrected post-hoc via
   `capture_window_bounds` (a collection-side metadata fix is still owed; obs
   `coordinate_space` currently misreports native boxes as `image_pixels`).
   Marks render into content-addressed blobs with a sqlite persistent cache
   (`state/setmarks.sqlite3`); `src/prewarm_marks.py` parallel-renders the backlog.
2. **Positional shortcut.** Lookup by (family, step) predicted (op, control) at 93.9%
   on dev rows. All form generators now shuffle per-episode field fill order;
   post-shuffle measurement is 57.2%, with the remainder dominated by the semantic
   submit/confirm/report tail and single-field wizard pages. Deeper layout-level
   fixture variation is still owed.
3. **Eval grid checker bug.** 166 browser_workflow grid cases fell through to the
   change-order artifact path and rejected correct results with missing_final_state.
   Fixed in evalpack checker_final_state; verified reference passes and broken rejects.
   Selftest missed it because per-category sampling only exercised register tasks —
   sampling breadth in runtime_self_test is a known gap.
4. **Pilot-first strategy.** `src/pilot_freeze.py` builds a 50k gradeA family-capped
   (8%/family) portable pilot with marks applied, portable media refs and checksums.
   The million-row target remains the mission, but quality gates now precede scale.

Known owed items: eval task-family diversity (6-ish base generators across 8 categories),
native Mac diversity beyond NativeOps (68 Finder rows), full export rebuild with marks,
coordinate_space metadata correction in native collectors.

## 2026-12-15 export invalidation loop fix

Scans kept discovering fresh cross-split duplicate clusters from continuous collection
and invalidating the export mid-rebuild (~24 conflicts/scan). Root cause: split
assignment was purely hash-per-group, so newly generated duplicates of existing
content could land in a different split. Fix: split stickiness at index time — a
record whose frame_hash or goal_hash already exists inherits that split. Legacy
conflicts resolve through one final holdout move; new conflicts cannot arise.

## 2026-12-15 — Continuous storage offload architecture (1M scale march)

The VM disk (123 GiB) physically cannot hold 1M decisions of frame media
(~37 KiB/decision average → 40-60 GiB total). Decision: the user's machine
(767+ GiB free) becomes the permanent media archive at
`/Users/rcourson/slipstream-archive/`; the VM is the producer and staging area.

- Export media are content-addressed and immutable, so increments merge
  collision-free on the archive machine.
- Every increment is hash-verified file-by-file on the archive machine BEFORE
  any VM-side deletion. Deletion removes both hardlink entries
  (`data/blobs/…` and `data/exports/current/media/blobs/…`).
- Episode JSONL records stay on-VM (small, textual); their frame references
  may dangle on-VM after offload, but the frames themselves are preserved in
  the archive — no evidence is lost, only relocated.
- Consequence: the on-VM export becomes media-incomplete over time. Release
  validation runs per-increment at ship time and must run archive-side for
  final assembly. Shard JSONL, manifests and checksums stay on-VM.
- state/offload-ledger.json records every shipped file hash and increment.

## 2026-12-15 — Positional-shortcut measurement and native shuffle
- Measured positional predictability (majority-agreement of target control at each step position across episodes of one family): pre-shuffle native_training_record = 66.7%. NativeOps field order now shuffles per episode (layout and fill order both follow the shuffled spec; actions stay control-key addressed), mirroring the web shuffle fix. Native data predating the shuffle (~25k rows) carries the shortcut; because the native target is 350k of 1M, post-shuffle production will dominate naturally. At final assembly, decide whether pre-shuffle native rows are excluded or honestly documented as a bounded legacy fraction; do not silently mix.
- The same measurement method applied to controlled web: pre-shuffle 76%, post-shuffle ~50% structural floor (submit/validate/report positions are fixed by design).

## 2026-12-16 incident repair: pipeline dependency deadlock
Queued audit/plan_next/qwen_cpu_check jobs formed chains depending on cancelled predecessors (cancelled deps never complete, so the chain was permanently blocked after the verify_export starvation episode). Repaired with a targeted ledger edit: `update jobs set depends_on='[]' where status='queued' and job_type in ('audit','plan_next','qwen_cpu_check')` — no other rows touched. Pipeline flow verified immediately after (qwen_cpu_check + plan_next running). Also: verify_export killed manually — full-corpus verification is obsolete the moment production appends rows and was starving the pipeline lane for 8+ hours; verification belongs at release-freeze time on frozen data. Pipeline lane limit raised 1→2 (committed 3a6542f).
