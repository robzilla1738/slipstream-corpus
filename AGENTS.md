# Slipstream agent instructions

1. Read `MISSION.md` first, then `DECISIONS.md` and `RESUME.md` before changing anything.
2. Keep Slipstream completely separate from Aux repositories. Do not inspect, modify, or reuse any Aux checkout except independently published public dataset concepts explicitly cleared in the mission.
3. Do not commit or publish corpus data, screenshots, owner evidence, secrets, or large blobs. The public repository is for code, schemas, documentation, and small sanitized tests only.
4. Run commands from the project root with `PYTHONPATH=src .venv/bin/python src/slipstream.py ...` unless `README.md` later records a newer tested command.
5. Maintain the SQLite ledger through the CLI. Do not edit ledger rows manually except to repair a documented incident in `DECISIONS.md`.
6. Preserve the mission file byte-for-byte. Record scope changes in `DECISIONS.md` and machine recovery state in `RESUME.md`.
7. Never fabricate measured counts, permissions, human review, source rights, or acceptance results. Machine-readable gates must fail when proof is absent.
