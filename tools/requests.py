"""Load and validate request rows (scored or sample)."""
import csv
import re

OBJECTIVES = {"cost_per_outcome", "net_value", "max_confirmed_outcomes"}
OPERATORS = {"<=", ">="}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMERIC = ("budget_usd", "secondary_limit_pct", "outcome_value_usd", "incentive_cost_usd")


def load_requests(path):
    with open(path, encoding="utf-8", newline="") as f:
        raw = list(csv.DictReader(f))
    out, seen = [], set()
    for r in raw:
        r = dict(r)
        for k in _NUMERIC:
            r[k] = float(r[k]) if (r.get(k) or "").strip() else None
        # Trust boundary: a malformed request must stop the run, not produce a silent plan.
        problems = []
        if r["case_id"] in seen:
            problems.append("duplicate case_id")
        if r["objective"] not in OBJECTIVES:
            problems.append(f"objective {r['objective']!r}")
        if r["secondary_operator"] not in OPERATORS:
            problems.append(f"operator {r['secondary_operator']!r}")
        if r["budget_usd"] is None or r["budget_usd"] < 0:
            problems.append("budget_usd")
        if r["secondary_limit_pct"] is None:
            problems.append("secondary_limit_pct")
        for k in ("as_of", "decision_deadline"):
            if not _DATE.match(r.get(k) or ""):
                problems.append(k)
        if problems:
            raise ValueError(f"{path.name} {r.get('case_id')}: bad {', '.join(problems)}")
        seen.add(r["case_id"])
        out.append(r)
    return out
