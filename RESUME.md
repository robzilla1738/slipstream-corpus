# Slipstream machine recovery state

Last verified checkpoint: 2026-12-15T07:19Z — the reminder-triggered wake is now proven. A repaired autonomous chain completed scan, immutable incremental export, export verification, pinned Qwen CPU preprocessing and audit with zero structural scan errors. The export contains 10,836 eligible decisions (7,005 train / 1,020 dev / 2,811 eval holdout) across controlled web, public web, native TextEdit, native Finder and cross-app handoff. Split leakage resolution is database-backed and conservative at leakage-group granularity; train/dev/eval exact frames, exact goals and leakage-group crossings are zero. The sealed evaluation pack is queued but not yet built, so the leakage gate remains incomplete until evaluation disjointness is checked.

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
4. Cross-app Browser→TextEdit handoff exists as one workflow family; public desktop imports, supplemental grounding, contrastive/recovery/correction mixes and the sealed evaluation pack are not yet complete.
5. Full-depth export verification has passed manually at smaller scale and the autonomous chain has passed sample verification at 10,836 rows; autonomous full-depth verification at current/final scale remains pending.
6. Hundreds of substantively distinct workflow templates are still required; current caps are diversity guards, not quality exemptions.
7. Controlled grid data generated before the randomness fix was conservatively moved into holdout splits after exact-frame collisions. Newly generated grid data must not be counted as high-quality train coverage until it remains collision-free after scan.
