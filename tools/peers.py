"""Peer (competitor) ads and their delivery evidence, for benchmarks and creative ideas only."""
from tools.creatives import ads_for_campaign
from tools.db import in_clause, rows
from tools.delivery import funnel, latest_secondary


def peer_evidence(request):
    """Peer ads linked to the request's campaign, their visible deliveries in peer scopes, and
    comparability flags. Peers never enter the candidate set; they are benchmarks only when
    goal (same success event), audience and window are comparable (spec)."""
    as_of = request["as_of"]
    peers = ads_for_campaign(request["campaign_id"], source="peer")
    if not peers:
        return []
    q, vals = in_clause([p["ad_id"] for p in peers])
    dels = [d for d in rows(
        "SELECT d.*, s.country, s.region, s.audience, s.platform, s.channel, s.language, s.age_band "
        "FROM delivery_report.delivery_report d JOIN case_scopes.case_scopes s USING (scope_id) "
        f"WHERE s.case_id IS NULL AND d.ad_id IN ({q})", vals) if d["delivery_date"] <= as_of]
    ids = [d["delivery_id"] for d in dels]
    fun = funnel(ids, as_of) if ids else {}
    sec = latest_secondary(ids, request["secondary_metric"], as_of) if ids else {}
    out = []
    for p in peers:
        mine = [d for d in dels if d["ad_id"] == p["ad_id"]]
        for d in mine:
            events = {e: r for (did, e), r in fun.items() if did == d["delivery_id"]}
            out.append({
                "ad": p, "delivery": d, "events": events, "secondary": sec.get(d["delivery_id"]),
                "same_goal": request["success_event"] in events,
                "same_secondary_metric": d["delivery_id"] in sec,
            })
        if not mine:
            out.append({"ad": p, "delivery": None, "events": {}, "secondary": None,
                        "same_goal": False, "same_secondary_metric": False})
    return out
