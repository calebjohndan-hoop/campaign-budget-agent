"""Self-test for one-block questions: the request's measure decides, and exactly one whole block is booked."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from allocator import allocate  # noqa: E402
from oneblock import ask_of  # noqa: E402

Q63 = ("Which pick yields more paid plans? Reserve one complete block, never a fraction of one. Scale each block's "
       "quoted budget against that ad's past spend and keep the whole qualifying outcomes it implies.")
assert ask_of({"question": Q63})["measure"] == "projected_outcomes"
assert ask_of({"question": "Every open ticket adds at most one error."}) is None


def entry(ad, out, spend, rank, uv=None):
    return {"ad_variant_id": ad, "scope": {"scope_id": "s1"}, "qualifying_outcomes": out, "spend_usd": spend,
            "primary": {"status": "confirmed", "value": 1.0}, "secondary": {"status": "confirmed", "meets_limit": True},
            "_": {"rank_key": rank, "unit_value": uv}}


scopes = {"s1": {"case_id": "c", "eligible": 1, "max_spend_usd": None}}
lim = lambda lid, usd: {"chosen": {"limit_id": lid, "max_spend_usd": usd, "remaining_capacity": None,  # noqa: E731
                                   "reason": f"Signed indivisible booking, flat price: ${usd:g} total."}}
req = {"case_id": "c", "budget_usd": 145.0, "objective": "max_confirmed_outcomes", "question": Q63}
# case_63: ad_29 is better per dollar (64/414.16 > 48/414.16) but ad_28's $131 block projects 15 vs ad_29's 9
r = allocate(req, [entry("ad_28", 48, 414.16, 0.1159), entry("ad_29", 64, 414.16, 0.1545)], scopes,
             {("s1", "ad_28"): lim("L707", 131), ("s1", "ad_29"): lim("L709", 62)})
assert [(a["ad_variant_id"], a["allocation_usd"]) for a in r["allocations"]] == [("ad_28", 131)], r["allocations"]
assert r["unallocated"] == 14 and {n["pair"][0]: n["ask_value"] for n in r["notes"]} == {"ad_28": 15, "ad_29": 9}
# a block that does not fit is skipped; never a partial block, never a second block
r = allocate({**req, "budget_usd": 100.0}, [entry("ad_28", 48, 414.16, 0.1), entry("ad_29", 64, 414.16, 0.2)],
             scopes, {("s1", "ad_28"): lim("L707", 131), ("s1", "ad_29"): lim("L709", 62)})
assert [(a["ad_variant_id"], a["allocation_usd"]) for a in r["allocations"]] == [("ad_29", 62)], r["allocations"]
# projected net: floor(160 x 242 / 1059.52) = 36 orders x (7.55 - 0.65) - 160 = 88.4 beats 46 x 4.55 - 160 = 49.3
QN = ("The two reservations are full-budget alternatives, so use at most one or keep the cash when neither nets a "
      "positive amount. Size each by its reservation price times past outcomes per past dollar, kept whole.")
reqn = {"case_id": "c", "budget_usd": 160.0, "objective": "net_value", "question": QN, "incentive_cost_usd": 0.65}
r = allocate(reqn, [entry("ad_127", 308, 1059.52, 0.9, 5.20), entry("ad_128", 242, 1059.52, 0.5, 7.55)], scopes, {})
assert [(a["ad_variant_id"], a["allocation_usd"]) for a in r["allocations"]] == [("ad_128", 160)], r["allocations"]
assert {n["pair"][0]: n["ask_value"] for n in r["notes"]} == {"ad_127": 49.3, "ad_128": 88.4}
r = allocate(reqn, [entry("ad_127", 30, 1059.52, 0.9, 5.20)], scopes, {})  # 4 x 4.55 - 160 < 0: hold
assert r["allocations"] == [] and r["unallocated"] == 160
print("one-block ranking: PASS")
