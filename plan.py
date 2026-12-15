"""Deterministic plan: allocations, metrics, evidence and a template rationale from code values only.

This is the skeleton (step 2) and the fallback plan (DESIGN.md §9). The model layer (step 3) adds
directives, creative recommendations, comparisons and wording on top; it never changes an amount."""
import re

from fixedoptions import explain
from allocator import allocate


def _fmt_usd(x):
    return f"${x:,.2f}".replace(".00", "")


def _primary_text(e, objective):
    v = e["primary"]["value"]
    if v is None:
        return f"primary {e['primary']['status']}"
    if objective == "cost_per_outcome":
        return f"{_fmt_usd(v)} per outcome"
    if objective == "net_value":
        return f"net {_fmt_usd(v)} ({_fmt_usd(v / e['spend_usd'])} per $ spent)"
    return f"{v} confirmed outcomes"


def evidence_refs(b, res, used=None):
    """Cite every record the plan used, each with what it supports.

    Always: the request, each listed pair's deliveries and reports, its scope, and the ad limit in force.
    From the investigation (`used`): segments, ads, A/B comparisons and limits whose text was quoted."""
    from tools.frames import label
    used = used or {}
    req = b["request"]
    refs, seen = [], set()

    def add(sid, detail):
        if sid and sid not in seen:
            seen.add(sid)
            refs.append({"source_id": sid, "detail": detail})

    add(req["case_id"], f"{_fmt_usd(req['budget_usd'])} budget; {req['secondary_metric']} must be "
                        f"{req['secondary_operator']} {req['secondary_limit_pct']:g}%; evidence cutoff {req['as_of']}")
    dels = {d["delivery_id"]: d for d in b["deliveries"]}
    for e in b["entries"]:
        p, ad_id, sid = e["_"]["pool"], e["ad_variant_id"], e["scope"]["scope_id"]
        tag = f"{ad_id} in {sid}"
        for did in p["delivery_ids"]:
            d = dels[did]
            add(did, f"{ad_id} ran in {sid} on {d['delivery_date']}: {_fmt_usd(d['spend_usd'])} spent, "
                     f"{d['impressions']:,} impressions, {d['clicks']:,} clicks")
        for src in p["sources"]:
            if src.startswith("outcome-report"):
                add(src, f"{tag}: {p['outcomes']} qualifying outcomes from {_fmt_usd(p['spend'])} spend"
                    if p["outcome_status"] == "confirmed" else f"{tag}: outcome {p['outcome_status']}")
            elif src.startswith("secondary-report"):
                add(src, f"{tag}: {p['numerator']} of {p['denominator']} ({p['rate_pct']:.2f}%)"
                    if p["secondary_status"] == "confirmed" else f"{tag}: secondary {p['secondary_status']}")
    for e in b["entries"]:
        s = b["scopes"][e["scope"]["scope_id"]]
        where = ", ".join(x for x in (s.get("region"), s.get("country"), s.get("platform"), s.get("channel")) if x)
        cap = "no scope cap" if s["max_spend_usd"] is None else f"shared spend cap {_fmt_usd(s['max_spend_usd'])}"
        add(s["scope_id"], f"Eligible scope ({where}); {cap}")
        lim = (b["limits"].get((s["scope_id"], e["ad_variant_id"])) or {}).get("chosen")
        if lim:
            add(lim["limit_id"], f"{e['ad_variant_id']} in {s['scope_id']} capped at "
                                 f"{_fmt_usd(lim['max_spend_usd'])} from {lim['effective_on']}")
    all_limits = {r["limit_id"]: r for v in b["limits"].values() for r in v["visible"] + v["future"]}
    for lid in sorted(used.get("limits", ())):
        r = all_limits.get(lid)
        if r:
            add(lid, f"Limit text used for stated terms: {r['reason'][:140]}")
    comps = {c["comparison_id"]: c for c in b["comparisons"]}
    for cid in sorted(used.get("comparisons", ())):
        c = comps[cid]
        first = next(iter(c["arms"].values()))
        add(cid, f"Completed comparison; changed: {first['changed_element'][:140]}")
        for arm_id, a in c["arms"].items():
            for did in a["delivery_ids"]:
                d = dels.get(did)
                if d:
                    add(did, f"{arm_id} delivery: {d['ad_id']} in {d['scope_id']} on {d['delivery_date']}, "
                             f"{_fmt_usd(d['spend_usd'])} spent")
    segs = {s["segment_report_id"]: s for s in b["segments"]}
    for sid in sorted(used.get("segments", ())):
        s = segs.get(sid)
        if s:
            add(sid, f"{label(s['segment_start_ms'])}–{label(s['segment_end_ms'])} in {s['delivery_id']}: "
                     f"{s['playbacks_at_start']} playbacks at start, {s['playbacks_at_end']} at end, "
                     f"{s['cta_clicks']} CTA clicks")
    for ad_id in sorted(used.get("ads", ())):
        ad = b["ads"].get(ad_id) or next((p["ad"] for p in b["peers"] if p["ad"]["ad_id"] == ad_id), None)
        if ad:
            who = "Client" if ad["ad_source"] == "campaign" else f"Peer ({ad['brand']})"
            add(ad_id, f"{who} creative inspected: {(ad['ad_copy'] or '').strip()[:120]}")
    return refs


