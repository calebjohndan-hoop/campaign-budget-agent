"""Self-test for fixed booking options (fixedoptions.py, rule A8) on a made-up request with the same structure as
the two dataset cases: two standalone options and one overlapping two-market bundle, bought whole, at most once."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fixedoptions  # noqa: E402
from allocator import allocate  # noqa: E402

Q = ("Budget: $120. Three fixed booking options are on offer. East reel: spend $60 on ad_7 in Eastgate for 12 "
     "qualifying sales from 25 installs with 5 expected uninstalls. West card: spend $60 on ad_8 in Westbrook for 7 "
     "qualifying sales from 25 installs with 0 expected uninstalls. Dual pack: spend $48 on Eastgate ad_7 for 10 "
     "qualifying sales and $54 on Westbrook ad_8 for 6. The bundle projects 1 uninstall from 14 Eastgate installs and 1 "
     "from 22 Westbrook installs. Take each option at most once; they are sold whole.")
scopes = {"s1": {"case_id": "c", "region": "Eastgate", "eligible": 1, "max_spend_usd": 80.0},
          "s2": {"case_id": "c", "region": "Westbrook", "eligible": 1, "max_spend_usd": 64.0}}
req = {"case_id": "c", "question": Q, "budget_usd": 120.0, "objective": "max_confirmed_outcomes",
       "secondary_operator": "<=", "secondary_limit_pct": 10.0}
entry = lambda ad, sid: {"ad_variant_id": ad, "scope": {"scope_id": sid}, "qualifying_outcomes": 1, "spend_usd": 1,  # noqa: E731
                         "primary": {"status": "confirmed", "value": 1.0},
                         "secondary": {"status": "confirmed", "meets_limit": True}, "_": {"rank_key": 1.0}}
E = [entry("ad_7", "s1"), entry("ad_8", "s2")]
book = lambda r: sorted((a["ad_variant_id"], a["allocation_usd"]) for a in r["allocations"])  # noqa: E731

p = fixedoptions.parse(req, scopes)
assert [o["label"] for o in p["options"]] == ["East reel", "West card", "Dual pack"], p
assert p["options"][2]["legs"][0] == {"ad": "ad_7", "place": "Eastgate", "usd": 48.0, "outcomes": 10,
                                      "uninstalls": 1, "installs": 14, "scope": "s1"}
# both standalone options: $120, 19 sales, 5 of 50 = 10% meets the combined 10% limit and beats the bundle's 16
r = allocate(req, E, scopes, {})
assert book(r) == [("ad_7", 60), ("ad_8", 60)] and r["unallocated"] == 0, book(r)
# a 13% per-market cap rules out Eastgate's 5 of 25 = 20%: the bundle wins, $18 stays unallocated
r = allocate({**req, "question": Q + " Keep a 13% uninstall cap in every funded market."}, E, scopes, {})
assert book(r) == [("ad_7", 48), ("ad_8", 54)] and r["unallocated"] == 18, book(r)
# an ad limit below an option's spend rules that option out; the bundle never combines with an option it overlaps
r = allocate(req, E, scopes, {("s1", "ad_7"): {"chosen": {"limit_id": "L", "max_spend_usd": 55.0}}})
assert book(r) == [("ad_7", 48), ("ad_8", 54)], book(r)
# a budget no combination fits holds everything
r = allocate({**req, "budget_usd": 40.0}, E, scopes, {})
assert r["allocations"] == [] and r["held"] == "no valid fixed booking option"
# wording the parser cannot read completely is not claimed (the classifier reports it instead)
assert not fixedoptions.claims({**req, "question": "Take each option at most once."}, scopes)
assert fixedoptions.parse({**req, "question": "Plain request."}, scopes) is None
print("fixed booking options: PASS")
