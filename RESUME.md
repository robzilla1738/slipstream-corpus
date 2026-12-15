# Slipstream machine recovery state

Last verified checkpoint: 2026-12-15T05:54Z — one controlled-web project-register episode (`webreg-000003e8`) completed end-to-end with 4 grade-A decisions; `verify` passed with zero structural errors.

Project root: `/Users/devin/repos/Slipstream`
Durable data root: `/Users/devin/repos/Slipstream/data` (local VM disk; no external persistent volume is currently attached)
Ledger: `state/ledger.sqlite3`
Public code repository: `https://github.com/robzilla1738/slipstream-corpus`

Enter environment:

```bash
cd /Users/devin/repos/Slipstream
PYTHONPATH=src .venv/bin/python src/slipstream.py doctor
PYTHONPATH=src .venv/bin/python src/slipstream.py status
```

Exact next command after restart:

```bash
cd /Users/devin/repos/Slipstream && PYTHONPATH=src .venv/bin/python src/slipstream.py resume --smoke --episodes 25 --start-seed 1000 && PYTHONPATH=src .venv/bin/python src/slipstream.py start-supervisor
```

Live jobs: inspect `PYTHONPATH=src .venv/bin/python src/slipstream.py status` and `logs/supervisor.log`.

Known capability gap: local background workers do not survive VM sleep/shutdown. Devin reminders wake the agent, which must rerun the command above. No host service, login item, or platform limit has been altered.

Current highest-impact unfinished dependencies:
1. Native TextEdit vertical slice.
2. 100-decision smoke batch and restart/recovery proof.
3. Qwen3.5-2B-Base metadata pinning and CPU preprocessing check.
4. Source registry/import adapters and scaled collection.
