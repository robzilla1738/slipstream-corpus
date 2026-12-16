#!/usr/bin/env python3
"""Parallel AgentNet import: N worker processes, each handling every-Nth episode."""
import json, sys, os, subprocess
sys.path.insert(0, os.path.dirname(__file__))

BASE = "/Users/devin/dataxfer/agentnet"

def main():
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    passes = [("Darwin", 2), ("Windows", 4)]  # (system, worker count multiplier)
    # simpler: single mixed pass, episodes naturally ordered; slice across workers
    procs = []
    for w in range(workers):
        env = dict(os.environ)
        env["SLICE"] = f"{w}/{workers}"
        logf = open(os.path.join(BASE, f"import-w{w}.log"), "w")
        p = subprocess.Popen(
            ["/Users/devin/repos/Slipstream/.venv/bin/python", os.path.join(os.path.dirname(__file__), "agentnet_worker.py")],
            stdout=logf, stderr=subprocess.STDOUT, env=env, cwd="/Users/devin/repos/Slipstream")
        procs.append(p)
        print(f"worker {w} pid {p.pid}", flush=True)
    for p in procs:
        p.wait()
    print("ALL-WORKERS-DONE", flush=True)

if __name__ == "__main__":
    main()
