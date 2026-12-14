"""Proposed-test cost and timing, from verified stated terms only (DESIGN.md §6.4)."""
import datetime as dt
import math


def _one(terms, role):
    vals = [t["value"] for t in terms if t["role"] == role]
    return vals[0] if vals else None


def test_feasibility(terms, request, unallocated, brief, arms=2):
    """Fields for a proposed comparison. Cost = every arm's price + every one-time fee, compared with the rollout
    leftover. Timing = start + delivery days + review days, compared with the date the result is needed. Where the
    request or limit records give no price or no such date, cost_note / timing_note say so and what is needed;
    nothing is invented. The brief's testing allowance is a caveat only, never a cap (A6, user decision)."""
    out, notes = {}, []
    n_arms = int(_one(terms, "arm_count") or max(arms or 2, 2))
    each, total = _one(terms, "arm_price_each"), _one(terms, "test_total_price")
    fees = sum(t["value"] for t in terms if t["role"] == "one_time_fee")
    if each is not None or total is not None:
        cost = (total if total is not None else each * n_arms) + fees
        out["estimated_cost_usd"] = round(cost, 2)
        out["available_for_test_usd"] = round(unallocated, 2)
        out["fits_budget"] = cost <= unallocated + 1e-9
        if not out["fits_budget"]:
            out["over_budget_by_usd"] = round(cost - unallocated, 2)
            if each is not None:
                out["affordable_per_arm_usd"] = round(max(unallocated - fees, 0) / n_arms, 2)
        else:
            out["room_after_test_usd"] = round(unallocated - cost, 2)
        allowance = brief.get("testing_allowance_usd")
        if allowance is not None:
            out["caveat"] = (f"Caveat: the brief notes a ${allowance:g} testing allowance across the campaign. It is "
                             f"not a cap here; the ${cost:g} test is compared with the ${unallocated:g} left after "
                             f"the rollout.")
    else:
        out["cost_note"] = ("Cost not given: the request and limit records state no test price. Needed: the media "
                            "price per arm and any one-time fee.")
    sample, daily = _one(terms, "sample_per_arm"), _one(terms, "daily_assignment_per_arm")
    available = _one(terms, "available_per_arm")
    if sample is not None and available is not None:
        out["sample_per_arm"] = int(sample)
        out["sample_feasible"] = available >= sample
    due = _one(terms, "result_needed_by")
    if due is not None:
        start = _one(terms, "test_start_date") or dt.date.fromisoformat(request["as_of"])
        delivery = _one(terms, "delivery_days")
        if delivery is None and sample is not None and daily:
            delivery = math.ceil(sample / daily)
        review = _one(terms, "review_days") or 0
        if delivery is not None:
            # The start date is day zero; add full delivery days, then full review days.
            result = start + dt.timedelta(days=int(delivery) + int(review))
            out.update({"test_start_date": start.isoformat(), "delivery_days": int(delivery),
                        "review_days": int(review), "result_date": result.isoformat(),
                        "result_needed_by": due.isoformat(), "fits_deadline": result <= due})
        else:
            notes.append("result date requested but delivery days could not be established from stated terms")
            out["result_needed_by"] = due.isoformat()
            out["timing_note"] = (f"The result is needed by {due.isoformat()}, but delivery time is not given. Needed: "
                                  f"delivery days, or the sample per arm and daily assignment per arm, plus review days.")
    else:
        out["timing_note"] = ("Timing not given: the request names no date for using the result. Needed: that date, "
                              "a start date, delivery days and review days.")
    return out, notes
