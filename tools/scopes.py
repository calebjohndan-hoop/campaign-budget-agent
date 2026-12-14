"""Client scopes for a case and the ad limits visible at as_of (DESIGN.md §3, §4.5)."""
from collections import defaultdict

from tools.db import rows


def client_scopes(case_id):
    """Scopes that belong to this case. Eligibility is by scope_id + case_id, never by place name."""
    return rows("SELECT * FROM case_scopes.case_scopes WHERE case_id = ? ORDER BY scope_id", (case_id,))


def ad_limits(case_id, as_of):
    """Per (scope_id, ad_id): the limit row in force at as_of, plus what was seen.

    Visible = reported_on <= as_of AND effective_on <= as_of.
    Rows reported by as_of but effective later are 'next release' rows: recorded, never applied.
    Provisional rule A1 picks among several visible rows.
    """
    all_rows = rows(
        "SELECT l.* FROM ad_limits.ad_limits l "
        "JOIN case_scopes.case_scopes s USING (scope_id) WHERE s.case_id = ?", (case_id,))
    groups = defaultdict(lambda: {"visible": [], "future": [], "hidden_after_as_of": 0})
    for r in all_rows:
        g = groups[(r["scope_id"], r["ad_id"])]
        if r["reported_on"] > as_of:
            g["hidden_after_as_of"] += 1
        elif r["effective_on"] > as_of:
            g["future"].append(r)
        else:
            g["visible"].append(r)
    out = {}
    for key, g in groups.items():
        vis = sorted(g["visible"], key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"]))
        chosen = vis[-1] if vis else None
        tags = []
        if len(vis) > 1:
            tags.append("A1")
            caps = {(r["max_spend_usd"], r["remaining_capacity"]) for r in vis}
            if len(caps) > 1 and chosen["max_spend_usd"] != min(r["max_spend_usd"] for r in vis):
                tags.append("A1_decisive")  # latest-wins and most-restrictive-wins disagree here
        out[key] = {"chosen": chosen, "visible": vis, "future": g["future"],
                    "hidden_after_as_of": g["hidden_after_as_of"], "tags": tags}
    return out
