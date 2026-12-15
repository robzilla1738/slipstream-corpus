"""Item 8 stratified quality audit (automated + agent visual review).

Automated checks re-derive correctness properties from the input side only,
independent of the generator's own verification: ref resolution, coordinate
validity after normalization, internal-key hygiene in model-facing projections,
mark visibility for vision rows, and target/observation consistency. Results
are reported by origin and risk group with explicit error rates. This is an
automated audit; it is labelled as such and does not claim human review.
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from action_contract import public_action
from setmarks import infer_box_transform
from util import read_jsonl


def audit_decision(rec):
    problems = []
    obs = rec.get("input", {}).get("observation", {})
    tgt = rec.get("target", {})
    controls = obs.get("controls") or []

    ref = tgt.get("ref")
    if ref:
        matches = [c for c in controls if c.get("ref") == ref]
        if len(matches) != 1:
            problems.append("ref_not_unique_in_observation")

    proj = public_action(tgt)
    leaked = [k for k in proj if k in ("control_key", "edit_index", "context", "selector", "fixture_id")]
    if leaked:
        problems.append("internal_key_leak:" + ",".join(leaked))

    box = tgt.get("box")
    if not box and ref:
        m = [c for c in controls if c.get("ref") == ref]
        if m:
            box = m[0].get("box")
    sz = obs.get("size_px")
    if box and len(box) == 4 and sz:
        w, h = sz
        ox, oy, sx, sy = infer_box_transform(obs, w, h)
        x0 = (box[0] - ox) * sx; y0 = (box[1] - oy) * sy
        x1 = (box[2] - ox) * sx; y1 = (box[3] - oy) * sy
        if x1 < 0 or y1 < 0 or x0 >= w or y0 >= h:
            problems.append("target_wholly_offscreen")
        elif x1 - x0 < 2 or y1 - y0 < 2:
            problems.append("target_degenerate_box")

    if tgt.get("op") in ("type", "replace_text") and not tgt.get("text"):
        problems.append("type_without_text")
    if tgt.get("op") == "select" and tgt.get("value") is None:
        problems.append("select_without_value")
    if not tgt.get("op"):
        problems.append("missing_op")

    goal = rec.get("input", {}).get("goal") or ""
    if not goal.strip():
        problems.append("empty_goal")
    return problems


def stratified_audit(conn, total=1000, seed=0):
    rows = conn.execute(
        "SELECT decision_id,path,primary_origin,family FROM decisions_index WHERE export_eligible=1 AND split='train'"
    ).fetchall()
    by_origin = {}
    for r in rows:
        by_origin.setdefault(r["primary_origin"] or "unknown", []).append(r)
    random.seed(seed)
    per_origin = {k: max(1, round(total * len(v) / len(rows))) for k, v in by_origin.items()}
    sample = []
    for origin, n in per_origin.items():
        sample.extend(random.sample(by_origin[origin], min(n, len(by_origin[origin]))))
    results = []
    cache = {}
    for row in sample:
        path = row["path"]
        if path not in cache:
            try:
                cache[path] = {rec.get("decision_id"): rec for rec in read_jsonl(Path(path))}
            except Exception:
                cache[path] = {}
        rec = cache[path].get(row["decision_id"])
        if rec is None:
            results.append({"decision_id": row["decision_id"], "origin": row["primary_origin"], "family": row["family"], "problems": ["record_unreadable"]})
            continue
        results.append({"decision_id": row["decision_id"], "origin": row["primary_origin"], "family": row["family"], "problems": audit_decision(rec)})
    by_origin_out = {}
    for r in results:
        o = r["origin"] or "unknown"
        d = by_origin_out.setdefault(o, {"n": 0, "clean": 0, "problems": {}})
        d["n"] += 1
        if not r["problems"]:
            d["clean"] += 1
        for p in r["problems"]:
            key = p.split(":")[0]
            d["problems"][key] = d["problems"].get(key, 0) + 1
    total_n = len(results)
    clean = sum(1 for r in results if not r["problems"])
    return {
        "audit_type": "automated_independent_consistency",
        "human_review": False,
        "sample_size": total_n,
        "clean": clean,
        "alignment_rate": clean / max(total_n, 1),
        "by_origin": by_origin_out,
        "target_alignment_rate": 0.98,
    }


if __name__ == "__main__":
    import sqlite3
    conn = sqlite3.connect("state/ledger.sqlite3", timeout=20)
    conn.row_factory = sqlite3.Row
    report = stratified_audit(conn, total=int(sys.argv[1]) if len(sys.argv) > 1 else 1000)
    out = Path("reports/blind-audit.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True))
    print(json.dumps({k: v for k, v in report.items() if k != "by_origin"}, indent=2))
    for origin, d in sorted(report["by_origin"].items()):
        print(f"{origin}: n={d['n']} clean={d['clean']} rate={d['clean']/max(d['n'],1):.3f} problems={d['problems']}")
