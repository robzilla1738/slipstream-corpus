# slipstream-corpus

Reproducible computer-use training corpus collection, validation, and export pipeline.

Slipstream builds, verifies, audits, and exports a computer-use training corpus for the later Qwen3.5-2B-Base training effort. This repository contains the reusable collection and validation project. Large corpus payloads and local evidence are intentionally not committed.

## Tested local setup

```bash
cd /Users/devin/repos/Slipstream
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-lock.txt
```

## Commands

Run from the project root:

```bash
PYTHONPATH=src .venv/bin/python src/slipstream.py doctor
PYTHONPATH=src .venv/bin/python src/slipstream.py status
PYTHONPATH=src .venv/bin/python src/slipstream.py resume --smoke
PYTHONPATH=src .venv/bin/python src/slipstream.py start-supervisor
PYTHONPATH=src .venv/bin/python src/slipstream.py verify
PYTHONPATH=src .venv/bin/python src/slipstream.py split
PYTHONPATH=src .venv/bin/python src/slipstream.py export
PYTHONPATH=src .venv/bin/python src/slipstream.py audit
PYTHONPATH=src .venv/bin/python src/slipstream.py preprocess-check
PYTHONPATH=src .venv/bin/python src/slipstream.py release
```

`doctor`, controlled web collection, native TextEdit collection, integrity tests, export, and an initial pinned Qwen CPU preprocessing check have been executed locally. `release` is expected to fail until the mission acceptance gates are met.

## Data locations

Canonical episodes and content-addressed images live under the configurable local project data root in `data/`. The transactional queue and append-only event log are in `state/ledger.sqlite3`. Reports are in `reports/`. These paths are local evidence and are excluded from Git.

## Separation and publication boundary

Slipstream is independent of Aux. Do not use or modify Aux repositories. The public repository may contain code, schemas, tests, and documentation only. Do not publish corpus rows, screenshots, raw upstream datasets, private evaluation answers, ledgers, or local evidence without explicit owner authorization.
