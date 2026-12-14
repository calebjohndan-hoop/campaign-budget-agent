"""Per-stage token use and sample agreement for a (partial) model run.  python tests/stage_report.py <run>"""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from config import CODE_DIR, RUNS_DIR, SAMPLE_OUTPUT, TRACE_DIR  # noqa: E402

csv.field_size_limit(10**9)


def main(run):
    rd = RUNS_DIR / run
    usage = [json.loads(x) for x in (rd / "usage.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    recs = {json.loads(x)["case_id"]: json.loads(x) for x in (rd / "run_log.jsonl").read_text(encoding="utf-8").splitlines()}
    n = len(recs)
    stage = defaultdict(lambda: [0, 0, 0, set()])
    per_case = defaultdict(int)
    for u in usage:
        s = stage[(u["stage"], u["model"].split("/")[-1])]
        s[0] += 1; s[1] += u["prompt_tokens"]; s[2] += u["completion_tokens"]; s[3].add(u["case_id"])
        if u["stage"] != "vision":
            per_case[u["case_id"]] += u["prompt_tokens"] + u["completion_tokens"]
    print(f"{n} cases. stage | model | calls | in | out | avg per case that used it | avg per case over all {n}")
    for (st, m), (c, i, o, cs) in sorted(stage.items()):
        print(f"  {st:22s} {m:13s} {c:3d} {i:7d} {o:6d}  {(i + o) / len(cs):7.0f}  {(i + o) / n:7.0f}")
    tot = sum(i + o for c, i, o, _ in stage.values())
    text = sum(per_case.values())
    print(f"  all stages: {tot} tokens ({tot / n:.0f}/case); text models only {text / n:.0f}/case; "
          f"vision {tot - text}")
    tiers = defaultdict(list)
    for cid, r in recs.items():
        tiers[r["tier"]].append(per_case.get(cid, 0))
    for t, xs in tiers.items():
        print(f"  tier {t}: {len(xs)} cases, avg text tokens {sum(xs) / len(xs):.0f}, max {max(xs)}")
    want = {r["case_id"]: r for r in csv.DictReader(open(SAMPLE_OUTPUT, encoding="utf-8"))}
    print("\ncase | tier | model | alloc match | creative ours/sample | comparisons ours/sample | dropped | tokens")
    cells = [0, 0, 0, 0]
    for cid, r in recs.items():
        row, w = r["row"], want.get(cid)
        a = {(x["ad_variant_id"], x["scope"]["scope_id"]): x["allocation_usd"] for x in json.loads(row[1])}
        b = {(x["ad_variant_id"], x["scope"]["scope_id"]): x["allocation_usd"] for x in json.loads(w["allocations_json"])}
        ok = a == b and abs(float(row[2]) - float(w["unallocated_budget_usd"])) < 0.01
        oc, sc = len(json.loads(row[4])), len(json.loads(w["creative_recommendations_json"]))
        ok2 = [c["status"] for c in json.loads(row[5])]
        sk2 = [c["status"] for c in json.loads(w["comparisons_json"])]
        cells[0] += oc > 0; cells[1] += sc > 0; cells[2] += bool(ok2); cells[3] += bool(sk2)
        print(f"  {cid:9s} {r['tier']:11s} {(r['model'] or '-').split('/')[-1]:13s} {'yes' if ok else 'NO ':3s}  "
              f"{oc}/{sc}  {ok2}/{sk2}  {r['dropped_directives']}  {per_case.get(cid, 0)}")
    print(f"non-empty creative cells ours {cells[0]} vs sample {cells[1]}; comparison cells ours {cells[2]} vs sample {cells[3]}")


if __name__ == "__main__":
    main(sys.argv[1])
