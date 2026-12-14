"""Request-wording gate: catch booking or structure wording that no parser claimed.

Every request has a valid-looking code-only plan underneath, and the validator checks shape and budget, not whether
the rule behind the dollars was right. So a request type the code does not recognise would fall back silently to the
per-dollar greedy plan. This gate lists every request whose question uses booking-structure wording that neither
oneblock.ask_of nor fixedoptions.claims recognised. main.run prints the list; the evaluator reports each as D7 WARN.
A listed request needs a human read: either it is not a booking rule (say so in the review) or it needs a parser.
"""
import re

import fixedoptions
from oneblock import ask_of

PHRASES = re.compile(r"at most once|at most one\b|cannot be prorated|fixed booking|indivisible|whole block|"
                     r"complete block|\bbundle|each option|no partial|full-budget alternative|all-or-nothing", re.I)


def phrases(request):
    return sorted({m.group(0).lower() for m in PHRASES.finditer(request.get("question") or "")})


def claimed_by(request, scopes):
    """Name of the parser that handles this request's booking structure, or None."""
    if fixedoptions.claims(request, scopes):
        return "fixedoptions"
    if ask_of(request) is not None:
        return "oneblock"
    return None


def unclaimed(request, scopes):
    """The booking phrases in a request no parser claimed ([] when none or when a parser claimed it)."""
    hits = phrases(request)
    return hits if hits and claimed_by(request, scopes) is None else []
