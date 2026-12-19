"""Whole-file gate for output.csv (DESIGN.md §10, dataset/output_json.md).

It only reports. It never rewrites a row: the output must come straight from the run, never post-processed.
Usage:  python validate_output.py [--output PATH] [--requests PATH]
Exit code 0 = valid, 1 = invalid (errors printed).
"""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import OUTPUT_CSV, OUTPUT_HEADER, SCORED_REQUESTS  # noqa: E402
from tools.requests import load_requests  # noqa: E402
from tools.scopes import ad_limits, client_scopes  # noqa: E402

STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
JSON_COLS = [c for c in OUTPUT_HEADER if c.endswith("_json")]
TOL = 0.005


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _scope_id(o):
    s = o.get("scope")
    return s.get("scope_id") if isinstance(s, dict) else None


def _metric(m, where, secondary, err):
    if not isinstance(m, dict):
        return err(f"{where} is not an object")
    for k in ("name", "value", "unit", "status"):
        if k not in m:
            err(f"{where} missing '{k}'")
    if m.get("status") not in STATUSES:
        err(f"{where}.status {m.get('status')!r} not in {sorted(STATUSES)}")
    if m.get("value") is not None and not _is_num(m.get("value")):
        err(f"{where}.value must be a number or null")
    if m.get("status") in ("pending", "unavailable") and m.get("value") is not None:
        err(f"{where}: {m['status']} value must be null")
    if secondary:
        for k in ("operator", "limit", "meets_limit"):
            if k not in m:
                err(f"{where} missing '{k}'")
        if m.get("operator") not in ("<=", ">="):
            err(f"{where}.operator {m.get('operator')!r}")
        if m.get("meets_limit") not in (True, False, None):
            err(f"{where}.meets_limit must be true/false/null")
        if m.get("status") != "confirmed" and m.get("meets_limit") is not None:
            err(f"{where}: meets_limit must be null unless confirmed")


def _check_items(col, items, err):
    for i, o in enumerate(items):
        w = f"{col}[{i}]"
        if col == "allocations_json":
            if not isinstance(o.get("ad_variant_id"), str) or not _scope_id(o):
                err(f"{w} needs ad_variant_id and scope.scope_id")
            if not _is_num(o.get("allocation_usd")) or o["allocation_usd"] <= 0:
                err(f"{w}.allocation_usd must be a positive number")
        elif col == "decision_metrics_json":
            if not isinstance(o.get("ad_variant_id"), str) or not _scope_id(o):
                err(f"{w} needs ad_variant_id and scope.scope_id")
            _metric(o.get("primary"), f"{w}.primary", False, err)
            _metric(o.get("secondary"), f"{w}.secondary", True, err)
        elif col == "creative_recommendations_json":
            if "ad_variant_id" not in o or not (o["ad_variant_id"] is None or isinstance(o["ad_variant_id"], str)):
                err(f"{w}.ad_variant_id must be a string or null")
            for k in ("element", "proposed_change"):
                if not isinstance(o.get(k), str) or not o[k].strip():
                    err(f"{w}.{k} must be a non-empty string")
        elif col == "comparisons_json":
            st = o.get("status")
            if st not in ("analyzed", "proposed"):
                err(f"{w}.status must be analyzed or proposed")
            for k in ("arms", "varied", "held_fixed"):
                v = o.get(k)
                if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
                    err(f"{w}.{k} must be a list of strings")
            if st == "analyzed" and (not isinstance(o.get("comparison_id"), str) or not o.get("finding")):
                err(f"{w}: analyzed needs comparison_id and finding")
            if st == "proposed" and (o.get("comparison_id") is not None or not o.get("decision_rule")):
                err(f"{w}: proposed needs comparison_id null and decision_rule")
            for k in ("estimated_cost_usd", "available_for_test_usd"):
                if k in o and not _is_num(o[k]):
                    err(f"{w}.{k} must be a number")
            for k in ("fits_budget", "fits_deadline"):
                if k in o and not isinstance(o[k], bool):
                    err(f"{w}.{k} must be a boolean")
        elif col == "evidence_refs_json":
            if not isinstance(o.get("source_id"), str) or not isinstance(o.get("detail"), str):
                err(f"{w} needs string source_id and detail")