def _rationale(b, res):
    req = b["request"]
    entries = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in b["entries"]}
    parts = []
    goal = {"cost_per_outcome": f"the lowest cost per {req['success_event'].replace('_', ' ')}",
            "net_value": "the highest net value per dollar",
            "max_confirmed_outcomes": f"the most confirmed {req['success_event'].replace('_', ' ')}s per dollar"}[req["objective"]]
    limit = (f"{req['secondary_metric'].replace('_', ' ')} {'at or below' if req['secondary_operator'] == '<=' else 'at or above'} "
             f"{req['secondary_limit_pct']:g}%")
    if res["allocations"]:
        funded = "; ".join(
            f"{a['ad_variant_id']} in {a['scope']['scope_id']} {_fmt_usd(a['allocation_usd'])} "
            f"({_primary_text(entries[(a['ad_variant_id'], a['scope']['scope_id'])], req['objective'])})"
            for a in res["allocations"])
        parts.append(f"The goal is {goal} with {limit}. Of the {_fmt_usd(req['budget_usd'])} budget, fund {funded}; "
                     f"each has settled results that meet the limit.")
    else:
        parts.append(f"The goal is {goal} with {limit}. Hold the full {_fmt_usd(req['budget_usd'])}: "
                     + ("the request has no budget." if req["budget_usd"] == 0 else
                        "no eligible pair has a settled result that meets the limit."))
    if res["allocations"] and res["unallocated"] >= 1:
        binds = sorted({f"{n['binding']} on {n['pair'][0]} in {n['pair'][1]}" for n in res["notes"]
                        if n.get("allocated") and n.get("binding") not in (None, "budget")})
        parts.append(f"Leave {_fmt_usd(res['unallocated'])} unallocated"
                     + (f" because {', '.join(binds)} bind" if binds else "")
                     + " and no other eligible pair passes.")
    blocked = [n for n in res["notes"] if not n["fundable"] and n["pair"] in entries][:4]
    if blocked:
        txt = []
        for n in blocked:
            e = entries[n["pair"]]
            why = n["reason"]
            if why == "secondary limit missed":
                why = f"misses the limit at {e['secondary']['value']:.2f}%"
            elif why.startswith("secondary pending") or why.startswith("primary pending"):
                dates = sorted(d for _, _, d in e["_"]["pool"]["pending"])
                why = f"result pending until {dates[-1]}" if dates else why
            txt.append(f"{n['pair'][0]} in {n['pair'][1]} {why}")
        parts.append("Not funded: " + "; ".join(txt) + ".")
    return " ".join(parts)


def deterministic_plan(b, directives=None):
    """A complete output row for one gathered request `b`, built by code alone.

    directives (from agent.directives_from) are passed to allocator.allocate unchanged. The private "_alloc" key
    holds the allocator result for later steps; the writer drops it."""
    req = b["request"]
    res = allocate(req, b["entries"], b["scopes"], b["limits"], directives)
    if res.get("fixed"):  # fixed booking options: the code-built option rationale replaces the per-dollar template
        text, extra = explain(req, res["fixed"]["parsed"], res["fixed"]["rows"])
        refs = evidence_refs(b, res)
        return {"case_id": req["case_id"], "allocations": res["allocations"], "unallocated": res["unallocated"],
                "decision_metrics": b["entries"], "creative_recommendations": [], "comparisons": [],
                "evidence_refs": refs[:1] + extra + refs[1:], "rationale": text, "_alloc": res}
    return {
        "case_id": req["case_id"],
        "allocations": res["allocations"],
        "unallocated": res["unallocated"],
        "decision_metrics": b["entries"],
        "creative_recommendations": [],
        "comparisons": [],
        "evidence_refs": evidence_refs(b, res),
        "rationale": _rationale(b, res) + " " + reason_sentence(req, {"allocations": res["allocations"],
                                                                      "decision_metrics": b["entries"]}, res, b["scopes"]),
        "_alloc": res,
    }


