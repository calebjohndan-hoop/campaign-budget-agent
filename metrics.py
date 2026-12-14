"""Deterministic metric calculations (DESIGN.md §4). Full precision here; the writer rounds."""
from tools.delivery import latest_outcomes, latest_secondary, snapshot_status

_UNITS = {"cost_per_outcome": "USD", "net_value": "USD", "max_confirmed_outcomes": "count"}


def _combine(statuses):
    """Pool status over deliveries. Missing data dominates; then pending (provisional rule A3)."""
    if not statuses or "unavailable" in statuses:
        return "unavailable"
    if "pending" in statuses:
        return "pending"
    return "confirmed"


def pool(deliveries, request):
    """Pool spend, outcomes and the secondary metric over `deliveries` at request['as_of'].

    Used for (ad, scope) pairs and for A/B arms alike, so both report identical numbers."""
    as_of = request["as_of"]
    ids = [d["delivery_id"] for d in deliveries]
    oc = latest_outcomes(ids, request["success_event"], as_of) if ids else {}
    sc = latest_secondary(ids, request["secondary_metric"], as_of) if ids else {}
    o_stat, s_stat, tags, sources, settles = [], [], [], [], []
    outcomes = num = den = 0
    windows = set()
    for d in deliveries:
        o = oc.get(d["delivery_id"])
        st = "unavailable" if o is None else snapshot_status(o["count"], o["settles_on"], as_of)
        o_stat.append(st)
        if o is not None:
            sources.append(o["report_id"])
            if st == "confirmed":
                outcomes += o["count"]
            elif st == "pending":
                settles.append(("outcome", o["report_id"], o["settles_on"]))
        s = sc.get(d["delivery_id"])
        st = "unavailable" if s is None else snapshot_status(s["numerator"], s["settles_on"], as_of)
        s_stat.append(st)
        if s is not None:
            sources.append(s["report_id"])
            windows.add(s["window_days"])
            if st == "confirmed":
                num += s["numerator"]
                den += s["denominator"]
            elif st == "pending":
                settles.append(("secondary", s["report_id"], s["settles_on"]))
    if len(deliveries) > 1 and ({"pending", "confirmed"} <= set(o_stat) or {"pending", "confirmed"} <= set(s_stat)):
        tags.append("A3")
    o_pool, s_pool = _combine(o_stat), _combine(s_stat)
    if s_pool == "confirmed" and den == 0:
        s_pool = "unavailable"
    return {
        "delivery_ids": ids,
        "spend": sum(d["spend_usd"] for d in deliveries),
        "outcome_status": o_pool,
        "outcomes": outcomes if o_pool == "confirmed" else None,
        "secondary_status": s_pool,
        "numerator": num if s_pool == "confirmed" else None,
        "denominator": den if s_pool == "confirmed" else None,
        "rate_pct": 100.0 * num / den if s_pool == "confirmed" else None,
        "window_days": sorted(windows),
        "pending": settles,
        "sources": sources,
        "tags": tags,
    }


def meets_limit(rate, operator, limit):
    if rate is None:
        return None
    return rate <= limit if operator == "<=" else rate >= limit


def primary(request, p, unit_value=None):
    """(value, status, rank_key, tags). rank_key: higher is better, None when not rankable.

    unit_value: per-outcome value for net_value, from the request column or a verified stated term."""
    obj, tags = request["objective"], []
    if p["outcome_status"] != "confirmed":
        return None, p["outcome_status"], None, tags
    spend, n = p["spend"], p["outcomes"]
    if obj == "cost_per_outcome":
        if n == 0:
            return None, "unavailable", None, tags
        v = spend / n
        return v, "confirmed", -v, tags
    if obj == "max_confirmed_outcomes":
        return n, "confirmed", (n / spend if spend > 0 else None), tags
    # net_value
    if unit_value is None:
        return None, "unavailable", None, tags
    incentive = request.get("incentive_cost_usd")
    v = n * unit_value - spend
    if incentive:
        v -= incentive * n  # provisional rule A4: incentive is per qualifying outcome
        tags.append("A4")
    return v, "confirmed", (v / spend if spend > 0 else None), tags


def pair_entry(request, ad_id, scope_id, p, unit_value=None):
    """One decision_metrics_json entry plus private fields under '_' (dropped by the writer)."""
    value, status, rank, tags = primary(request, p, unit_value)
    rate = p["rate_pct"]
    return {
        "ad_variant_id": ad_id,
        "scope": {"scope_id": scope_id},
        "spend_usd": p["spend"],
        "qualifying_outcomes": p["outcomes"],
        "primary": {"name": request["objective"], "unit": _UNITS[request["objective"]],
                    "value": value, "status": status},
        "secondary": {"name": request["secondary_metric"], "unit": "percent", "value": rate,
                      "status": p["secondary_status"], "limit": request["secondary_limit_pct"],
                      "operator": request["secondary_operator"],
                      "meets_limit": meets_limit(rate, request["secondary_operator"], request["secondary_limit_pct"])},
        "_": {"rank_key": rank, "pool": p, "tags": p["tags"] + tags, "unit_value": unit_value},
    }


def tolerable_count(denominator, operator, limit_pct):
    """Largest numerator that still meets a '<=' limit (or smallest for '>='), from the raw denominator."""
    import math
    if denominator is None:
        return None
    exact = limit_pct * denominator / 100.0
    return math.floor(exact + 1e-9) if operator == "<=" else math.ceil(exact - 1e-9)
