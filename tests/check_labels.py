"""Prompt labels never reach a rationale; mechanical FACTS notation is rewritten; the reason sentence uses row numbers."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import LABELS  # noqa: E402
from narrative import label_leaks, plain_labels  # noqa: E402
from plan import reason_sentence  # noqa: E402

caps, fields = LABELS
assert {"ROOM IF THE BUDGET GROWS", "FUNDED TOTALS", "PROPOSED TEST", "FACTS"} <= caps and "CTA" not in caps
assert "fits_budget" in fields and not any(ch.isdigit() for f in fields for ch in f)
req = {"objective": "cost_per_outcome", "secondary_metric": "late_gift_delivery_rate"}
assert label_leaks("ad_28 can take more only as ROOM IF THE BUDGET GROWS gives it.", LABELS, req) == \
    ["ROOM IF THE BUDGET GROWS"]
assert label_leaks("The test fits_budget.", LABELS, req) == ["fits_budget"]
assert label_leaks("Fund ad_9 in Texas; the CTA works.", LABELS, req) == []
t = plain_labels("ad_147|scope_140 (Greater London) keeps late_gift_delivery_rate <= 8% at cost_per_outcome.",
                 req, {"scope_140": "Greater London"})
assert t == "ad_147 in Greater London keeps late gift delivery rate at or below 8% at cost per outcome.", t
assert label_leaks(t, LABELS, req) == []

# case_158 shape: net value per dollar is not a row field, so the comparison is in words with row values only
E = lambda ad, v, out, rk: {"ad_variant_id": ad, "scope": {"scope_id": "s1"}, "spend_usd": 996.93,  # noqa: E731
                             "qualifying_outcomes": out, "primary": {"value": v}, "secondary": {"value": 5.0},
                             "_": {"rank_key": rk}}
plan = {"allocations": [{"ad_variant_id": "ad_123", "scope": {"scope_id": "s1"}, "allocation_usd": 155}],
        "decision_metrics": [E("ad_123", 3843.07, 220, 3.85), E("ad_124", 3403.07, 176, 3.41)]}
res = {"notes": [{"pair": ("ad_123", "s1"), "reason": "fundable", "binding": "budget", "allocated": 155},
                 {"pair": ("ad_124", "s1"), "reason": "fundable"}],
       "ranked": [("ad_123", "s1"), ("ad_124", "s1")], "priority": [], "ask": None}
s = reason_sentence({"objective": "net_value", "secondary_metric": "x_rate"}, plan, res, {"s1": {"region": "Coast"}})
assert s == ("Ranked by net value per dollar of past spend, ad_123 returns more per dollar than ad_124 (net value "
             "$3,843.07 on $996.93 spend, against $3,403.07 on $996.93); its $155 booking is set by the budget."), s
print("PASS check_labels")
assert plain_labels("Ad_58|scope_366 (US Eastern) has 17/289=5.88% and 55 of 590 = 9.32%.", req, {}) == \
    "ad_58 in US Eastern has 5.88% (17 of 289) and 9.32% (55 of 590).", "notation"
assert label_leaks("The test with arms ['ad_135','ad_137'] needs a price.", LABELS, req) == ["[", "]"]
print("PASS notation")

# case_460 shape: a higher-ranked pair had no room, so the funded ad is next, not "better per dollar"
E2 = lambda ad, sid, v, rk: {"ad_variant_id": ad, "scope": {"scope_id": sid}, "spend_usd": 100.0,  # noqa: E731
                             "qualifying_outcomes": 1, "primary": {"value": v}, "secondary": {"value": 5.0},
                             "_": {"rank_key": rk}}
plan2 = {"allocations": [{"ad_variant_id": "ad_123", "scope": {"scope_id": "s5"}, "allocation_usd": 155}],
         "decision_metrics": [E2("ad_123", "s5", 858, 8.58), E2("ad_124", "s6", 1032, 10.32), E2("ad_124", "s5", 510, 5.1)]}
res2 = {"notes": [{"pair": ("ad_123", "s5"), "reason": "fundable", "binding": "budget", "allocated": 155},
                  {"pair": ("ad_124", "s6"), "reason": "no room (scope cap)"}, {"pair": ("ad_124", "s5"), "reason": "fundable"}],
        "ranked": [("ad_124", "s6"), ("ad_123", "s5"), ("ad_124", "s5")], "priority": [], "ask": None}
s2 = reason_sentence({"objective": "net_value", "secondary_metric": "x_rate"}, plan2, res2,
                     {"s5": {"region": "New York"}, "s6": {"region": "New York"}})
assert s2 == ("ad_124 in New York (s6) ranks higher on net value per dollar of past spend but has no room left under "
              "the market's spending cap, so ad_123 in New York (s5) is funded next; its $155 booking is set by the budget."), s2
print("PASS higher-ranked without room")
