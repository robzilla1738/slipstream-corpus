# Slipstream machine recovery state

Last verified checkpoint: 2026-12-15T07:36Z — the reminder-triggered wake is proven and the autonomous queue is running the next planner cycle. The sealed 4,000-case evaluation pack is built with evaluator selftest passed, exact train/evaluation disjointness passed, and all audit gates passed except the one-million train target. The last pre-migration completed export contained 14,311 eligible decisions, but that export was invalidated after discovery of a GUI-360 coordinate normalization defect; the current cycle is rebuilding it. Incorrect adapter-v1 GUI-360 episodes are quarantined locally and must not be reused. A bounded cua-lite/GUI-360 importer is implemented and queued through the planner; it strips inline reasoning, converts documented normalized [0,1000] coordinates into stored-image pixels, unfolds grounding rows, privacy-scans images and uses official train shards only. Controlled corrective form-recovery collection is also implemented and queued. Split leakage resolution remains conservative at leakage-group granularity; train/dev/eval exact frames, exact goals and leakage-group crossings are zero.

Project root: `/Users/devin/repos/Slipstream`
Durable data root: `/Users/devin/repos/Slipstream/data` (local VM disk; no external persistent volume is attached)
Ledger: `state/ledger.sqlite3`
Planner state: `state/planner.json`
Public code repository: `https://github.com/robzilla1738/slipstream-corpus`
Reminder: `auto-0b0ea38167cf43e181b1d73a37635d32`, every 6 hours until 2027-03-01; first actual wake observed at 2026-12-15T07:03Z.

Enter environment:

```bash
cd /Users/devin/repos/Slipstream
PYTHONPATH=src .venv/bin/python src/slipstream.py doctor
PYTHONPATH=src .venv/bin/python src/slipstream.py status
```

Exact next command after restart or wake:

```bash
cd /Users/devin/repos/Slipstream && PYTHONPATH=src .venv/bin/python src/slipstream.py start-supervisor --interval 3 && PYTHONPATH=src .venv/bin/python src/slipstream.py status
```

If the queue is drained and no `plan_next` job is queued or running, enqueue exactly one planner job:

```bash
cd /Users/devin/repos/Slipstream && PYTHONPATH=src .venv/bin/python src/slipstream.py enqueue plan_next '{"wake_recovery":true}' --priority 1
```

Live jobs: inspect `status` and `logs/supervisor.log`. Never start a second supervisor if `start-supervisor` reports one already running.

Known boundaries:
1. Local supervisor processes do not survive VM sleep/shutdown. Recovery depends on the reminder waking the agent and the agent restarting the supervisor.
2. No external durable volume exists. The only corpus copy is on the guest disk.
3. Native macOS coverage now includes granular TextEdit and Finder rename workflows, but only two families and far below the target mix.
4. Cross-app Browser→TextEdit handoff exists as one workflow family; GUI-360 public desktop/grounding import is running but small, controlled form recovery exists as one correction family, while supplemental non-GUI grounding, contrastive correction mixes and hundreds of distinct templates are not yet complete.
5. Full-depth export verification has passed manually at smaller scale and the autonomous chain has passed sample verification at 12,403 rows; autonomous full-depth verification at current/final scale remains pending.
6. Hundreds of substantively distinct workflow templates are still required; current caps are diversity guards, not quality exemptions.
7. Controlled grid data generated before the randomness fix was conservatively moved into holdout splits after exact-frame collisions. Newly generated grid data must not be counted as high-quality train coverage until it remains collision-free after scan.

## Highest-impact queued optimization (not yet implemented)
Screen-lane parallelism for native/cross collection. Screen lane is the critical path
(~500k combined native+cross target vs ~86 decisions/min serial ceiling). Requires:
(1) per-lane NativeOps binary copies with distinct process names, (2) replacing
keystroke-based typing with AX direct value setting so parallel episodes never race
on global keyboard focus, (3) TextEdit AX-value typing for cross episodes or
mutual-exclusion scheduling between keystroke-based cross episodes and anything else.
AX set-value probe was inconclusive (probe instance died from malformed spec;
error -10006 when process absent). Validate on a real generated fixture spec first.
Do not parallelize while any co-running episode uses keystrokes.

## Cross-app throughput is now the long pole (2026-12-15)
Native parallel lanes (3x, workers=3 default) validated: ~170 decisions/min during
native lane turns, 6/6 clean-batch pass rate. 5 lanes regressed (capture contention
"could not create image from window") — do not exceed 3 without capture batching.
Cross remains serial keystroke-based ~27/min vs 150k target. Next critical-path project:
convert cross TextEdit typing/save/find to AX set-value and process-targeted menu actions,
then parallelize across multiple TextEdit documents/windows. Cross capture is currently
FULL SCREEN — parallel native windows would visually corrupt it, so either capture the
browser/TextEdit windows individually or keep lane serialization until capture is fixed.

