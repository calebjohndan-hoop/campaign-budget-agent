"""Compare a generated sample run with dataset/sample_output.csv, case by case.

  python tests/compare_sample.py [$ORCH_WORK_DIR/runs/sample_output.csv]
"""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from config import CODE_DIR, RUNS_DIR, SAMPLE_OUTPUT  # noqa: E402

csv.field_size_limit(10**9)


def load(p):
    with open(p, encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


def allocs(r):
    return {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in json.loads(r["allocations_json"])}


def main(path):
    ours, want = load(path), load(SAMPLE_OUTPUT)
    rows, exact = [], 0
    metric_ok = metric_n = 0
    ev_hit = ev_n = 0
    miss_types = {}
    for cid, w in want.items():
        o = ours[cid]
        a, b = allocs(o), allocs(w)
        same = a == b and abs(float(o["unallocated_budget_usd"]) - float(w["unallocated_budget_usd"])) < 0.01
        exact += same
        if not same:
            why = []
            for k in sorted(set(a) | set(b)):
                if k not in a:
                    why.append(f"sample funds {k[0]}/{k[1]} ${b[k]}, we do not")
                elif k not in b:
                    why.append(f"we fund {k[0]}/{k[1]} ${a[k]}, sample does not")
                elif a[k] != b[k]:
                    why.append(f"{k[0]}/{k[1]} ${a[k]} vs sample ${b[k]}")
            rows.append((cid, "; ".join(why)))
        om = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in json.loads(o["decision_metrics_json"])}
        for m in json.loads(w["decision_metrics_json"]):
            metric_n += 1
            x = om.get((m["ad_variant_id"], m["scope"]["scope_id"]))
            metric_ok += bool(x) and all(x[s]["value"] == m[s]["value"] and x[s]["status"] == m[s]["status"]
                                         for s in ("primary", "secondary")) \
                and x["secondary"]["meets_limit"] == m["secondary"]["meets_limit"]
        our_src = {e["source_id"] for e in json.loads(o["evidence_refs_json"])}
        for e in json.loads(w["evidence_refs_json"]):
            ev_n += 1
            ev_hit += e["source_id"] in our_src
            if e["source_id"] not in our_src:
                t = e["source_id"].rsplit("_", 1)[0]
                miss_types.setdefault(t, []).append(f"{cid}:{e['source_id']}")
    n = len(want)
    print(f"allocations + unallocated exact: {exact}/{n}; differ: {n - exact}")
    for cid, why in rows:
        print(f"  {cid}: {why}")
    print(f"decision metric entries identical (value, status, meets_limit): {metric_ok}/{metric_n}")
    print(f"sample evidence source_ids we also cite: {ev_hit}/{ev_n} ({100 * ev_hit / ev_n:.0f}%)")
    for t, xs in sorted(miss_types.items(), key=lambda x: -len(x[1])):
        print(f"  missing {t}: {len(xs)}  e.g. {', '.join(xs[:4])}")
    extra = sum(len({e["source_id"] for e in json.loads(ours[c]["evidence_refs_json"])}
                    - {e["source_id"] for e in json.loads(want[c]["evidence_refs_json"])}) for c in want)
    print(f"ids we cite that the sample does not: {extra}")
    nonempty = lambda col, rs: sum(r[col] != "[]" for r in rs.values())  # noqa: E731
    for col in ("creative_recommendations_json", "comparisons_json"):
        both = sum(ours[c][col] != "[]" and want[c][col] != "[]" for c in want)
        print(f"{col} non-empty: ours {nonempty(col, ours)}/{n}, sample {nonempty(col, want)}/{n}, "
              f"both {both}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else RUNS_DIR / "sample_output.csv")
