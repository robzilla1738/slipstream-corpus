# Slipstream machine recovery state

Last verified checkpoint: 2026-12-15T06:58Z — full source revalidation indexed 7,705 records with zero structural errors, including 6 retained grade-C diagnostic rows from two failed desktop episodes. Incremental immutable export wrote 7,699 eligible rows and full portable loader verification passed all 7,699 rows/images in 9.7 seconds. A repaired supervisor is now running a fresh autonomous planner chain with controlled web, WebChain, granular native TextEdit, and cross-app Browser→TextEdit collection. Chain-level proof of the new incremental export path is still pending.

Project root: `/Users/devin/repos/Slipstream`
Durable data root: `/Users/devin/repos/Slipstream/data` (local VM disk; no external persistent volume is attached)
Ledger: `state/ledger.sqlite3`
Planner state: `state/planner.json`
Public code repository: `https://github.com/robzilla1738/slipstream-corpus`
Reminder: `auto-0b0ea38167cf43e181b1d73a37635d32`, every 6 hours until 2027-03-01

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
1. Local supervisor processes do not survive VM sleep/shutdown. The Devin reminder can wake the agent, but a literal reminder-triggered wake has not yet been observed end-to-end.
2. No external durable volume exists. The only corpus copy is on the guest disk.
3. Native macOS coverage is still a single TextEdit workflow family, although it is now granular and step-verified; it is far below the target mix.
4. Cross-app Browser→TextEdit handoff exists as one workflow family, but public desktop imports, supplemental grounding, contrastive/recovery/correction mixes and the sealed evaluation pack are not yet built.
5. Incremental export verification has passed manually at full depth, but must pass in the autonomous chain before being treated as proven.
6. Hundreds of substantively distinct workflow templates are still required; current caps are diversity guards, not quality exemptions.
