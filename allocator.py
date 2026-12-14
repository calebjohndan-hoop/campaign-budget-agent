"""Deterministic allocator and reconciler (DESIGN.md §5). The model never supplies an amount."""
import math

import fixedoptions
from oneblock import ask_of, block_usd, measure_value


def fundable(entry, scope, request):
    """(ok, reason). Eligibility is by scope_id + case_id + eligible flag, never by place name."""
    if scope is None or scope.get("case_id") != request["case_id"]:
        return False, "scope not in this case"
    if scope.get("eligible") != 1:
        return False, "scope not eligible"
    if entry["primary"]["status"] != "confirmed" or entry["_"]["rank_key"] is None:
        return False, f"primary {entry['primary']['status']}"
    if entry["secondary"]["status"] != "confirmed":
        return False, f"secondary {entry['secondary']['status']}"
    if entry["secondary"]["meets_limit"] is not True:
        return False, "secondary limit missed"
    if request["objective"] == "net_value" and entry["primary"]["value"] <= 0:
        return False, "net value not positive"
    return True, "fundable"


def _floor(x):
    return int(math.floor(x + 1e-9))


def _fixed(request, scopes, limits, notes):
    """Fixed booking options (fixedoptions.py, provisional rule A8): book the best valid combination as stated."""
    parsed = fixedoptions.parse(request, scopes)
    rows = fixedoptions.evaluate(request, parsed, scopes, limits)
    best = rows[0] if rows and rows[0]["broken"] is None else None
    amounts = {}
    for leg in (best or {}).get("legs", []):
        amounts[(leg["ad"], leg["scope"])] = amounts.get((leg["ad"], leg["scope"]), 0) + leg["usd"]
    allocations = [{"ad_variant_id": ad, "scope": {"scope_id": sid}, "allocation_usd": _floor(usd)}
                   for (ad, sid), usd in amounts.items()]
    for n in notes:
        if n["pair"] in amounts:
            n.update({"allocated": _floor(amounts[n["pair"]]), "binding": "fixed booking option"})
    total = sum(a["allocation_usd"] for a in allocations)
    assert total <= request["budget_usd"] + 1e-9, (request["case_id"], total)
    return {"allocations": allocations, "unallocated": round(request["budget_usd"] - total, 2), "notes": notes,
            "held": None if best else "no valid fixed booking option", "ask": None,
            "fixed": {"parsed": parsed, "rows": rows}, "ranked": list(amounts), "priority": []}


