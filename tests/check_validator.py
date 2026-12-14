"""The validator must pass the worked sample and fail every broken copy of it.

Run:  python tests/check_validator.py
Uses the git-tracked sample (LF) so the result does not depend on core.autocrlf.
"""
import csv
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from config import OUTPUT_HEADER, SAMPLE_OUTPUT, SAMPLE_REQUESTS  # noqa: E402
from validate_output import validate  # noqa: E402

csv.field_size_limit(10**9)
blob = SAMPLE_OUTPUT.read_text(encoding="utf-8")
rows = list(csv.DictReader(io.StringIO(blob)))
tmp = Path(tempfile.mkdtemp())


_n = [0]


def write(rows_, header=OUTPUT_HEADER, eol="\n"):
    _n[0] += 1
    p = tmp / f"candidate_{_n[0]}.csv"  # one file per case: cases are built before they are checked
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator=eol)
        w.writerow(header)
        for r in rows_:
            w.writerow([r[h] for h in OUTPUT_HEADER])
    return p


def mutate(case_id, **cols):
    out = [dict(r) for r in rows]
    for r in out:
        if r["case_id"] == case_id:
            r.update(cols)
    return out


def allocs(*items):
    return json.dumps([{"ad_variant_id": a, "scope": {"scope_id": s}, "allocation_usd": v} for a, s, v in items],
                      separators=(",", ":"))


# case_01: budget 180, scope_110 cap 70, scope_29 cap 110, ad-limit_01 caps ad_12 in scope_110 at 55.
cases = {
    "clean copy passes": (write(rows), None),
    "wrong header": (write(rows, header=OUTPUT_HEADER[:-1] + ["reason"]), "header mismatch"),
    "JSON cell is an object, not an array": (write(mutate("case_01", comparisons_json='{"status":"analyzed"}')),
                                             "array of objects"),
    "JSON array holds a non-object": (write(mutate("case_01", evidence_refs_json='["case_01"]')), "array of objects"),
    "missing case": (write(rows[1:]), "missing case_ids"),
    "allocations exceed budget": (write(mutate("case_01", allocations_json=allocs(
        ("ad_12", "scope_110", 55), ("ad_13", "scope_29", 110), ("ad_13", "scope_110", 15), ("ad_12", "scope_29", 5)),
        unallocated_budget_usd="-5")), "exceed budget"),
    "shared scope cap exceeded": (write(mutate("case_01", allocations_json=allocs(
        ("ad_12", "scope_110", 55), ("ad_13", "scope_110", 16), ("ad_13", "scope_29", 100)),
        unallocated_budget_usd="9")), "shared scope cap"),
    "ad limit exceeded": (write(mutate("case_01", allocations_json=allocs(
        ("ad_12", "scope_110", 60), ("ad_13", "scope_29", 110)), unallocated_budget_usd="10")), "exceeds ad limit"),
    "budget does not reconcile": (write(mutate("case_01", unallocated_budget_usd="16")), "!= budget"),
    "CRLF line endings": (write(rows, eol="\r\n"), "CRLF"),
    "pending metric with a value": (write(mutate("case_01", decision_metrics_json=rows[0]["decision_metrics_json"]
                                                 .replace('"value":6.0,"unit":"USD","status":"confirmed"',
                                                          '"value":6.0,"unit":"USD","status":"pending"', 1))), "value must be null"),
}

bad = 0
for name, (path, expect) in cases.items():
    errs = validate(path, SAMPLE_REQUESTS)
    ok = (not errs) if expect is None else any(expect in e for e in errs)
    shown = next((e for e in errs if expect and expect in e), errs[0] if errs else "")
    bad += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {'valid' if not errs else shown[:110]}")
print("PASS" if not bad else f"FAIL: {bad} case(s)")
sys.exit(1 if bad else 0)
