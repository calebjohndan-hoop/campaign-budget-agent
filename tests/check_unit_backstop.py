"""Self-test for agent.signed_contribution_terms: finds one signed contribution per pair in the in-force limit row."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402

rec = lambda lid, reason: {"limit_id": lid, "reason": reason}  # noqa: E731
b = {"request": {"objective": "net_value", "outcome_value_usd": None}, "ads": {"ad_61": {}, "ad_62": {}, "ad_63": {}},
     "limits": {("s", "ad_61"): {"chosen": rec("L1", "Slot locked at $140. Contribution is $7.35 per "
                                                    "qualifying booking, perks excluded.")},
                ("s", "ad_62"): {"chosen": rec("L2", "Updated later: a contribution of $12.80, perks excluded.")},
                ("s", "ad_63"): {"chosen": rec("L3", "Contribution is $4 per qualifying sale. Contribution is $8 per "
                                                    "qualifying sale.")}}}
got = agent.signed_contribution_terms(b, {"terms": []})
assert [(t["applies_to"], t["value"], t["source_id"]) for t in got] == [("ad_61", 7.35, "L1")], got  # ambiguous L3 skipped
assert got[0]["quote"].startswith("Contribution is $7.35 per qualifying booking") and got[0]["found_by"] == "code"
assert agent.signed_contribution_terms(b, {"terms": [{"role": "unit_value", "applies_to": "ad_61", "pair": None}]}) == []
assert agent.signed_contribution_terms({**b, "request": {"objective": "net_value", "outcome_value_usd": 26.0}},
                                       {"terms": []}) == []
Q = ("Price each item at its agreed rate. Signed contribution from 2027-01-04: $14 per qualifying unit for ad_61 and "
     "$29 for ad_62.")
rq = {"objective": "net_value", "outcome_value_usd": None, "case_id": "case_x", "question": Q, "as_of": "2027-01-05"}
got = agent.signed_contribution_terms({**b, "request": rq, "limits": {}}, {"terms": []})
assert [(t["applies_to"], t["value"], t["quote"]) for t in got] == [
    ("ad_61", 14.0, "$14 per qualifying unit for ad_61"), ("ad_62", 29.0, "$29 for ad_62")], got
early = {**rq, "as_of": "2027-01-03"}  # terms not yet effective at as_of: not used
assert agent.signed_contribution_terms({**b, "request": early, "limits": {}}, {"terms": []}) == []
print("unit value backstop: PASS")
