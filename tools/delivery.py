"""Deliveries and their outcome / secondary snapshots, filtered at as_of (DESIGN.md §3)."""
from tools.db import in_clause, rows


def deliveries_for_case(case_id, as_of):
    """(visible, hidden_count): client deliveries in this case's scopes with delivery_date <= as_of."""
    allrows = rows(
        "SELECT d.* FROM delivery_report.delivery_report d "
        "JOIN case_scopes.case_scopes s USING (scope_id) WHERE s.case_id = ? ORDER BY d.delivery_id",
        (case_id,))
    visible = [d for d in allrows if d["delivery_date"] <= as_of]
    return visible, len(allrows) - len(visible)


def deliveries_by_id(delivery_ids, as_of):
    q, vals = in_clause(delivery_ids)
    return [d for d in rows(f"SELECT * FROM delivery_report.delivery_report WHERE delivery_id IN ({q})", vals)
            if d["delivery_date"] <= as_of]


def _latest(table, key, delivery_ids, name, as_of):
    """Latest snapshot per delivery with reported_on <= as_of. Snapshots are cumulative: never summed."""
    q, vals = in_clause(delivery_ids)
    best = {}
    for r in rows(f"SELECT * FROM {table}.{table} WHERE {key} = ? AND reported_on <= ? AND delivery_id IN ({q})",
                  (name, as_of, *vals)):
        cur = best.get(r["delivery_id"])
        if cur is None or r["reported_on"] > cur["reported_on"]:
            best[r["delivery_id"]] = r
    return best


def snapshot_status(value, settles_on, as_of):
    """confirmed / pending / unavailable for one snapshot (value = count or numerator)."""
    if value is not None:
        return "confirmed"
    if settles_on and settles_on > as_of:
        return "pending"
    return "unavailable"  # promised to settle by as_of but no settled snapshot is visible


def latest_outcomes(delivery_ids, event, as_of):
    return _latest("outcome_reports", "event", delivery_ids, event, as_of)


def latest_secondary(delivery_ids, metric, as_of):
    return _latest("secondary_reports", "metric", delivery_ids, metric, as_of)


def funnel(delivery_ids, as_of):
    """Latest snapshot per (delivery, event) for every event, for funnel context and question-driven rates."""
    q, vals = in_clause(delivery_ids)
    best = {}
    for r in rows(f"SELECT * FROM outcome_reports.outcome_reports WHERE reported_on <= ? AND delivery_id IN ({q})",
                  (as_of, *vals)):
        k = (r["delivery_id"], r["event"])
        if k not in best or r["reported_on"] > best[k]["reported_on"]:
            best[k] = r
    return best
