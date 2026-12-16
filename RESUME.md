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