def a1_note(b):
    """Code-built sentence for a case where provisional rule A1 decides a cap (tag A1_decisive): which limit row was
    applied and which it replaced. Only ids and the applied cap, which the row already holds; no allocation changes."""
    out = []
    for (sid, ad), v in sorted(b["limits"].items()):
        if "A1_decisive" not in v.get("tags", []):
            continue
        ch = v["chosen"]
        older = [r["limit_id"] for r in v["visible"] if r["limit_id"] != ch["limit_id"]]
        what = (ch["reason"] or "").strip().rstrip(".").lower()
        what = what if what and not re.search(r"\d", what) else "latest limit row"
        out.append(f"The spending limit for {ad} in {sid} is {ch['limit_id']} ({what}), {_fmt_usd(ch['max_spend_usd'])}, "
                   f"applied as the latest row in force in place of the earlier {', '.join(older)}.")
    return " ".join(out)


_WHY = {"secondary limit missed": None, "scope not eligible": "is in a market that is not eligible",
        "scope not in this case": "is outside this request", "net value not positive": "returns no positive net value",
        "excluded by question": "is ruled out by the request", "scope held by question": "is in a market the request holds",
        "outside scopes the question names": "is outside the markets the request names",
        "no signed block price for a one-block question": "has no signed block price",
        "projected net value of the block not positive": "would not earn back its block price"}