def validate(output_path, requests_path, ignore_eol=False):
    """List of contract errors in an output CSV against its requests file; empty means valid.

    Checks encoding, LF line endings (unless ignore_eol), header, case ids and order, each JSON column's shape,
    and that allocations stay within the budget, eligible scopes, scope caps and ad limits."""
    errors = []
    raw = Path(output_path).read_bytes()
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return [f"file is not UTF-8: {e}"]
    # ignore_eol is only for reference files whose CRLF comes from git core.autocrlf on checkout.
    if b"\r\n" in raw and not ignore_eol:
        errors.append("file uses CRLF line endings; LF required")
    with open(output_path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        records = list(reader)
    if header != OUTPUT_HEADER:
        return errors + [f"header mismatch: got {header}"]

    reqs = load_requests(Path(requests_path))
    got_ids = [r[0] if r else None for r in records]
    want_ids = [r["case_id"] for r in reqs]
    missing = sorted(set(want_ids) - set(got_ids))
    extra = sorted({i for i in got_ids if i not in set(want_ids)})
    dups = sorted({i for i in got_ids if got_ids.count(i) > 1})
    if missing:
        errors.append(f"missing case_ids ({len(missing)}): {missing[:10]}")
    if extra:
        errors.append(f"unknown case_ids: {extra[:10]}")
    if dups:
        errors.append(f"duplicate case_ids: {dups[:10]}")
    if not (missing or extra or dups) and got_ids != want_ids:
        errors.append("rows are not in the input order")

    req_by_id = {r["case_id"]: r for r in reqs}
    for n, rec in enumerate(records, start=2):
        cid = rec[0] if rec else f"line{n}"

        def err(msg, cid=cid):
            errors.append(f"{cid}: {msg}")

        if len(rec) != len(OUTPUT_HEADER):
            err(f"has {len(rec)} fields, expected {len(OUTPUT_HEADER)}")
            continue
        row = dict(zip(OUTPUT_HEADER, rec, strict=True))
        cells = {}
        for col in JSON_COLS:
            text = row[col]
            if "\n" in text or "\r" in text:
                err(f"{col} is not single-line JSON")
            try:
                v = json.loads(text)
            except json.JSONDecodeError as e:
                err(f"{col} is not JSON: {e}")
                continue
            if not isinstance(v, list) or not all(isinstance(o, dict) for o in v):
                err(f"{col} must be a JSON array of objects")
                continue
            cells[col] = v
            _check_items(col, v, err)
        if not row["rationale"].strip():
            err("rationale is empty")
        try:
            unalloc = float(row["unallocated_budget_usd"])
        except ValueError:
            err(f"unallocated_budget_usd {row['unallocated_budget_usd']!r} is not a number")
            continue
        req = req_by_id.get(cid)
        allocs = cells.get("allocations_json")
        if req is None or allocs is None:
            continue

        # Money: reconcile to the budget, respect the shared scope cap and the ad limit at as_of.
        total = sum(a.get("allocation_usd", 0) for a in allocs if _is_num(a.get("allocation_usd")))
        if unalloc < -TOL:
            err(f"unallocated_budget_usd {unalloc} is negative")
        if total > req["budget_usd"] + TOL:
            err(f"allocations {total} exceed budget {req['budget_usd']}")
        if abs(total + unalloc - req["budget_usd"]) > TOL:
            err(f"allocations {total} + unallocated {unalloc} != budget {req['budget_usd']}")
        scopes = {s["scope_id"]: s for s in client_scopes(cid)}
        limits = ad_limits(cid, req["as_of"])
        per_scope = defaultdict(float)
        for a in allocs:
            sid, amt = _scope_id(a), a.get("allocation_usd")
            if not _is_num(amt):
                continue
            s = scopes.get(sid)
            if s is None:
                err(f"allocation scope {sid} does not belong to this case")
                continue
            if s["eligible"] != 1:
                err(f"allocation in ineligible scope {sid}")
            per_scope[sid] += amt
            lim = limits.get((sid, a.get("ad_variant_id")), {}).get("chosen")
            if lim and lim["max_spend_usd"] is not None and amt > lim["max_spend_usd"] + TOL:
                err(f"{a.get('ad_variant_id')} in {sid}: {amt} exceeds ad limit {lim['limit_id']} "
                    f"({lim['max_spend_usd']})")
        for sid, amt in per_scope.items():
            cap = scopes[sid]["max_spend_usd"]
            if cap is not None and amt > cap + TOL:
                err(f"scope {sid}: allocations {amt} exceed shared scope cap {cap}")
    return errors


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(OUTPUT_CSV))
    ap.add_argument("--requests", default=str(SCORED_REQUESTS))
    ap.add_argument("--ignore-eol", action="store_true", help="reference files only: skip the LF check")
    a = ap.parse_args(argv)
    errors = validate(a.output, a.requests, a.ignore_eol)
    if errors:
        print(f"INVALID: {len(errors)} error(s) in {a.output}")
        for e in errors[:50]:
            print("  -", e)
        return 1
    print(f"VALID: {a.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
