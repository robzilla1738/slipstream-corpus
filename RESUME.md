# Slipstream resume state (2026-12-16 ~08:30 CST)

## Active mission
v3 handoff: genuine-app-first corpus, completion recognition, rights-cleared public
datasets, quality-first. No training. Full spec in v3contract/Slipstream-v3-handoff.md.

## In flight right now
NOTE: m2w import parallelized x3 processes (shard ranges 0-3/4-7/8-10). If VM sleeps mid-import, relaunch the same ranges - episodes overwrite cleanly, only shard re-download cost.

1. AgentNet win_mac extraction ON ROBERT'S MACHINE: 124GB image volumes downloading to
   ~/slipstream-archive/agentnet/images-parts/ (parallel-3, resumable, progress in
   download-progress.log). extract_plan.py + extract_images.py staged. Next when download
   completes: run extract_plan.py (writes kept_images.txt), then extract_images.py
   (concatenates volumes, streams out quality-filtered images). THEN: build importer on VM.
2. Mind2Web import ON VM: running in background (/tmp/m2w_import.log) — all 11 train
   shards streaming into data/episodes/public_web_mind2web/. Images zip /tmp/mind2web_images.zip
   (1.2GB) must survive until import finishes. Shards auto-delete after processing.
3. Completion collector: production cadence active in planner, ~46-75% pass rate with
   correct-rejection safety. Uses shared-name target.txt reactivation pattern.
4. v3 inventory running on Robert's machine: ~/slipstream-archive/inventory-v3.txt

## Key state
- Corpus: 681k decision rows indexed, 427k export-eligible, 254k superseded
  (pre-regeneration web rows; episode evidence purged — content preserved in v2 release
  on Robert's Desktop, verified). Composition: controlled_web 304k / native_mac 59k /
  public_desktop 35k / cross_app 14k / grounding 9k / public_web 4k.
- VM disk: was critical (3.3Gi), purge freed ~1-2Gi. Watchdog pauses collection at 2Gi.
- Staged offload increments were WIPED by VM restart (tmp) — no data lost (copies only),
  but offload pipeline needs re-staging when shipping resumes.
- Robert's machine paths inventoried: Slipstream-50K-Training, slipstream-pilot-50k,
  slipstream-release-v2 (the dedup baseline), Slipstream-First-Run, slipstream-corpus-20261215.

## Autonomous watchers active
- Robert's machine: chain.sh triggers extract_plan+extract_images when 124GB download
  finishes. Then: transfer images to VM in tar batches (compress first if PIL available),
  run import_agentnet.py, quality-check, release.
- VM: m2w_cleanup_watch.sh deletes mind2web artifacts when import finishes.
- verify_scan enqueued to index m2w episodes.

## Next actions (priority order)
1. When AgentNet volumes finish: extract_plan.py + extract_images.py on Robert's machine;
   write import_agentnet.py on VM (pattern: src/import_mind2web.py); transfer only
   needed images back or process archive-side.
2. Verify Mind2Web import quality (spot-check frames+targets), then run remaining shards.
3. Task 14: install v3 contract serializer as canonical export.
4. Task 15: complete dedup inventory across machine copies.
5. Tasks 18/20/21: gaps, split hygiene, validated v3 release + quality report.

## Gotchas (hard-won)
- TextEdit: shared-name reactivation ONLY reliable open pattern; never carpet-close;
  AppleScript document "name" lookup is flaky (-1728) — iterate documents instead.
- Completion episodes correct-reject all collisions; pass rate varies 46-75% with load.
- gui360/webchain excluded per v3 default. OSWorld etc are eval — never train.

## 2026-12-16 agentnet import state
- AgentNet import IN FLIGHT: 6 parallel workers (run_agentnet_parallel.py / agentnet_worker.py), Darwin-first ordering, paused for disk emergency — RESUME by retransferring webp batches (on Robert machine: ~/slipstream-archive/agentnet/webp/ 221k files + webp-missing/ 14k, batch with batch_needed.sh pattern) then `nohup .venv/bin/python src/run_agentnet_parallel.py 6 &`. ~269 episodes written of ~6500 kept, 3820 decisions indexed export-eligible.
- Audit-corrected semantics in import_agentnet.py: last_step_correct validates same-step action (proven); redundant dropped entirely; incorrect unsupervised-in-history + recovery_context flag; terminate→report_result; thresholds completed+align9+eff8+vf(good/excellent); dhash dedup vs prior runs (exclude_dhashes.json on VM in /Users/devin/dataxfer/agentnet/).
- ~100 earliest episodes written with redundant-in-history (pre-fix inconsistency, documented).
- offload.py pending_media path bug FIXED (media/ prefix) — incr-0001 verified in archive (64,255 files) but deletion only freed 498 stragglers; most already gone. incr-0002 building via /tmp/build_incr2.py.
- VM disk crisis pattern: production pauses at 2Gi watchdog; staging deleted is ALWAYS retransferable from Robert machine.
- Supervisor: supervise-forever.sh auto-restart wrapper; pipeline lane limit 2; verify_export killed deliberately (obsolete while running, verify at freeze).

## 2026-12-16 bulk media offload (in progress)
- Shipping ALL export media to Robert's archive in 15k-file chunks (mincr-N): build src/build_mincr.py → local_copy → his watcher (~/slipstream-archive/increments/mincr_watcher.sh + mincr_merge.py) FULL-verifies+merges → delete from VM only after .verified marker. Chunks are slices of the delta list at /tmp/vm_media_list.txt minus /tmp/mac_media_list.txt (621,206 files, 15k per chunk: chunk N = delta[N*15000:(N+1)*15000]). NOTE: chunks 0,1,2 used 30k indexing = delta[0:90000]; 15k indexing resumes exactly at 90000 — no overlap, no gap.
- Delta list is a SNAPSHOT — media created after snapshot ships in a later pass.
- /tmp wiped on restart: rebuild vm_media_list (find data/exports/current/media -name "*.webp"), re-copy mac_media_list, redownload mincr scripts from repo/git or rewrite. Indexing continuation: count verified markers on his machine.
- missing-batch.tar.zst (14,213 non-terminal AgentNet images) re-extracted into dataxfer staging — COMPLETE.
- Production supervisor PAUSED during bulk offload (disk); restart with supervise-forever.sh after.

## AgentNet image gap (found 2026-12-16 ~15:45)
- 3,823 gate-passing episodes unimported; 1,261 fully image-ready (workers processing); 32,849 unique images missing blocking ~2,562 episodes. List at /tmp/missing3.txt (regenerate: scan agentnet.jsonl gates task_completed+align>=9+eff>=8, exclude imported, diff traj images vs dataxfer staging).
- Images must be extracted from images-fixed.zip on Robert's machine (zip entries are uuid.png), converted to webp, shipped as tar.zst, extracted into dataxfer/agentnet/images/.

## ep_id collision bug fixed (2026-12-16 ~16:50)
- agentnet episode ids were task_id[:12] = minute-timestamp prefix: different episodes in the same minute collided, and skip-existing silently dropped them (~733 shadowed + blocked most of 1,261 ready episodes; workers finished with written≈0).
- Fix: ep_id now task_id.replace('_','-')[:40] in BOTH src/agentnet_worker.py and src/import_agentnet.py; skip checks both new and legacy forms to avoid reimporting. Workers relaunched as logs/agentnet-fix-*.log.
- Gate-passing total is 9,017 episodes (not 6,500): 4,606 imported pre-fix, rest blocked on missing images (missing3.txt extraction) or previously shadowed.
