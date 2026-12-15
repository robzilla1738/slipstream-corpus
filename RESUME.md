# Slipstream machine recovery state

Last verified checkpoint: 2026-12-15T06:40Z — autonomous planner cycles are running; controlled web register/form/grid families, native TextEdit episodes and bounded WebChain imports validate through scan/export/Qwen/audit. Cycle-2 audit indexed 3,256 valid decisions before later cycle-3 additions. Cycle-2 audit found 13 WebChain step-numbering defects; those canonical files were renumbered and the importer was fixed. Cycle-2 leakage findings were stale generator constants; generators and existing rows were migrated. Re-run audit before treating those repairs as proven.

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
3. Native macOS coverage is still a single narrow TextEdit workflow and is far below the target mix.
4. Cross-app workflows, public desktop imports, supplemental grounding, contrastive/recovery/correction mixes and the sealed evaluation pack are not yet built.
5. Export verification is implemented but must pass in the autonomous chain before being treated as proven.
