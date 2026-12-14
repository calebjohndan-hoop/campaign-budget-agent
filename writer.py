"""CSV writer (DESIGN.md §10): UTF-8, LF, compact single-line JSON, rounding only here."""
import csv
import json
import math

from config import OUTPUT_HEADER


def _round(x):
    if isinstance(x, float):
        if not math.isfinite(x):
            raise ValueError("non-finite number in output")
        return round(x, 2)
    return x


def clean(obj):
    """Drop private '_' keys and round floats to 2 decimals, recursively."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items() if k != "_"}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    return _round(obj)


def dumps(obj):
    return json.dumps(clean(obj), separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def money(x):
    x = round(float(x), 2)
    return str(int(x)) if x.is_integer() else f"{x:.2f}"


def row(plan):
    return [
        plan["case_id"],
        dumps(plan["allocations"]),
        money(plan["unallocated"]),
        dumps(plan["decision_metrics"]),
        dumps(plan["creative_recommendations"]),
        dumps(plan["comparisons"]),
        dumps(plan["evidence_refs"]),
        " ".join(plan["rationale"].split()),  # single line
    ]


def write_csv(path, plans):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(OUTPUT_HEADER)
        for p in plans:
            w.writerow(row(p))