## 2026-12-15 quality pivot state

Controlling plan is now quality-first per external review + owner direction
("make sure the quality is excellent and the corpus is ready"):

1. DONE: set-of-marks vision grounding (src/setmarks.py), native coordinate fix,
   persistent marks cache, parallel prewarmer (src/prewarm_marks.py).
2. DONE: field-order shuffle across form generators (93.9% -> 57.2% positional lookup).
3. DONE: evalpack grid checker fix (166 cases).
4. IN FLIGHT: pilot freeze 50k (src/pilot_freeze.py, logs/pilot-build.log),
   marks prewarm backlog (state/setmarks.sqlite3 count grows toward ~250k).
5. OWED: full export rebuild so production vision rows carry marks (trigger by
   clearing export_shards/exported_decisions/export_media AFTER prewarm finishes,
   then let the export job rebuild in staging). Owed: coordinate_space metadata
   fix in native collectors; deeper fixture layout diversity; eval task-family
   diversity; native Mac real-app diversity beyond NativeOps.

Collection continues in parallel; scaling is secondary to the quality gates above.
Additional owed item found during pilot validation: 27% of cross-app decisions have
empty AX controls (TextEdit flatten intermittently absent; browser half of cross
episodes has no DOM control grounding at all — merge playwright controls into cross
observations in the next wave). Vision rows for those frames fall back to unmarked
images since there is nothing to overlay.

## 2026-12-15 replacement-freeze state (READ FIRST on wake)
- User directive: corpus frozen at ~230k scale; regenerate controlled-web with shuffled field order to REPLACE pre-shuffle rows; make data excellent; no training/uploads; Desktop 50k pilot is user's, do not touch/regenerate it for them (a corrected rebuild is owed separately).
- DONE: coordinate transform inference in setmarks (marks v2 cache complete, 359k frames); normalize_control_boxes in training views; internal keys (control_key/edit_index/context) stripped from all model-facing serialization incl. line DSL + histories (action_contract.public_action); vision rows filter wholly-offscreen targets; sequences split at reobservation boundaries; eval checker verifies stages + full correct/wrong/missing/partial selftest matrix passes 32/32; ref-resolution invariant verified 3062/3062.
- IN FLIGHT: web-only regeneration. planner.json web_only=true. Pre-fix rows superseded (export_eligible=0, superseded=1, 254,129 rows incl dev/eval). Controlled train needs to regrow from ~42k to ~170k. Supervisor running; plan_next deps cleared (cancelled-job deps starve chains — strip depends_on when cancelling).
- KNOWN GOTCHAS: lease priority ASC; plan_next priority 45 vs collect 12 — fine since misc lane separate. Supervisor crashed once on sqlite lock — restart if dead. created_at in decisions_index is ISO TEXT. controlled_web episodes live in data/episodes/controlled_web_<family>/ dirs.
- REMAINING (spec order): item5 final positional measurement + report by generator; item6 diversity = document as gap (freeze); item7 runtime matrix test (timed/long/concurrent live verification) partial; item8 blind audit 1000 decisions; item9 release validation incl corruption injection + clean reopen; final full export rebuild THEN corrected pilot rebuild + redelivery to Desktop (needs local machine reconnect).
- After regeneration completes: kill nothing; enqueue export job; verify; rebuild pilot; deliver; write final audit report + data card.

## 2026-12-15 15:15 CST FREEZE STATE (read first on wake)
- COLLECTION FROZEN. Final: train 140,639 / dev 28,379 / eval 42,375; 30,351 episodes. Supervisor stopped; scanloop stopped.
- Final export rebuild RUNNING: /tmp/finalexport.log, script /tmp/finalexport.py. Tables wiped; old export deleted. Output data/exports/current (staging current.rebuild-*).
- AFTER EXPORT COMPLETES: (1) verify_export + views validation + release_validate.py (2) positional-shortcut report already at reports/positional-shortcut.json (3) blind audit reports/blind-audit.json done pre-freeze — rerun on final if time (4) rebuild corrected pilot via pilot_freeze.py (5) package + deliver to user Desktop via local_copy (6) final data card + report to user.
- scanloop pattern for future indexing: use ledger.connect() (isolation_level=None) — plain sqlite3.connect breaks BEGIN IMMEDIATE.
- export job chained starvation: never chain plan_next behind export/audit. deps on cancelled jobs = permanent starvation.
