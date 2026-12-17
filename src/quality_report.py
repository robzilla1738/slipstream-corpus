#!/usr/bin/env python3
"""v3 quality report: usable decisions by OS, application, action type,
provenance and verification quality — per the audit requirements."""
import json, os, sqlite3, collections, glob, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def main():
    conn = sqlite3.connect(os.path.join(ROOT, 'state', 'ledger.sqlite3'), timeout=30)
    conn.row_factory = sqlite3.Row
    report = {"generated_at": __import__('datetime').datetime.utcnow().isoformat() + "Z"}

    # overall by origin/split/grade
    rows = conn.execute(
        "select primary_origin, split, grade, export_eligible, superseded, count(*) as n "
        "from decisions_index group by primary_origin, split, grade, export_eligible, superseded").fetchall()
    by_origin = collections.Counter()
    exportable = collections.Counter()
    for r in rows:
        key = r["primary_origin"] or "unknown"
        by_origin[key] += r["n"]
        if r["export_eligible"] and not r["superseded"]:
            exportable[key] += r["n"]
    report["decisions_by_origin"] = dict(by_origin.most_common())
    report["exportable_by_origin"] = dict(exportable.most_common())
    report["total_indexed"] = sum(by_origin.values())
    report["total_exportable"] = sum(exportable.values())

    # action type distribution (exportable only)
    ops = conn.execute(
        "select op, count(*) as n from decisions_index where export_eligible=1 and superseded=0 "
        "group by op order by n desc").fetchall()
    report["action_types"] = {r["op"]: r["n"] for r in ops if r["op"]}

    # family diversity
    fams = conn.execute(
        "select family, count(*) as n from decisions_index where export_eligible=1 and superseded=0 "
        "group by family order by n desc").fetchall()
    report["distinct_families"] = len(fams)
    report["top_families"] = {r["family"]: r["n"] for r in fams[:25]}

    # agentnet provenance breakdown from episode jsonl (os/app/resolution)
    agentnet_stats = {"os": collections.Counter(), "applications": collections.Counter(),
                      "native_resolutions": collections.Counter(), "episodes": 0, "decisions": 0,
                      "verify_feedback": collections.Counter(), "recovery_decisions": 0,
                      "report_result_decisions": 0}
    for epdir in glob.glob(os.path.join(ROOT, "data/episodes/public_desktop_agentnet/*/")):
        try:
            first = open(os.path.join(epdir, "decisions.jsonl")).readline()
            d = json.loads(first)
            prov = d.get("provenance", {})
            agentnet_stats["episodes"] += 1
            agentnet_stats["os"][prov.get("os") or "unknown"] += 1
            for a in prov.get("applications") or []:
                agentnet_stats["applications"][a] += 1
            res = prov.get("native_resolution") or [None, None]
            agentnet_stats["native_resolutions"][f"{res[0]}x{res[1]}"] += 1
            agentnet_stats["verify_feedback"][str(prov.get("verify_feedback_quality"))] += 1
            n = 0
            for line in open(os.path.join(epdir, "decisions.jsonl")):
                dd = json.loads(line)
                n += 1
                if dd.get("input", {}).get("recovery_context"):
                    agentnet_stats["recovery_decisions"] += 1
                if dd.get("target", {}).get("op") == "report_result":
                    agentnet_stats["report_result_decisions"] += 1
            agentnet_stats["decisions"] += n
        except Exception:
            continue
    report["agentnet"] = {
        "episodes": agentnet_stats["episodes"],
        "decisions": agentnet_stats["decisions"],
        "os": dict(agentnet_stats["os"].most_common()),
        "applications_top20": dict(agentnet_stats["applications"].most_common(20)),
        "distinct_applications": len(agentnet_stats["applications"]),
        "native_resolutions": dict(agentnet_stats["native_resolutions"].most_common(10)),
        "verify_feedback": dict(agentnet_stats["verify_feedback"].most_common()),
        "recovery_decisions": agentnet_stats["recovery_decisions"],
        "report_result_decisions": agentnet_stats["report_result_decisions"],
    }
    conn.close()
    out = os.path.join(ROOT, "reports", "v3-quality-report.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(report, f, indent=1, sort_keys=False)
    print(json.dumps({k: report[k] for k in ("total_indexed", "total_exportable", "distinct_families")}, indent=1))
    print("report written:", out)

if __name__ == "__main__":
    main()
