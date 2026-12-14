"""Model-off check: with every model item dropped (an empty submission, no model call at all), agent.build must
allocate exactly what plan.deterministic_plan allocates, except where the code-side unit-value backstop
(agent.signed_contribution_terms) found a signed unit value. So any other difference between a final row and the
code-only plan is traceable to a verified model quote, never to the agent path itself.

  python tests/check_model_off.py [final.csv]   (with final.csv: also lists which final rows differ from code-only)
"""
import csv
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
import agent  # noqa: E402
import llm  # noqa: E402
from config import SCORED_REQUESTS  # noqa: E402
from plan import deterministic_plan  # noqa: E402
from schemas import Submission  # noqa: E402
from tools.bundle import gather  # noqa: E402
from tools.requests import load_requests  # noqa: E402


def _no_model(*a, **k):
    raise AssertionError("model call attempted with the model off")


llm.chat = _no_model
agent.write_rationale = lambda *a, **k: ""  # rationale text is not under test; allocations are
key = lambda p: (sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])  # noqa: E731
                        for a in p["allocations"]), round(p["unallocated"], 2))

reqs = load_requests(SCORED_REQUESTS)
code_only, diff, backstop = {}, [], set()
for req in reqs:
    b = gather(req)
    base = deterministic_plan(b)
    code_only[req["case_id"]] = key(base)
    tr = {}
    plan, _ = agent.build(b, Submission(), agent.Evidence(b, req["case_id"]), tr, None)
    if tr.get("unit_values_found_by_code"):
        backstop.add(req["case_id"])
    if key(plan) != key(base):
        diff.append(req["case_id"])
print(f"model off: {len(reqs) - len(diff)}/{len(reqs)} equal the code-only plan; differ: {diff}")
print(f"unit-value backstop fired in {len(backstop)} cases: {sorted(backstop, key=lambda c: int(c[5:]))}")
bad = [c for c in diff if c not in backstop]
assert not bad, f"differ from the code-only plan without a backstop: {bad}"

if len(sys.argv) > 1:  # final rows against the code-only plan
    csv.field_size_limit(10**9)
    final = {r["case_id"]: r for r in csv.DictReader(open(sys.argv[1], encoding="utf-8"))}
    fd = [c for c, r in final.items() if (sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])
          for a in json.loads(r["allocations_json"])), round(float(r["unallocated_budget_usd"]), 2)) != code_only[c]]
    fd.sort(key=lambda c: int(c[5:]))
    print(f"final rows: {len(final) - len(fd)}/{len(final)} equal the code-only plan; differ {len(fd)}: {fd}")
    print(f"  of which backstop: {[c for c in fd if c in backstop]}; other: {[c for c in fd if c not in backstop]}")
print("model off: PASS")
