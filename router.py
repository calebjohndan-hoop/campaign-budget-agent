"""Decide how much model work a request needs (tokens are the binding constraint, DESIGN.md §6.6).

  deterministic  no model call: code plan + code-written rationale
  rationale      no investigation: code plan + one short rationale call that answers the question
  investigate    full model path: evidence selection, directives/quotes, creative or test work, rationale

The router only reads the request text and code-side facts. It can only send a case *up* to more model
work, never change a number; a wrong "deterministic" costs answer quality, not correctness of allocations.
"""
import re

import fixedoptions

# Creative work or a test the request asks the agent to design or read out.
TEST = re.compile(r"(?<!stress-)\btest(s|ing)?\b(?!\s+drives?)(?<!passes the tests)|experiment|a/b|\barms?\b|each arm|per arm|split test", re.I)
CREATIVE = re.compile(r"\b(rewrite|redesign|re-?edit|edit(s|ed)?|new creative|creative brief|borrow|angle|framing|"
                      r"opening|playbacks?|segments?|frames?|thumbnail|headline|caption|on-screen|first seconds|"
                      r"cta clicks|wording|copy line|visual)\b", re.I)
PAST_TEST = re.compile(r"caused|lift|comparison|test|arm|winner", re.I)
PRICED = re.compile(r"\$\s?\d[^.]{0,60}\b(arm|fee|setup|once|quote|slot|reserve|experiment)\b", re.I)
EXPLAIN = re.compile(r"explain|why|whether|check|compare|show|tell|identify|find|which|recover|rebuild|"
                     r"justify|confirm|decide|how close|what blocks|count|how many", re.I)
_TERMS = re.compile(r"no partial|partial placement|indivisible|per arm|each arm|\bfee\b|\bonce\b", re.I)  # cap-only "$N" and "supersedes" are handled by code (A1)


def route(b):
    """(tier, reasons) for one gathered request `b` (tools.bundle.gather).

    tier is "deterministic", "rationale" or "investigate"; reasons are short strings saying why.
    Reads only the request text and code-side facts, never a model."""
    req = b["request"]
    q = req["question"]
    reasons = []
    if fixedoptions.claims(req, b["scopes"]):  # the options are fully stated: code books and explains them
        return "deterministic", ["fixed booking options: code enumerates and explains them"]
    if req["objective"] == "net_value" and req["outcome_value_usd"] is None:
        reasons.append("unit value only in text")
    for name, rx in (("test", TEST), ("creative work", CREATIVE), ("priced item", PRICED)):
        if m := rx.search(q):
            reasons.append(f"{name}: '{m.group(0).strip()}'")
    if any(c["completed"] for c in b["comparisons"]) and (m := PAST_TEST.search(q)):
        reasons.append(f"completed A/B on these deliveries and request mentions '{m.group(0)}'")
    for v in b["limits"].values():
        hit = next((r for r in v["visible"] + v["future"] if _TERMS.search(r["reason"] or "")), None)
        if hit:
            reasons.append(f"{hit['limit_id']} reason states terms")
            break
    if reasons:
        return "investigate", reasons
    if EXPLAIN.search(q):
        return "rationale", ["request asks for an explanation"]
    return "deterministic", ["plain allocation request"]


def priority(tier, reasons):
    """Where a model call earns the most (lower runs first): creative, test or comparison work; net_value cases
    whose unit value is only in text; other investigated cases (terms stated in limit reasons); rationale-only
    cases; plain allocations (no model call at all)."""
    if tier == "investigate" and any(r.startswith(("test", "creative work", "completed A/B", "priced item")) for r in reasons):
        return 0
    if "unit value only in text" in reasons:
        return 1
    return {"investigate": 2, "rationale": 3}.get(tier, 4)
