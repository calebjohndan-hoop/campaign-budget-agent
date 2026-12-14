"""Proposed-test terms read by code from signed text; timing and cost from code; notes when not given."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import code_test_terms  # noqa: E402
from feasibility import test_feasibility  # noqa: E402

L426 = ("Signed slot for this flight. Launch begins 2027-03-04. Media runs $31 per arm, with no fee. It needs 33 "
        "shoppers per arm, has 40 available per arm, and fills 17 per arm each day. Allow three days after delivery "
        "to read it.")
b = {"request": {"case_id": "c426", "as_of": "2027-03-01", "question": "The readout is due by March 8."},
     "limits": {("s", "a"): {"visible": [{"limit_id": "ad-limit_x1", "reason": L426}]}}}
model = [{"role": "result_needed_by", "value": __import__("datetime").date(2027, 3, 8), "source_id": "c426",
          "quote": "readout is due by March 8"}]
terms, _ = code_test_terms(b, model)
f, _ = test_feasibility(terms, b["request"], 70.0, {"testing_allowance_usd": 320}, 2)
assert (f["estimated_cost_usd"], f["test_start_date"], f["delivery_days"], f["review_days"], f["result_date"],
        f["fits_deadline"], f["fits_budget"]) == (62.0, "2027-03-04", 2, 3, "2027-03-09", False, True), f
assert "not a cap" in f["caveat"] and "caps" not in f["caveat"]

L433 = ("Begins April 6; allow one more day after delivery for tallies. Plan K costs $35 total, needs 30 visitors per "
        "arm, has 36 available per arm, and fills 10 per arm per day. Plan M costs $26 total, needs 18 per arm, fills "
        "9 per arm per day, and has 20 visitors per arm overall.")
b = {"request": {"case_id": "c433", "as_of": "2027-04-06", "question": "Choose the largest plan whose result is "
                 "ready by April 9."},
     "limits": {("s", "a"): {"visible": [{"limit_id": "ad-limit_x2", "reason": L433}]}}}
model = [{"role": "test_total_price", "value": 26.0, "quote": "Plan M costs $26 total"},
         {"role": "sample_per_arm", "value": 18.0, "quote": "needs 18 per arm"},
         {"role": "test_start_date", "value": __import__("datetime").date(2027, 4, 6), "quote": "Begins April 6"},
         {"role": "review_days", "value": 1, "quote": "allow one more day after delivery"}]
terms, _ = code_test_terms(b, model)
assert [t["value"] for t in terms if t["role"] == "daily_assignment_per_arm"] == [9.0]  # the chosen slot's sentence
f, _ = test_feasibility(terms, b["request"], 30.0, {}, 2)
assert (f["estimated_cost_usd"], f["result_date"], f["fits_deadline"]) == (26.0, "2027-04-09", True), f

# a per-arm price the model mis-roled as the total: code's reading wins, both arms are costed
b = {"request": {"case_id": "c122", "as_of": "2026-07-22", "question": "A fair split costs $24 for each arm."},
     "limits": {}}
terms, notes = code_test_terms(b, [{"role": "test_total_price", "value": 24.0, "quote": "$24 for each arm"}])
f, _ = test_feasibility(terms, b["request"], 31.0, {}, 2)
assert f["estimated_cost_usd"] == 48.0 and f["fits_budget"] is False and f["over_budget_by_usd"] == 17.0, f
# nothing stated: no cost or timing invented, the test says what is missing
f, _ = test_feasibility([], {"as_of": "2026-10-06"}, 0.0, {}, 2)
assert "estimated_cost_usd" not in f and "fits_deadline" not in f and "Needed" in f["cost_note"] and "Needed" in f["timing_note"]
print("PASS check_test_terms")
from plan import test_sentence  # noqa: E402
t = {"status": "proposed", "arms": ["A", "B"], "estimated_cost_usd": 46.0, "available_for_test_usd": 46.0,
     "fits_budget": True, "result_date": "2026-12-14", "result_needed_by": "2026-12-13", "fits_deadline": False}
assert test_sentence({"comparisons": [t]}) == ("The proposed test of A against B costs $46 for both arms, within the $46 "
                                               "left after the rollout; its result would be ready on 2026-12-14, after "
                                               "the 2026-12-13 date."), test_sentence({"comparisons": [t]})
assert test_sentence({"comparisons": [{"status": "proposed", "arms": ["A", "B"]}]}).endswith(
    "has no stated price, so it is not costed against the money left after the rollout; no date for the result is given.")
print("PASS test_sentence")
