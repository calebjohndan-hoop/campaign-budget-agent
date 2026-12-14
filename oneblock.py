"""One-block questions: the request text names the ranking measure, and code ranks by it.

A request is a one-block question when it limits the booking to a single block or to one of several either-or
reservations. Its measure comes from the request's own projection sentence (matched by short fragments):
  projected_outcomes: a sentence naming the quoted budget and qualifying outcomes
                      -> floor(block x outcomes / spend)
  projected_net:      a sentence naming the reservation price
                      -> floor(block x outcomes / spend) x (unit value - per-order incentive) - block
No projection sentence: measure None, and the allocator keeps its per-dollar ranking.
Block prices: a verified model term, else the one "Signed indivisible booking ...: $X total" sentence in the pair's
ad-limit record in force, else (full-budget alternatives only) the budget.
"""
import math
import re

_ONE = re.compile(r"[^.?]*\b(?:one complete block|use at most one\b|full-budget alternatives)[^.?]*[.?]",
                  re.I)
_MEASURES = (("projected_outcomes", re.compile(r"[^.?]*quoted budget\b[^.?]*\bqualifying outcomes[^.?]*[.?]",
                                               re.I)),
             ("projected_net", re.compile(r"[^.?]*reservation price[^.?]*[.?]", re.I)))
_SIGNED_BLOCK = re.compile(r"signed indivisible booking[^$]*\$\s?(\d[\d,]*(?:\.\d+)?) total", re.I)


def ask_of(request):
    """None, or {"one_block": quote, "measure": name or None, "measure_quote": quote or None}."""
    q = request.get("question") or ""
    one = _ONE.search(q)
    if not one:
        return None
    for name, rx in _MEASURES:
        m = rx.search(q)
        if m:
            return {"one_block": one.group(0).strip(), "measure": name, "measure_quote": m.group(0).strip()}
    return {"one_block": one.group(0).strip(), "measure": None, "measure_quote": None}


def block_usd(request, ask, lim, verified=None):
    """(amount, source) of the pair's signed block, or (None, None)."""
    if verified is not None:
        return float(verified), "verified term"
    hits = _SIGNED_BLOCK.findall((lim or {}).get("reason") or "")
    if len(hits) == 1:
        return float(hits[0].replace(",", "")), lim["limit_id"]
    if ask and "full-budget alternatives" in ask["one_block"].lower():
        return float(request["budget_usd"]), "full-budget alternative"
    return None, None


def measure_value(ask, entry, block, request):
    """The request's measure for one pair booked as this block; None when it cannot be computed."""
    out, spend = entry.get("qualifying_outcomes"), entry.get("spend_usd")
    if not ask or not ask["measure"] or block is None or not out or not spend:
        return None
    n = math.floor(block * out / spend + 1e-9)
    if ask["measure"] == "projected_outcomes":
        return n
    uv = entry["_"].get("unit_value")
    if uv is None:
        return None
    return round(n * (uv - (request.get("incentive_cost_usd") or 0)) - block, 2)
