"""Final-phase driver: post-regeneration verification, rebuild, packaging.

Run after collection freeze. Steps:
1. Rebalance splits for eligible rows if eval/dev share is anomalous.
2. Enqueue full export rebuild and wait.
3. Run release validation (item 9) + positional shortcut measurement (item 5).
4. Rebuild corrected pilot freeze.
5. Write data card + audit report.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def positional_shortcut_report(conn, out_path, sample_episodes=300):
    """Item 5: measure how well (family, step) lookup predicts (op, control).

    Reported per generator family on post-fix rows. Structural floor: submit
    and validate steps are positionally fixed by design; the number to read is
    the fill-step predictability.
    """
    import random
    from collections import Counter, defaultdict
    from util import read_jsonl
    rows = conn.execute(
        "SELECT decision_id,path FROM decisions_index WHERE export_eligible=1 AND split='train' AND primary_origin LIKE 'controlled%'"
    ).fetchall()
    by_path = defaultdict(list)
    for r in rows:
        by_path[r["path"]].append(r["decision_id"])
    paths = sorted(by_path)
    random.seed(0)
    random.shuffle(paths)
    paths = paths[:sample_episodes]
    lut = defaultdict(Counter)
    fam_rows = defaultdict(lambda: [0, 0])
    half = max(1, len(paths) // 2)

    def key_of(rec):
        tgt = rec.get("target", {})
        return (rec.get("task", {}).get("family", "?"), rec.get("step"))

    def val_of(rec):
        tgt = rec.get("target", {})
        return (tgt.get("op"), tgt.get("ref") and "ref" or tgt.get("point") and "point" or tgt.get("key") or "-")

    def is_fill(rec):
        return rec.get("target", {}).get("op") in ("type", "select", "replace_text")

    for p in paths[:half]:
        try:
            for rec in read_jsonl(Path(p)):
                lut[key_of(rec)][val_of(rec)] += 1
        except Exception:
            pass
    correct = total = fill_correct = fill_total = 0
    for p in paths[half:]:
        try:
            for rec in read_jsonl(Path(p)):
                k = key_of(rec)
                if k not in lut:
                    continue
                pred = lut[k].most_common(1)[0][0]
                total += 1
                hit = pred == val_of(rec)
                correct += hit
                fam_rows[k[0]][0] += hit
                fam_rows[k[0]][1] += 1
                if is_fill(rec):
                    fill_total += 1
                    fill_correct += hit
        except Exception:
            pass
    worst = sorted(((v[0] / v[1], k, v[1]) for k, v in fam_rows.items() if v[1] >= 20), reverse=True)[:10]
    report = {
        "metric": "positional lookup (family,step) -> (op,target-class) accuracy; lower is better; fill steps should approach chance",
        "overall_accuracy": correct / max(total, 1),
        "fill_step_accuracy": fill_correct / max(fill_total, 1),
        "test_rows": total,
        "note": "refs are randomized per episode, so target-class not exact ref is measured; a model still cannot know WHICH ref without reading pixels",
        "worst_families": [{"family": k, "accuracy": round(a, 3), "n": n} for a, k, n in worst],
    }
    Path(out_path).write_text(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    conn = sqlite3.connect("state/ledger.sqlite3", timeout=20)
    conn.row_factory = sqlite3.Row
    r = positional_shortcut_report(conn, "reports/positional-shortcut.json")
    print(json.dumps(r, indent=2)[:600])
