"""Completed A/B comparisons touching a case's deliveries (DESIGN.md §3, §6.3)."""
from collections import defaultdict

from tools.db import in_clause, rows


def comparisons_for(delivery_ids, as_of):
    """Comparisons with at least one arm delivery in `delivery_ids`.

    A comparison is `completed` only if every one of its rows has reported_on <= as_of
    and every arm delivery ran by as_of. Arms may span several deliveries.
    """
    if not delivery_ids:
        return []
    q, vals = in_clause(delivery_ids)
    ids = [r["comparison_id"] for r in rows(
        f"SELECT DISTINCT comparison_id FROM ab_tests.ab_tests WHERE delivery_id IN ({q}) ORDER BY comparison_id", vals)]
    out = []
    for cid in ids:
        rs = rows("SELECT t.*, d.delivery_date, d.ad_id, d.scope_id FROM ab_tests.ab_tests t "
                  "LEFT JOIN delivery_report.delivery_report d USING (delivery_id) "
                  "WHERE comparison_id = ? ORDER BY arm_id, delivery_id", (cid,))
        arms = defaultdict(list)
        for r in rs:
            arms[r["arm_id"]].append(r)
        completed = all(r["reported_on"] <= as_of and r["delivery_date"] and r["delivery_date"] <= as_of for r in rs)
        out.append({
            "comparison_id": cid,
            "completed": completed,
            "reported_on": max(r["reported_on"] for r in rs),
            "arms": {arm: {
                "delivery_ids": [r["delivery_id"] for r in rs_],
                "ad_ids": sorted({r["ad_id"] for r in rs_}),
                "scope_ids": sorted({r["scope_id"] for r in rs_}),
                "assignment_method": rs_[0]["assignment_method"],
                "changed_element": rs_[0]["changed_element"],
                "held_fixed": rs_[0]["held_fixed"],
            } for arm, rs_ in sorted(arms.items())},
        })
    return out
