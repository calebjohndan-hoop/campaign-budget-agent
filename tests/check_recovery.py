"""Self-check for the code-built recovery (agent._winner, agent._first_line, agent._varied_held).
    python tests/check_recovery.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import _first_line, _varied_held, _winner  # noqa: E402


def arm(ad, spend, outcomes, num=None, den=None, status="confirmed"):
    sec = {"secondary_status": "confirmed", "numerator": num, "denominator": den, "rate_pct": 100 * num / den} \
        if den else {"secondary_status": "pending"}
    return {"ad_ids": [ad], "changed_element": "Arm B contains the change. Swapped the hero photo. Bolder headline.",
            "held_fixed": "Both arms shared region, device mix, button text, and daily cap. More.",
            "pool": {"spend": spend, "outcomes": outcomes, "outcome_status": status, **sec}}


req = {"objective": "cost_per_outcome", "secondary_metric": "refund_rate", "secondary_operator": "<=",
       "secondary_limit_pct": 8.0}
c = {"arms": {"arm_01": arm("ad_1", 665.35, 77, 56, 770), "arm_02": arm("ad_2", 665.35, 175, 49, 714)}}
assert _winner(c, req) == "arm_02 (ad_2) wins on cost per outcome ($3.80 vs $8.64) and meets the 8% limit.", _winner(c, req)
c["arms"]["arm_02"] = arm("ad_2", 665.35, 175, 90, 714)
assert _winner(c, req).endswith("but misses the 8% limit; arm_01 is the arm that meets it."), _winner(c, req)
c["arms"]["arm_02"] = arm("ad_2", 665.35, 175, status="pending")
assert _winner(c, req) == "No winner yet: arm_02 outcomes are pending.", _winner(c, req)
c["arms"]["arm_02"] = arm("ad_2", 665.35, 0, 1, 10)
assert _winner(c, req).startswith("arm_01 (ad_1) wins on cost per outcome ($8.64 vs no outcomes)"), _winner(c, req)
m = {**req, "objective": "max_confirmed_outcomes"}
c = {"arms": {"arm_01": arm("ad_1", 100, 10, 1, 100), "arm_02": arm("ad_2", 100, 10, 1, 100)}}
assert _winner(c, m) == "The arms tie on confirmed outcomes for the spend (10 on $100.00).", _winner(c, m)
n = {**req, "objective": "net_value"}
c = {"arms": {"arm_01": arm("ad_1", 100, 10, 1, 100), "arm_02": arm("ad_2", 100, 20, 1, 100)}}
assert _winner(c, n).startswith("The request ranks by net value, which the arms do not record; on cost per outcome, "
                                "arm_02 (ad_2) wins"), _winner(c, n)
assert _varied_held(c) == (["Swapped the hero photo.", "Bolder headline."],
                           ["region", "device mix", "button text", "daily cap"]), _varied_held(c)
assert _first_line("Fresh bread daily. Order now!\nSecond line") == "Fresh bread daily."
assert _first_line("\n  No stop here  \nnext") == "No stop here"
assert _first_line(None) == ""
print("check_recovery: PASS")
