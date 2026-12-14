"""Self-test for the evaluator's text unit-value handling: per-ad lookup and independent quote verification."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))
import main as ev  # noqa: E402

Q = ("Signed contribution, effective 2026-12-15: $31 per qualifying unit for ad_42 and $17 for ad_57, net of "
     "returns.")
req = {"case_id": "case_x", "question": Q, "outcome_value_usd": None, "incentive_cost_usd": None}


def case(terms):
    return ev.Case(req, {}, {"verified_terms": terms}, None)


good = [{"role": "unit_value", "value": 31.0, "source_id": "case_x", "quote": "$31 per qualifying unit for ad_42",
         "applies_to": "ad_42", "pair": None},
        {"role": "unit_value", "value": 17.0, "source_id": "case_x", "quote": "$17 for ad_57", "applies_to": "ad_57",
         "pair": None}]
c = case(good)
uv, src = ev.unit_value_for(c)
assert (uv("ad_42", "s"), uv("ad_57", "s"), src) == (31.0, 17.0, "verified quote") and not c.fail, c.fail
# the net-value formula: outcomes x unit value - spend (14 x 19 - 81 = 185)
assert ev.primary_value({"outcomes": 14, "spend": 81.0, "o_status": "confirmed"}, {**req, "objective": "net_value"},
                        19.0) == 185
for bad, why in [({**good[0], "quote": "$31 per unit for ad_42"}, "not found"),          # not verbatim
                 ({**good[0], "value": 17.0}, "does not state exactly"),               # value not in quote
                 ({**good[1], "applies_to": "ad_42"}, "does not name"),                # wrong ad
                 ({**good[0], "source_id": "brief_3"}, "not the request")]:            # unverifiable source
    c = case([bad])
    uv, _ = ev.unit_value_for(c)
    assert uv(bad["applies_to"], "s") is None and c.fail and why in c.fail[0], (why, c.fail)
print("evaluator quote checks: PASS")
