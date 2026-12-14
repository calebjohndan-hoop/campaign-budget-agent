"""Self-check for the rationale claim checks (narrative.claim_problems), using the three sample-run errors.
    python tests/check_claims.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from narrative import claim_context, text_problems  # noqa: E402

facts = {"scopes": {"scope_105": {"region": "Northeast"}, "scope_25": {"region": "West Coast"},
                    "scope_42": {"region": "Twin Cities"}, "scope_36": {"region": "Chicago"}},
         "room_if_budget_grows": {"ad_41|scope_42": 0, "ad_41|scope_36": 3},
         "binding_caps": [{"pair": "ad_41|scope_42", "binding": "scope cap"}, {"pair": "ad_41|scope_36", "binding": "budget"}],
         "comparisons": [],
         "pairs": [{"ad_id": "ad_06", "scope_id": "scope_76", "outcomes": 15, "spend": 64.0,
                    "secondary": {"num": 1, "den": 24}},
                   {"ad_id": "ad_107", "scope_id": "scope_38", "outcomes": 9, "spend": 50.0,
                    "secondary": {"num": 0, "den": 12}}],
         "computed": {}}
ctx = claim_context(facts)
bad = {"case_13 place": "ad_54|scope_25 is a Northeast option still waiting on results.",
       "case_03 test": "No additional money is needed for the proposed test as it fits the leftover budget.",
       "case_10 room": "If finance releases an additional dollar, scope_42 still has room because ad_41|scope_42 is bound by the scope cap.",
       "wrong binding": "ad_41|scope_36 is bound by the scope cap.",
       "case_03 zero": "No Apple units are reported as paid and fulfilled, so the count is zero.",
       "zero outcomes for a pair with 15": "ad_06|scope_76 recorded zero orders.",
       "no late orders for a pair with 1": "ad_06|scope_76 had no late orders.",
       "none of the units": "None of the units were fulfilled.",
       "total is zero": "The fulfilled unit count is 0 for the funded cohort.",
       "no deliveries": "There were no deliveries in Chicago."}
good = ["The Northeast is blocked because ad_54|scope_105 exceeds the limit.",
        "If finance releases another dollar, ad_41|scope_36 in Chicago still has room.",
        "ad_41|scope_42 is at its scope cap, so it has no room.",
        "Credit the first completed test-mode checkout.",
        "ad_107|scope_38 shows zero misroutes, a confirmed 0 of 12.",   # backed: numerator 0 in facts
        "No eligible pair meets the limit, so no money is committed.",  # not a data-count claim
        "No other ads were funded.",
        "The no-show rate for ad_06|scope_76 is 4.17%."]
for k, t in bad.items():
    assert text_problems(t, ctx), k
for t in good:
    assert not text_problems(t, ctx), t
from agent import with_budget  # noqa: E402
_r = {"budget_usd": 177.0}
assert with_budget("Fund ad_41.", _r, {"allocations": [{"allocation_usd": 103}, {"allocation_usd": 74}],
                                       "unallocated": 0.0}) == \
    "Fund ad_41. The full $177 budget is allocated."
assert with_budget("Fund ad_41.", _r, {"allocations": [{"allocation_usd": 103}], "unallocated": 74.0}) == \
    "Fund ad_41. Of the $177 budget, $74 is left unallocated."
assert with_budget("Hold.", _r, {"allocations": [], "unallocated": 177.0}) == \
    "Hold. The full $177 budget is left unallocated."
assert with_budget("Within the budget, fund ad_41.", _r, {"allocations": [], "unallocated": 0}) == \
    "Within the budget, fund ad_41."
from agent import with_secondary  # noqa: E402
_s = {"secondary_limit_pct": 8.0, "secondary_operator": "<=", "secondary_metric": "fold8_switcher_return_rate"}
assert with_secondary("Fund ad_41.", _s, {"allocations": [1]}) == \
    "Fund ad_41. The fold8 switcher return rate limit is at or below 8%; every funded booking meets it."
assert with_secondary("Hold.", _s, {"allocations": []}) == "Hold. The fold8 switcher return rate limit is at or below 8%."
assert with_secondary("Both stay under the 8% ceiling.", _s, {"allocations": [1]}) == "Both stay under the 8% ceiling."
print("claim checks: PASS")
