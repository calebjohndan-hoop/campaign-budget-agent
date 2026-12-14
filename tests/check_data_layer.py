"""Step-1 checks: the deterministic data layer against the 37 worked samples and the scored inputs.

Run:  python tests/check_data_layer.py
Exits non-zero if a hard check fails. Prints soft comparisons (allocator vs samples) for review.
"""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from allocator import allocate  # noqa: E402
from config import SAMPLE_OUTPUT, SAMPLE_REQUESTS, SCORED_REQUESTS  # noqa: E402
from tools.bundle import gather  # noqa: E402
from tools.requests import load_requests  # noqa: E402

csv.field_size_limit(10**9)
failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


def close(a, b, tol=0.011):
    if a is None or b is None:
        return a is None and b is None
    return abs(round(a, 2) - b) <= tol


samples = {r["case_id"]: r for r in load_requests(SAMPLE_REQUESTS)}
with open(SAMPLE_OUTPUT, encoding="utf-8", newline="") as f:
    answers = {r["case_id"]: r for r in csv.DictReader(f)}

# 1. Every sample metric entry reproduced exactly; sample pairs == our candidate pairs.
n_entries = n_ok = 0
pair_sets = Counter()
alloc_exact = alloc_unalloc = 0
alloc_diffs = []
for cid, req in samples.items():
    b = gather(req)
    ours = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in b["entries"]}
    theirs = json.loads(answers[cid]["decision_metrics_json"])
    their_keys = {(m["ad_variant_id"], m["scope"]["scope_id"]) for m in theirs}
    pair_sets["same" if their_keys == set(ours) else ("sample subset" if their_keys < set(ours) else "differ")] += 1
    check(their_keys == set(ours), f"{cid}: listed pairs differ from sample")
    if their_keys - set(ours):
        failures.append(f"{cid}: sample pairs missing from candidates {sorted(their_keys - set(ours))}")
    for m in theirs:
        e = ours.get((m["ad_variant_id"], m["scope"]["scope_id"]))
        if e is None:
            continue
        n_entries += 1
        ps, ss = m["primary"], m["secondary"]
        ok = (close(e["primary"]["value"], ps["value"]) and e["primary"]["status"] == ps["status"]
              and close(e["secondary"]["value"], ss["value"]) and e["secondary"]["status"] == ss["status"]
              and e["secondary"]["meets_limit"] == ss["meets_limit"]
              and ("spend_usd" not in m or close(e["spend_usd"], m["spend_usd"]))
              and ("qualifying_outcomes" not in m or e["qualifying_outcomes"] == m["qualifying_outcomes"]))
        n_ok += ok
        check(ok, f"{cid} {m['ad_variant_id']} {m['scope']['scope_id']}: ours {e['primary']}, {e['secondary']} "
                  f"vs sample {ps}, {ss}")
    # No evidence after as_of in the bundle.
    check(all(d["delivery_date"] <= req["as_of"] for d in b["deliveries"]), f"{cid}: delivery after as_of")
    check(all(r for e in b["entries"] for r in e["_"]["pool"]["sources"]), f"{cid}: empty source id")

    # 2. Baseline allocator (no directives) vs the worked allocation. Soft: holds need step 3.
    res = allocate(req, b["entries"], b["scopes"], b["limits"])
    mine = sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"]) for a in res["allocations"])
    want = sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])
                  for a in json.loads(answers[cid]["allocations_json"]))
    alloc_exact += mine == want
    alloc_unalloc += abs(res["unallocated"] - float(answers[cid]["unallocated_budget_usd"])) < 0.01
    if mine != want:
        alloc_diffs.append((cid, mine, want, res["unallocated"], answers[cid]["unallocated_budget_usd"]))
    # Hard invariants regardless of the sample: reconciliation and the shared scope cap.
    total = sum(a["allocation_usd"] for a in res["allocations"])
    check(abs(total + res["unallocated"] - req["budget_usd"]) < 1e-6, f"{cid}: budget does not reconcile")
    per_scope = Counter()
    for a in res["allocations"]:
        per_scope[a["scope"]["scope_id"]] += a["allocation_usd"]
        check(float(a["allocation_usd"]).is_integer() and a["allocation_usd"] > 0, f"{cid}: non-whole amount")
    for sid, amt in per_scope.items():
        cap = b["scopes"][sid]["max_spend_usd"]
        check(cap is None or amt <= cap + 1e-9, f"{cid}: scope {sid} over shared cap {amt} > {cap}")

print(f"[1] sample metric entries reproduced: {n_ok}/{n_entries}")
print(f"    candidate pair sets vs sample: {dict(pair_sets)}")
print(f"[2] baseline allocator (no model, no directives): exact allocation {alloc_exact}/37, "
      f"unallocated match {alloc_unalloc}/37")
for d in alloc_diffs:
    print(f"    differs {d[0]}: ours {d[1]} unalloc {d[3]} | sample {d[2]} unalloc {d[4]}")

# 3. Shared scope cap on the case that proves it: case_16 scope_93 = $30 + $45 = $75.
req = samples["case_16"]
b = gather(req)
res = allocate(req, b["entries"], b["scopes"], b["limits"])
s93 = sum(a["allocation_usd"] for a in res["allocations"] if a["scope"]["scope_id"] == "scope_93")
print(f"[3] case_16 scope_93 total {s93} (cap {b['scopes']['scope_93']['max_spend_usd']})")
check(s93 <= 75, "case_16 scope_93 exceeds its shared cap")

# 4. Eligibility is by scope row, never by name: an ineligible scope is never funded (scored data).
scored = load_requests(SCORED_REQUESTS)
tag_cases = {"A1": [], "A1_decisive": [], "A3": [], "A4": [], "A7": [], "A8": []}
inelig_funded = 0
status_counts = Counter()
for req in scored:
    b = gather(req)
    for t in b["provisional_tags"]:
        tag_cases[t].append(req["case_id"])
    for e in b["entries"]:
        status_counts[("primary", e["primary"]["status"])] += 1
        status_counts[("secondary", e["secondary"]["status"])] += 1
    res = allocate(req, b["entries"], b["scopes"], b["limits"])
    for a in res["allocations"]:
        if b["scopes"][a["scope"]["scope_id"]]["eligible"] != 1:
            inelig_funded += 1
    check(abs(sum(a["allocation_usd"] for a in res["allocations"]) + res["unallocated"] - req["budget_usd"]) < 1e-6,
          f"{req['case_id']}: budget does not reconcile")
print(f"[4] scored: 500 bundles built; ineligible scopes funded: {inelig_funded}")
print(f"    entry statuses: {dict(sorted(status_counts.items()))}")
check(inelig_funded == 0, "an ineligible scope was funded")
print("[5] provisional-rule cases (scored):")
for t, cs in tag_cases.items():
    print(f"    {t}: {len(cs)} cases {cs[:12]}{' ...' if len(cs) > 12 else ''}")

print()
if failures:
    print(f"FAIL: {len(failures)} hard check(s)")
    for f_ in failures[:30]:
        print("  -", f_)
    sys.exit(1)
print("PASS: all hard checks")
