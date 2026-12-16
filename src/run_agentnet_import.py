#!/usr/bin/env python3
"""Two-pass AgentNet import driver: Darwin first, then Windows."""
import json, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
from import_agentnet import import_agentnet

BASE = "/Users/devin/dataxfer/agentnet"
JSONL = os.path.join(BASE, "agentnet.jsonl")
META = os.path.join(BASE, "meta_data_merged.jsonl")
IMAGES = os.path.join(BASE, "images")
EXCLUDE = os.path.join(BASE, "exclude_dhashes.json")

def main():
    exclude = None
    if os.path.exists(EXCLUDE):
        exclude = set(json.load(open(EXCLUDE)))
        print(f"exclusion hashes loaded: {len(exclude)}", flush=True)
    for passname, sysf in (("darwin", "Darwin"), ("windows", "Windows")):
        print(f"--- pass {passname} ---", flush=True)
        written, rejected = import_agentnet(JSONL, IMAGES, exclude_dhashes=exclude, meta_path=META, system_filter=sysf)
        print(f"pass {passname}: written={written} rejected={rejected}", flush=True)
    print("AGENTNET-IMPORT-DONE", flush=True)

if __name__ == "__main__":
    main()