def reason_sentence(req, plan, res, scopes):
    """One sentence on why the plan ranks as it does, built only from the row's own fields and the allocator's notes.
    Per-dollar and projected figures the row does not hold are stated in words, never as numbers."""
    E = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in plan["decision_metrics"]}
    notes = {tuple(n["pair"]): n for n in res["notes"]}
    unique_ads = len({k[0] for k in E}) == len(E)
    place = lambda sid: (scopes.get(sid) or {}).get("region") or (scopes.get(sid) or {}).get("country") or "its market"  # noqa: E731
    sids = {k[1] for k in E}
    shared = {place(x) for x in sids if sum(place(y) == place(x) for y in sids) > 1}  # two markets, one place name
    nm = lambda k: k[0] if unique_ads else (f"{k[0]} in {place(k[1])} ({k[1]})" if place(k[1]) in shared  # noqa: E731
                                            else f"{k[0]} in {place(k[1])}")
    caps = {"budget": "the budget", "scope cap": "the market's spending cap", "ad limit": "the ad's spending limit",
            "capacity": "the ad's remaining capacity"}
    metric = req["secondary_metric"].replace("_", " ")

    def why(k):
        r, e = notes[k]["reason"], E[k]
        if r == "secondary limit missed" and e["secondary"]["value"] is not None:
            return f"misses the {metric} limit at {e['secondary']['value']:.2f}%"
        if r.startswith("no room"):
            return f"has no room left under {caps.get(r[9:-1], r[9:-1])}"
        if r.startswith(("primary", "secondary")):
            return "has no settled result yet" if "pending" in r else "has no usable result"
        return _WHY.get(r) or r

    if not plan["allocations"]:
        if res.get("held") == "question-stated hold":
            return "Nothing is booked because the request asks to hold the budget."
        out = [k for k in E if k in notes][:4]
        return ("Nothing is booked: " + "; ".join(f"{nm(k)} {why(k)}" for k in out) + ".") if out else \
            "Nothing is booked: no ad has a result in an eligible market."
    a0 = plan["allocations"][0]
    w = (a0["ad_variant_id"], a0["scope"]["scope_id"])
    n0 = notes[w]
    bind = {"budget": "the budget", "scope cap": "the market's spending cap", "ad limit": "the ad's spending limit",
            "capacity": "the ad's remaining capacity", "indivisible block": "its signed block price"}.get(n0.get("binding"))
    tail = f"; its {_fmt_usd(a0['allocation_usd'])} booking is set by {bind}" if bind else ""
    order = res.get("ranked", [])
    above = [k for k in order[:order.index(w)] if not notes[k].get("allocated")] if w in order else []
    measure = {"cost_per_outcome": "cost per outcome", "net_value": "net value per dollar of past spend",
               "max_confirmed_outcomes": "confirmed outcomes per dollar of past spend"}[req["objective"]]
    if above and not (res.get("ask") or {}).get("measure") and w not in res.get("priority", []):
        k = above[0]
        return f"{nm(k)} ranks higher on {measure} but {why(k)}, so {nm(w)} is funded next{tail}."
    rivals = [k for k in order if k != w and k not in above]
    if not rivals:
        others = [k for k in E if k != w and k in notes]
        if not others:
            return f"{nm(w)} is the only ad with results in this request's markets{tail}."
        return f"{nm(w)} is the only fundable choice, since " + \
            "; ".join(f"{nm(k)} {why(k)}" for k in others[:3]) + f"{tail}."
    r = rivals[0]
    ew, er = E[w], E[r]
    ask = res.get("ask") or {}
    if ask.get("measure") == "projected_outcomes":
        head = (f"As the request asks, blocks are ranked by projected whole-block outcomes: {nm(w)}'s block projects "
                f"{'more' if notes[w].get('ask_value', 0) > notes[r].get('ask_value', 0) else 'at least as many'} "
                f"qualifying outcomes than {nm(r)}'s")
    elif ask.get("measure") == "projected_net":
        head = (f"As the request asks, blocks are ranked by projected net value: {nm(w)}'s block projects "
                f"{'more' if notes[w].get('ask_value', 0) > notes[r].get('ask_value', 0) else 'at least as much'} "
                f"net value than {nm(r)}'s")
    elif w in res.get("priority", []) and er["_"]["rank_key"] > ew["_"]["rank_key"]:
        head = f"{nm(w)} comes first because the request puts it first, ahead of {nm(r)}"
    else:
        tie = abs(ew["_"]["rank_key"] - er["_"]["rank_key"]) < 1e-12
        if req["objective"] == "cost_per_outcome":
            head = (f"Ranked by cost per outcome, {nm(w)} at {_fmt_usd(ew['primary']['value'])} "
                    f"{'ties' if tie else 'beats'} {nm(r)} at {_fmt_usd(er['primary']['value'])}")
        elif req["objective"] == "net_value":
            head = (f"Ranked by net value per dollar of past spend, {nm(w)} returns "
                    f"{'as much' if tie else 'more'} per dollar than {nm(r)} (net value "
                    f"{_fmt_usd(ew['primary']['value'])} on {_fmt_usd(ew['spend_usd'])} spend, against "
                    f"{_fmt_usd(er['primary']['value'])} on {_fmt_usd(er['spend_usd'])})")
        else:
            head = (f"Ranked by confirmed outcomes per dollar of past spend, {nm(w)} brings "
                    f"{'as many' if tie else 'more'} per dollar than {nm(r)} ({ew['qualifying_outcomes']} outcomes on "
                    f"{_fmt_usd(ew['spend_usd'])}, against {er['qualifying_outcomes']} on {_fmt_usd(er['spend_usd'])})")
        if tie:
            head += " and is listed first on the tie-break"
    return head + tail + "."


def test_sentence(plan):
    """One sentence on the proposed test from the row's own comparison fields: cost against the money left after the
    rollout, and result date against the date it is needed. Says what is not given; invents nothing."""
    t = next((c for c in plan["comparisons"] if c["status"] == "proposed"), None)
    if t is None:
        return ""
    arms = t.get("arms") or []
    head = f"The proposed test of {arms[0]} against {arms[1]}" if len(arms) >= 2 else "The proposed test"
    if "estimated_cost_usd" in t:
        cost, left = _fmt_usd(t["estimated_cost_usd"]), _fmt_usd(t["available_for_test_usd"])
        s = head + f" costs {cost} for both arms, " + (
            f"within the {left} left after the rollout" if t["fits_budget"] else
            f"{_fmt_usd(t['over_budget_by_usd'])} more than the {left} left after the rollout")
    else:
        s = head + " has no stated price, so it is not costed against the money left after the rollout"
    if "fits_deadline" in t:
        s += (f"; its result would be ready on {t['result_date']}, "
              + ("in time for" if t["fits_deadline"] else "after") + f" the {t['result_needed_by']} date")
    elif t.get("result_needed_by"):
        s += f"; the result is needed by {t['result_needed_by']}, but delivery time is not given"
    else:
        s += "; no date for the result is given"
    return s + "."
