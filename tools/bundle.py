"""Gather every piece of evidence for one request, already cut at as_of (DESIGN.md §3, §4)."""
from metrics import pair_entry, pool
from tools.abtests import comparisons_for
from tools.briefs import brief
from tools.creatives import ads_for_campaign, video_segments
from tools.delivery import deliveries_by_id, deliveries_for_case
from tools.peers import peer_evidence
from tools.scopes import ad_limits, client_scopes


def gather(request, unit_values=None):
    """unit_values: {ad_id: usd} verified stated terms for net_value (step 3); the column wins if set."""
    as_of, case_id = request["as_of"], request["case_id"]
    scopes = {s["scope_id"]: s for s in client_scopes(case_id)}
    ads = {a["ad_id"]: a for a in ads_for_campaign(request["campaign_id"])}
    limits = ad_limits(case_id, as_of)
    visible, hidden = deliveries_for_case(case_id, as_of)

    pairs, foreign = {}, []
    for d in visible:
        if d["ad_id"] not in ads:  # not a client ad of this campaign: never a candidate
            foreign.append(d["delivery_id"])
            continue
        pairs.setdefault((d["ad_id"], d["scope_id"]), []).append(d)

    entries, ineligible = [], []
    for (ad_id, sid), dels in sorted(pairs.items()):
        uv = request["outcome_value_usd"]
        if uv is None and unit_values:
            uv = unit_values.get(ad_id)
        e = pair_entry(request, ad_id, sid, pool(dels, request), uv)
        # decision_metrics_json lists eligible-scope pairs only, as every sample does (DESIGN.md §4.1).
        (entries if scopes[sid]["eligible"] == 1 else ineligible).append(e)

    comps = comparisons_for([d["delivery_id"] for d in visible], as_of)
    for c in comps:
        for arm in c["arms"].values():
            arm["pool"] = pool(deliveries_by_id(arm["delivery_ids"], as_of), request)

    # A limit row only matters for a pair that could be funded: visible deliveries in an eligible scope.
    limit_tags = {t for e in entries
                  for t in limits.get((e["scope"]["scope_id"], e["ad_variant_id"]), {}).get("tags", [])}
    tags = {t for e in entries for t in e["_"]["tags"]} | limit_tags
    import fixedoptions
    from oneblock import ask_of
    if fixedoptions.claims(request, scopes):
        tags.add("A8")
    elif ask_of(request):
        tags.add("A7")
    tags = sorted(tags)
    return {
        "request": request,
        "brief": brief(request["campaign_id"]),
        "scopes": scopes,
        "ads": ads,
        "limits": limits,
        "deliveries": visible,
        "hidden_deliveries_after_as_of": hidden,
        "foreign_deliveries": foreign,
        "entries": entries,
        "ineligible_entries": ineligible,
        "comparisons": comps,
        "segments": video_segments([d["delivery_id"] for d in visible], as_of),
        "peers": peer_evidence(request),
        "provisional_tags": tags,
    }