def allocate(request, entries, scopes, limits, directives=None):
    """Greedy fill by rank under the shared scope cap, ad limits, capacity, budget and holds.

    entries: decision-metric entries (metrics.pair_entry). scopes: {scope_id: row}.
    limits: tools.scopes.ad_limits output. directives: verified directives (may be None):
      hold_all (bool), hold_scopes (set), exclude (set of (ad, scope)), restrict_scopes (set or None),
      priority (list of (ad, scope)), hold_amount (float or None), indivisible ({(ad, scope): usd}).
    Returns allocations, unallocated, and per-pair notes for the rationale and trace."""
    d = directives or {}
    budget = request["budget_usd"]
    notes, ranked = [], []
    for e in entries:
        key = (e["ad_variant_id"], e["scope"]["scope_id"])
        ok, why = fundable(e, scopes.get(key[1]), request)
        if ok and key in d.get("exclude", set()):
            ok, why = False, "excluded by question"
        if ok and (key[1] in d.get("hold_scopes", set())):
            ok, why = False, "scope held by question"
        if ok and d.get("restrict_scopes") is not None and key[1] not in d["restrict_scopes"]:
            ok, why = False, "outside scopes the question names"
        notes.append({"pair": key, "fundable": ok, "reason": why})
        if ok:
            ranked.append(e)

    if d.get("hold_all"):
        return {"allocations": [], "unallocated": budget, "notes": notes, "held": "question-stated hold"}
    if fixedoptions.claims(request, scopes):
        return _fixed(request, scopes, limits, notes)
    if not ranked:
        return {"allocations": [], "unallocated": budget, "notes": notes, "held": "no fundable pair (abstain)"}

    ask = ask_of(request)
    blocks, measured = dict(d.get("indivisible", {})), {}
    if ask:  # one-block question: price every pair's block and score it by the measure the request names
        for e in list(ranked):
            key = (e["ad_variant_id"], e["scope"]["scope_id"])
            lim = limits.get((key[1], key[0]), {}).get("chosen")
            blocks[key], src = block_usd(request, ask, lim, d.get("indivisible", {}).get(key))
            measured[key] = measure_value(ask, e, blocks[key], request)
            note = next(n for n in notes if n["pair"] == key)
            note.update({"ask_measure": ask["measure"], "ask_value": measured[key], "block_usd": blocks[key],
                         "block_source": src})
            if blocks[key] is None:
                note.update({"fundable": False, "reason": "no signed block price for a one-block question"})
                ranked.remove(e)
            elif ask["measure"] == "projected_net" and measured[key] is not None and measured[key] <= 0:
                note.update({"fundable": False, "reason": "projected net value of the block not positive"})
                ranked.remove(e)
        if not ranked:
            return {"allocations": [], "unallocated": budget, "notes": notes, "held": "no fundable block (abstain)",
                    "ask": ask}
    # the request's own measure outranks any model priority; without one, verified priorities come first
    prio = {} if ask and ask["measure"] else {k: i for i, k in enumerate(d.get("priority", []))}
    ranked.sort(key=lambda e: (
        -(measured.get((e["ad_variant_id"], e["scope"]["scope_id"])) if measured.get(
            (e["ad_variant_id"], e["scope"]["scope_id"])) is not None else -math.inf),
        prio.get((e["ad_variant_id"], e["scope"]["scope_id"]), len(prio)),
        -e["_"]["rank_key"],
        -(e["qualifying_outcomes"] or 0),
        e["ad_variant_id"], e["scope"]["scope_id"]))

    spend_cap = budget if d.get("hold_amount") is None else min(budget, d["hold_amount"])
    left = spend_cap
    scope_left = {sid: (s["max_spend_usd"] if s["max_spend_usd"] is not None else math.inf)
                  for sid, s in scopes.items()}
    allocations = []
    for e in ranked:
        ad_id, sid = e["ad_variant_id"], e["scope"]["scope_id"]
        lim = limits.get((sid, ad_id), {}).get("chosen")
        ad_cap = lim["max_spend_usd"] if lim and lim["max_spend_usd"] is not None else math.inf
        cap_usd = math.inf
        if lim and lim["remaining_capacity"] is not None:
            cpo = e["spend_usd"] / e["qualifying_outcomes"] if e["qualifying_outcomes"] else None
            cap_usd = lim["remaining_capacity"] * cpo if cpo is not None else 0.0
        bounds = {"budget": left, "scope cap": scope_left[sid], "ad limit": ad_cap, "capacity": cap_usd}
        block = blocks.get((ad_id, sid))
        if block is not None:
            amount = _floor(block) if min(bounds.values()) + 1e-9 >= block else 0
            binding = "indivisible block" if amount else "indivisible block does not fit"
        else:
            amount = _floor(min(bounds.values()))
            binding = min(bounds, key=bounds.get)
        note = next(n for n in notes if n["pair"] == (ad_id, sid))
        note.update({"bounds": bounds, "binding": binding, "limit_id": lim["limit_id"] if lim else None})
        if amount <= 0:
            note["reason"] = f"no room ({binding})"
            continue
        allocations.append({"ad_variant_id": ad_id, "scope": {"scope_id": sid}, "allocation_usd": amount})
        note["allocated"] = amount
        left -= amount
        scope_left[sid] -= amount
        if left < 1 or ask:  # a one-block question books exactly one block
            break
    total = sum(a["allocation_usd"] for a in allocations)
    unallocated = round(budget - total, 2)
    assert unallocated >= -1e-9, (request["case_id"], budget, total)
    return {"allocations": allocations, "unallocated": unallocated, "notes": notes, "held": None, "ask": ask,
            "ranked": [(e["ad_variant_id"], e["scope"]["scope_id"]) for e in ranked], "priority": list(prio)}
