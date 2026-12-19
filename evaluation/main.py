"""Evaluator: one verdict per case, from evidence retrieval to the final decision.

  python evaluation/main.py --run <run_name> [--requests scored|sample|PATH] [--csv PATH] [--out PATH]

Checks are recomputed from the raw SQLite tables with the evaluator's own queries, not with the agent's data
layer, so a bug in the agent's pooling or cutoff logic shows up here instead of being repeated.

  Evidence   E1 every cited id exists and belongs to this case (its scopes, its campaign's ads, peer rows)
             E2 every cited record was visible at as_of
             E3 funded pairs cite their deliveries, scope and the ad limit in force
  Reasoning  R1 decision metrics match an independent recompute (spend, outcomes, primary, secondary, statuses)
             R2 creative claims cite evidence that says what they claim (segment window, verbatim copy, seen visual)
             R3 completed-test findings carry the recomputed arm numbers; element credit only when one element changed
             R4 proposed tests: two or more arms, what varies and what stays fixed, a rule naming the secondary limit,
                cost = arms x stated price + fees against the money left after rollout, timing when a date is asked
             R5 rationale uses only numbers present in the row or request, and names budget and limit
  Decision   D1 budget reconciles; D2 funded scopes are this case's and eligible; D3 shared scope caps;
             D4 ad limit in force at as_of; D5 funded pairs have a confirmed secondary that meets the limit;
             D6 no better-ranked fundable pair was left with room while money stayed unallocated
             D7 one-block questions book one whole block; fixed booking options are booked whole; booking wording
                that no parser claimed (gate.unclaimed) is flagged for a human read
             D8 for net_value, one-block and fixed-option requests the dollars are recomputed from the raw tables
                with the evaluator's own SQL, limit-row choice, option parser and greedy fill (no allocator, no
                tools.scopes.ad_limits, no limit_in_force, no narrative.bad_numbers)

Not independent: R5 uses the agent's narrative.bad_numbers; D4 and D6 use limit_in_force, which applies the same
latest-row rule (A1) as the agent; unit values quoted from text come from the trace (each quote is re-verified).

Verdict: FAIL if any hard check fails, WARN if only soft checks flag, PASS otherwise.
"""
import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
sys.stdout.reconfigure(encoding="utf-8")
from config import CACHE_DIR, RUNS_DIR, PROVISIONAL_RULES, SAMPLE_OUTPUT, SAMPLE_REQUESTS, SCORED_REQUESTS, TRACE_DIR  # noqa: E402
import gate  # noqa: E402
from narrative import bad_numbers, collect  # noqa: E402
from quotes import norm  # noqa: E402
from tools.db import in_clause, rows  # noqa: E402
from tools.requests import load_requests  # noqa: E402

csv.field_size_limit(10**9)
EPS = 0.011


class Case:
    def __init__(self, req, row, trace, sample):
        self.req, self.row, self.trace, self.sample = req, row, trace or {}, sample
        self.fail, self.warn, self.notes, self.tags = [], [], [], set()
        self.funded_pairs, self.thin = 0, []

    def hard(self, code, msg):
        self.fail.append(f"{code}: {msg}")

    def soft(self, code, msg):
        self.warn.append(f"{code}: {msg}")


# ----------------------------------------------------------------------------- raw lookups (evaluator's own SQL)
def one(sql, params):
    r = rows(sql, params)
    return r[0] if r else None


def scope_row(scope_id):
    return one("SELECT * FROM case_scopes.case_scopes WHERE scope_id = ?", (scope_id,))


def delivery_row(delivery_id):
    return one("SELECT d.*, s.case_id AS scope_case FROM delivery_report.delivery_report d "
               "LEFT JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id WHERE d.delivery_id = ?", (delivery_id,))


def ad_row(ad_id):
    return one("SELECT * FROM ads.ads WHERE ad_id = ?", (ad_id,))


def limit_in_force(scope_id, ad_id, as_of):
    lim = rows("SELECT * FROM ad_limits.ad_limits WHERE scope_id = ? AND ad_id = ? AND reported_on <= ? "
               "AND effective_on <= ? ORDER BY effective_on DESC, reported_on DESC", (scope_id, ad_id, as_of, as_of))
    return (lim[0] if lim else None), len(lim)


def latest(table, key_col, delivery_ids, key, as_of):
    q, vals = in_clause(delivery_ids)
    out = {}
    for r in rows(f"SELECT * FROM {table}.{table} WHERE {key_col} = ? AND reported_on <= ? AND delivery_id IN ({q})",
                  (key, as_of, *vals)):
        if r["delivery_id"] not in out or r["reported_on"] > out[r["delivery_id"]]["reported_on"]:
            out[r["delivery_id"]] = r
    return out


def snap(value, settles_on, as_of):
    if value is not None:
        return "confirmed"
    return "pending" if settles_on and settles_on > as_of else "unavailable"


def combine(states):
    if not states or "unavailable" in states:
        return "unavailable"
    return "pending" if "pending" in states else "confirmed"


def recompute_pool(delivery_ids, req):
    as_of = req["as_of"]
    oc = latest("outcome_reports", "event", delivery_ids, req["success_event"], as_of)
    sc = latest("secondary_reports", "metric", delivery_ids, req["secondary_metric"], as_of)
    spend = outcomes = num = den = 0
    o_st, s_st = [], []
    for did in delivery_ids:
        d = delivery_row(did)
        spend += d["spend_usd"] or 0
        o = oc.get(did)
        o_st.append("unavailable" if o is None else snap(o["count"], o["settles_on"], as_of))
        if o_st[-1] == "confirmed":
            outcomes += o["count"]
        s = sc.get(did)
        s_st.append("unavailable" if s is None else snap(s["numerator"], s["settles_on"], as_of))
        if s_st[-1] == "confirmed":
            num += s["numerator"]
            den += s["denominator"]
    s_pool = combine(s_st)
    if s_pool == "confirmed" and den == 0:
        s_pool = "unavailable"
    return {"spend": spend, "outcomes": outcomes, "o_status": combine(o_st), "num": num, "den": den,
            "s_status": s_pool, "rate": 100 * num / den if den else None}


def wilson(num, den, z=1.96):
    """95% Wilson score interval for num/den, in percent. Small samples get wide intervals."""
    p, n = num / den, den
    mid, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return 100 * max(0.0, mid - half), 100 * min(1.0, mid + half)


def thin_margin(p, req):
    """(lo, hi) when the pair meets the limit on its point rate but its 95% interval crosses the limit, else None."""
    if not p.get("den"):
        return None
    lo, hi = wilson(p["num"], p["den"])
    lim = req["secondary_limit_pct"]
    crosses = hi > lim if req["secondary_operator"] == "<=" else lo < lim
    return (lo, hi) if crosses else None


def meets(rate, req):
    return rate <= req["secondary_limit_pct"] + 1e-9 if req["secondary_operator"] == "<=" \
        else rate >= req["secondary_limit_pct"] - 1e-9


def primary_value(p, req, unit_value):
    if p["o_status"] != "confirmed":
        return None
    if req["objective"] == "cost_per_outcome":
        return p["spend"] / p["outcomes"] if p["outcomes"] else None
    if req["objective"] == "max_confirmed_outcomes":
        return p["outcomes"]
    if unit_value is None:
        return None
    return p["outcomes"] * unit_value - p["spend"] - (req["incentive_cost_usd"] or 0) * p["outcomes"]


def rank(p, req, unit_value):
    v = primary_value(p, req, unit_value)
    if v is None or not p["spend"]:
        return None
    return -v if req["objective"] == "cost_per_outcome" else v / p["spend"]


# ----------------------------------------------------------------------------- evidence
def check_evidence(c):
    req, cid, as_of = c.req, c.req["case_id"], c.req["as_of"]
    refs = json.loads(c.row["evidence_refs_json"])
    cited = {r["source_id"] for r in refs}
    for r in refs:
        sid = r["source_id"]
        kind = sid.rsplit("_", 1)[0]
        if not r.get("detail") and not r.get("note"):
            c.soft("E1", f"{sid} has no note on what it supports")
        if kind == "case":
            if sid != cid:
                c.hard("E1", f"cites another case {sid}")
        elif kind == "campaign":
            if sid != req["campaign_id"]:
                c.hard("E1", f"cites another campaign's brief {sid}")
        elif kind == "scope":
            s = scope_row(sid)
            if not s or (s["case_id"] not in (cid, None)):
                c.hard("E1", f"{sid} is not a scope of {cid}")
        elif kind == "ad":
            a = ad_row(sid)
            if not a or a["campaign_id"] != req["campaign_id"]:
                c.hard("E1", f"{sid} is not an ad of {req['campaign_id']}")
        elif kind == "delivery":
            d = delivery_row(sid)
            if not d:
                c.hard("E1", f"{sid} does not exist")
                continue
            a = ad_row(d["ad_id"])
            if d["scope_case"] != cid and not (d["scope_case"] is None and a and a["campaign_id"] == req["campaign_id"]):
                c.hard("E1", f"{sid} ran in {d['scope_id']}, outside {cid}")
            if d["delivery_date"] > as_of:
                c.hard("E2", f"{sid} delivered {d['delivery_date']}, after as_of {as_of}")
        elif kind in ("outcome-report", "secondary-report"):
            t = "outcome_reports" if kind == "outcome-report" else "secondary_reports"
            r_ = one(f"SELECT * FROM {t}.{t} WHERE report_id = ?", (sid,))
            if not r_:
                c.hard("E1", f"{sid} does not exist")
            elif r_["reported_on"] > as_of:
                c.hard("E2", f"{sid} reported {r_['reported_on']}, after as_of")
        elif kind == "ad-limit":
            r_ = one("SELECT * FROM ad_limits.ad_limits WHERE limit_id = ?", (sid,))
            s = r_ and scope_row(r_["scope_id"])
            if not r_ or not s or s["case_id"] != cid:
                c.hard("E1", f"{sid} is not a limit of {cid}")
            elif r_["reported_on"] > as_of:
                c.hard("E2", f"{sid} reported {r_['reported_on']}, after as_of")
        elif kind == "video-segment":
            r_ = one("SELECT * FROM video_segment_metrics.video_segment_metrics WHERE segment_report_id = ?", (sid,))
            if not r_:
                c.hard("E1", f"{sid} does not exist")
            elif r_["reported_on"] > as_of:
                c.hard("E2", f"{sid} reported {r_['reported_on']}, after as_of")
        elif kind == "ab-test":
            rs = rows("SELECT * FROM ab_tests.ab_tests WHERE comparison_id = ?", (sid,))
            if not rs:
                c.hard("E1", f"{sid} does not exist")
            elif max(x["reported_on"] for x in rs) > as_of:
                c.hard("E2", f"{sid} not complete by as_of")
        else:
            c.soft("E1", f"unrecognised source id {sid}")
    for a in json.loads(c.row["allocations_json"]):
        ad, sc = a["ad_variant_id"], a["scope"]["scope_id"]
        if sc not in cited:
            c.soft("E3", f"funded {ad}|{sc} does not cite its scope")
        dels = rows("SELECT delivery_id FROM delivery_report.delivery_report WHERE ad_id=? AND scope_id=? "
                    "AND delivery_date <= ?", (ad, sc, as_of))
        if not any(d["delivery_id"] in cited for d in dels):
            c.soft("E3", f"funded {ad}|{sc} cites none of its deliveries")
        lim, _ = limit_in_force(sc, ad, as_of)
        if lim and lim["limit_id"] not in cited:
            c.soft("E3", f"funded {ad}|{sc} does not cite the limit in force {lim['limit_id']}")
    return cited


# ----------------------------------------------------------------------------- reasoning
_ONE_BLOCK = re.compile(r"one complete block|use at most one\b|full-budget alternatives", re.I)
_SIGNED_BLOCK = re.compile(r"signed indivisible booking[^$]*\$\s?(\d[\d,]*(?:\.\d+)?) total", re.I)
_DOLLARS = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")


def quote_problem(t, c):
    """Independent check of a text-extracted unit value: the quote must appear verbatim in the request question or
    in the cited record, state exactly that dollar value, and name the ad it is applied to (in the quote, or via the
    cited ad-limit row's ad)."""
    q, sid, ad = t.get("quote") or "", t.get("source_id"), t.get("applies_to")
    if sid == c.req["case_id"]:
        src, src_ad = c.req["question"], None
    elif str(sid).startswith("ad-limit"):
        r = one("SELECT ad_id, reason FROM ad_limits.ad_limits WHERE limit_id = ?", (sid,))
        src, src_ad = (r["reason"], r["ad_id"]) if r else ("", None)
    else:
        return f"source {sid} is not the request or an ad-limit record"
    if len(norm(q).strip(" .\"'")) < 4 or norm(q).strip(" .\"'") not in norm(src):
        return f"quote not found in {sid}: {q!r}"
    vals = [float(x.replace(",", "")) for x in _DOLLARS.findall(q)]
    if vals != [t["value"]]:
        return f"quote {q!r} does not state exactly ${t['value']}"
    if ad and src_ad != ad and not re.search(rf"\b{re.escape(ad)}\b", q):
        return f"quote {q!r} does not name {ad}"
    return None


def unit_value_for(c):
    """(lookup(ad, scope) -> unit value or None, source). Text terms apply per pair, then per ad, then to all."""
    if c.req["outcome_value_usd"] is not None:
        v = c.req["outcome_value_usd"]
        return (lambda ad, sc: v), "data"
    terms = []
    for t in (c.trace.get("verified_terms") or []):
        if t["role"] != "unit_value":
            continue
        bad = quote_problem(t, c)
        if bad:
            c.hard("R1", f"unit value {t['value']} for {t.get('applies_to') or 'all ads'} rejected: {bad}")
        else:
            terms.append(t)
    if not terms:
        return (lambda ad, sc: None), None

    def lookup(ad, sc):
        for t in terms:
            if t.get("pair") and list(t["pair"]) == [sc, ad]:
                return t["value"]
        for t in terms:
            if not t.get("pair") and t.get("applies_to") == ad:
                return t["value"]
        alls = {t["value"] for t in terms if not t.get("pair") and not t.get("applies_to")}
        return alls.pop() if len(alls) == 1 else None
    return lookup, "verified quote"


def check_metrics(c):
    req, as_of = c.req, c.req["as_of"]
    uv, uv_src = unit_value_for(c)
    if req["objective"] == "net_value" and uv_src == "verified quote":
        c.notes.append("unit value from a verified quote in text")
    pools = {}
    for e in json.loads(c.row["decision_metrics_json"]):
        ad, sc = e["ad_variant_id"], e["scope"]["scope_id"]
        dels = [d["delivery_id"] for d in rows(
            "SELECT delivery_id FROM delivery_report.delivery_report WHERE ad_id=? AND scope_id=? AND delivery_date<=?",
            (ad, sc, as_of))]
        if not dels:
            c.hard("R1", f"{ad}|{sc} listed but has no delivery visible at as_of")
            continue
        p = recompute_pool(dels, req)
        pools[(ad, sc)] = p
        if e.get("spend_usd") is not None and abs(e["spend_usd"] - p["spend"]) > EPS:
            c.hard("R1", f"{ad}|{sc} spend {e.get('spend_usd')} vs recomputed {p['spend']:.2f}")
        if e["primary"]["status"] != p["o_status"] and not (p["o_status"] == "confirmed" and e["primary"]["value"] is None):
            c.hard("R1", f"{ad}|{sc} primary status {e['primary']['status']} vs recomputed {p['o_status']}")
        pv = primary_value(p, req, uv(ad, sc))
        if e["primary"]["value"] is not None and pv is not None and abs(e["primary"]["value"] - pv) > EPS:
            c.hard("R1", f"{ad}|{sc} primary {e['primary']['value']} vs recomputed {pv:.2f}")
        if req["objective"] == "net_value" and pv is None and uv(ad, sc) is None and e["primary"]["value"] is not None:
            c.soft("R1", f"{ad}|{sc} net value not independently checkable (unit value not found)")
        s = e["secondary"]
        if s["status"] != p["s_status"]:
            c.hard("R1", f"{ad}|{sc} secondary status {s['status']} vs recomputed {p['s_status']}")
        elif p["s_status"] == "confirmed":
            if abs(s["value"] - p["rate"]) > EPS:
                c.hard("R1", f"{ad}|{sc} secondary {s['value']} vs recomputed {p['rate']:.2f}")
            if s["meets_limit"] != meets(p["rate"], req):
                c.hard("R1", f"{ad}|{sc} meets_limit {s['meets_limit']} is wrong")
        elif s["meets_limit"] is not None:
            c.hard("R1", f"{ad}|{sc} meets_limit set while secondary is {p['s_status']}")
    return pools, uv


def _vision_text(ad_id):
    out = []
    for f in (CACHE_DIR / "vision").glob(f"{ad_id}-*.json"):
        v = json.loads(f.read_text(encoding="utf-8"))
        out += [f"{o['description']} {' '.join(o['on_screen_text'])} {o.get('cta') or ''}" for o in v["observations"]]
    return norm(" ".join(out))


def _label(ms):
    s = ms / 1000
    whole, frac = int(s), round(s - int(s), 1)
    return f"{whole // 60:02d}:{whole % 60:02d}" + ("" if frac == 0 else str(frac)[1:])


def check_creative(c, cited):
    req = c.req
    for r in json.loads(c.row["creative_recommendations_json"]):
        ad, ref, src = r.get("ad_variant_id"), r.get("reference"), r.get("source_id")
        if ad:
            a = ad_row(ad)
            if not a or a["campaign_id"] != req["campaign_id"] or a["ad_source"] == "peer":
                c.hard("R2", f"creative recommendation for {ad}, not a client ad of this campaign")
                continue
        if not ref:
            c.soft("R2", f"creative recommendation on {r.get('element')} cites no specific evidence")
            continue
        if src and src not in cited:
            c.soft("R2", f"creative evidence {src} is not listed in evidence_refs")
        if (src or "").startswith("video-segment"):
            s = one("SELECT * FROM video_segment_metrics.video_segment_metrics WHERE segment_report_id=?", (src,))
            want = s and f"{_label(s['segment_start_ms'])}–{_label(s['segment_end_ms'])}"
            if ref != want:
                c.hard("R2", f"timestamp {ref} does not match {src} ({want})")
            continue
        a = ad_row(ad) if ad else None
        copy = norm(f"{a['ad_copy'] or ''} {a['cta'] or ''}") if a else ""
        if norm(ref).strip(" .\"'") in copy:
            continue
        ab = rows("SELECT t.changed_element, t.held_fixed FROM ab_tests.ab_tests t JOIN delivery_report.delivery_report d "
                  "ON d.delivery_id = t.delivery_id WHERE d.ad_id = ? AND t.reported_on <= ?", (ad, req["as_of"])) if ad else []
        look = ad or (src if re.fullmatch(r"ad_\d+", src or "") else None)  # a new-creative idea cites the ad it saw
        seen = (_vision_text(look) if look else "") + " " + norm(" ".join(f"{x['changed_element']} {x['held_fixed']}" for x in ab))
        seen = seen.strip()
        words = [w for w in re.findall(r"[a-z0-9']+", norm(ref)) if len(w) > 3]
        if seen and words and sum(w in seen for w in words) >= 0.8 * len(words):
            continue
        # a visual claim must be backed by a cached detail of the ad it is about; no backing is a failure
        if not seen:
            c.hard("R2", f"visual claim \"{ref[:60]}\" has no cached observation behind it (ad {look})")
            continue
        c.hard("R2", f"visual claim \"{ref[:60]}\" is not in the ad copy, the cached description or the A/B description of {look}")


_PRICE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s+of\s+media)?\s*(?:for\s+each|per|each|-per-)\s*-?arm", re.I)
_FEE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s+(?:once\b|one-time|setup fee)", re.I)
# a date for using the result: a result / review / readout / settle phrase followed by by|on|before <date>
# (cap and limit effective dates in the same question are not test dates)
_DATE_ASK = re.compile(r"\b(result|review|readout|settle[sd]?)\b[^.]{0,40}?\b(by|before|on)\s+"
                       r"((jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|20\d\d-\d\d-\d\d\b)", re.I)


def check_comparisons(c, cited):
    req = c.req
    q = req["question"]
    texts = [q] + [r["reason"] or "" for r in rows(
        "SELECT l.reason FROM ad_limits.ad_limits l JOIN case_scopes.case_scopes s ON s.scope_id = l.scope_id "
        "WHERE s.case_id = ? AND l.reported_on <= ?", (req["case_id"], req["as_of"]))]
    prices = sorted({float(m.replace(",", "")) for t in texts for m in _PRICE.findall(t)})
    fees = sorted({float(m.replace(",", "")) for t in texts for m in _FEE.findall(t)})
    unalloc = float(c.row["unallocated_budget_usd"])
    for x in json.loads(c.row["comparisons_json"]):
        if x["status"] == "analyzed":
            cid = x.get("comparison_id")
            rs = rows("SELECT * FROM ab_tests.ab_tests WHERE comparison_id = ?", (cid,))
            if not rs:
                c.hard("R3", f"analyzed comparison {cid} does not exist")
                continue
            if cid not in cited:
                c.soft("R3", f"{cid} is not listed in evidence_refs")
            if max(r["reported_on"] for r in rs) > req["as_of"]:
                c.hard("R3", f"{cid} was not complete at as_of")
            arms = defaultdict(list)
            for r in rs:
                arms[r["arm_id"]].append(r["delivery_id"])
            finding = (x.get("finding") or "").replace(",", "")
            for arm, dels in arms.items():
                p = recompute_pool(dels, req)
                if p["o_status"] == "confirmed" and str(p["outcomes"]) not in finding:
                    c.soft("R3", f"{cid} {arm}: finding lacks the recomputed {p['outcomes']} outcomes")
                if f"{p['spend']:.2f}" not in finding and f"{p['spend']:g}" not in finding:
                    c.soft("R3", f"{cid} {arm}: finding lacks the recomputed spend {p['spend']:.2f}")
            changed = " ".join(r["changed_element"] or "" for r in rs)
            if re.search(r"credited to", finding, re.I) and re.search(r"\bboth\b|\bseveral\b|also changed", changed, re.I):
                c.hard("R3", f"{cid} credits one element although several changed")
        elif x["status"] == "proposed":
            if len(x.get("arms") or []) < 2:
                c.hard("R4", "proposed test has fewer than two arms")
            if not x.get("varied") or not x.get("held_fixed"):
                c.hard("R4", "proposed test does not state what varies and what stays fixed")
            rule = norm(x.get("decision_rule") or "")
            if norm(req["secondary_metric"].replace("_", " ")) not in rule and f"{req['secondary_limit_pct']:g}%" not in rule:
                c.soft("R4", "decision rule does not name the secondary limit")
            if prices:
                if "estimated_cost_usd" not in x:
                    c.hard("R4", f"request states test prices {prices} but the test has no cost estimate")
                else:
                    n = len(x.get("arms") or []) or 2
                    want = {round(p * n + sum(fees), 2) for p in prices} | {round(p * n, 2) for p in prices}
                    if round(x["estimated_cost_usd"], 2) not in want:
                        c.soft("R4", f"cost {x['estimated_cost_usd']} not equal to arms x stated price + fees {sorted(want)}")
                    if abs(x.get("available_for_test_usd", -1) - unalloc) > EPS:
                        c.hard("R4", "available_for_test_usd is not the money left after rollout")
                    if x.get("fits_budget") != (x["estimated_cost_usd"] <= unalloc + 1e-9):
                        c.hard("R4", "fits_budget contradicts cost and leftover")
            if not prices and "estimated_cost_usd" not in x and not x.get("cost_note"):
                c.soft("R4", "no test price is given and the test does not say so or what it needs")
            if re.search(r"\bcaps?\b", x.get("caveat") or "", re.I) and not re.search(r"not a cap", x.get("caveat") or "", re.I):
                c.soft("R4", "testing allowance described as a cap")
            if _DATE_ASK.search(q):
                if "fits_deadline" not in x:
                    c.soft("R4", "request gives a date for the result but the test has no timing check")
            elif "fits_deadline" not in x and not x.get("timing_note"):
                c.soft("R4", "no date for the result is given and the test does not say so or what it needs")


def check_rationale(c):
    t = c.row["rationale"] or ""
    if len(t) < 80:
        c.soft("R5", "rationale is too short to explain the plan")
    known = collect(json.loads(c.row["allocations_json"])) | collect(json.loads(c.row["decision_metrics_json"])) | \
        collect(json.loads(c.row["comparisons_json"])) | collect(c.req) | {float(c.row["unallocated_budget_usd"])} | \
        collect([r.get("detail") for r in json.loads(c.row["evidence_refs_json"])])
    for e in json.loads(c.row["decision_metrics_json"]):
        if e["secondary"]["value"] is not None:
            known.add(round(e["secondary"]["value"] - c.req["secondary_limit_pct"], 2))
            known.add(round(abs(e["secondary"]["value"] - c.req["secondary_limit_pct"]), 2))
    bad = bad_numbers(t, known)
    if bad:
        c.soft("R5", f"rationale numbers not found in the row or request: {bad[:5]}")
    low = t.lower()
    if "budget" not in low and f"{c.req['budget_usd']:g}" not in t.replace(",", ""):
        c.soft("R5", "rationale does not mention the budget")
    if f"{c.req['secondary_limit_pct']:g}%" not in t.replace(" %", "%") and "limit" not in low:
        c.soft("R5", "rationale does not mention the secondary limit")


# ----------------------------------------------------------------------------- decision
def check_decision(c, pools, uv):
    req, cid, as_of = c.req, c.req["case_id"], c.req["as_of"]
    allocs = json.loads(c.row["allocations_json"])
    unalloc = float(c.row["unallocated_budget_usd"])
    total = sum(a["allocation_usd"] for a in allocs)
    if total > req["budget_usd"] + EPS or abs(total + unalloc - req["budget_usd"]) > EPS or unalloc < -EPS:
        c.hard("D1", f"allocations {total} + unallocated {unalloc} do not reconcile to budget {req['budget_usd']}")
    by_scope = defaultdict(float)
    for a in allocs:
        ad, sc, usd = a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"]
        s = scope_row(sc)
        if not s or s["case_id"] != cid:
            c.hard("D2", f"{sc} is not a scope of {cid}")
            continue
        if not s["eligible"]:
            c.hard("D2", f"{sc} is not eligible")
        by_scope[sc] += usd
        lim, n_vis = limit_in_force(sc, ad, as_of)
        if n_vis > 1:
            c.tags.add("A1")
        if lim and usd > lim["max_spend_usd"] + EPS:
            c.hard("D4", f"{ad}|{sc} ${usd} exceeds {lim['limit_id']} ${lim['max_spend_usd']}")
        p = pools.get((ad, sc))
        if p is None:
            c.hard("D5", f"funded {ad}|{sc} has no decision metric entry")
        elif p["s_status"] != "confirmed" or not meets(p["rate"], req):
            c.hard("D5", f"funded {ad}|{sc} secondary is {p['s_status']}"
                         + (f" at {p['rate']:.2f}%" if p["rate"] is not None else ""))
        elif p["o_status"] != "confirmed":
            c.hard("D5", f"funded {ad}|{sc} primary is {p['o_status']}")
        else:
            c.funded_pairs += 1
            if (ci := thin_margin(p, req)):  # information only: the plan uses point rates by design
                c.thin.append(f"{ad}|{sc}")
                c.notes.append(f"{ad}|{sc} meets the {req['secondary_limit_pct']:g}% limit on its point rate "
                               f"{p['rate']:.2f}% ({p['num']}/{p['den']}); 95% interval {ci[0]:.1f}-{ci[1]:.1f}%")
    for sc, usd in by_scope.items():
        cap = scope_row(sc)["max_spend_usd"]
        if cap is not None and usd > cap + EPS:
            c.hard("D3", f"{sc} total ${usd} exceeds the shared cap ${cap}")
    # D7 (gate): booking wording no parser claimed is listed for a human read; fixed options must be booked whole
    flagged = gate.phrases(req)
    if flagged and gate.unclaimed(req, {sc: scope_row(sc) for sc in _case_scopes(cid)}):
        c.soft("D7", f"booking wording no parser claimed: {flagged}")
    opts = _fixed_options(req)
    if opts is not None:
        booked = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in allocs}
        if not any(_combo_amounts(combo) == booked for combo in _combos(opts)) and booked:
            c.hard("D7", f"fixed booking options but {booked} is not a sum of whole, non-overlapping options")
    check_dollars(c, pools, uv, opts)
    if opts is not None:
        return  # D6 does not apply: options are bought whole, so money left over cannot be topped up
    # D7: a one-block question (request text) books at most one block, whole, at its signed price
    one_block = _ONE_BLOCK.search(req.get("question") or "")
    if one_block:
        if len(allocs) > 1:
            c.hard("D7", f"one-block question ({one_block.group(0)!r}) but {len(allocs)} bookings")
        for a in allocs:
            lim, _ = limit_in_force(a["scope"]["scope_id"], a["ad_variant_id"], as_of)
            signed = _SIGNED_BLOCK.findall((lim or {}).get("reason") or "")
            if len(signed) == 1 and abs(float(signed[0].replace(",", "")) - a["allocation_usd"]) > EPS:
                c.hard("D7", f"{a['ad_variant_id']}|{a['scope']['scope_id']} booked ${a['allocation_usd']:g}, "
                             f"not its signed block ${signed[0]}")
        if allocs:
            return  # D6 does not apply: no second block may be bought with the money left
    # D6: money left while a fundable, better-ranked pair still had room
    held = (c.trace.get("directives_applied") or {})
    if held.get("hold_all") or unalloc < 1:
        return
    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in allocs}
    blocks = {}  # signed all-or-nothing bookings, independently re-verified against their source text
    for t in (c.trace.get("verified_terms") or []):
        if t["role"] == "indivisible_block_usd" and t.get("pair") and not quote_problem(t, c):
            blocks[(t["pair"][1], t["pair"][0])] = t["value"]
    for (ad, sc), p in pools.items():
        s = scope_row(sc)
        if not s or not s["eligible"] or s["case_id"] != cid or sc in held.get("hold_scopes", []):
            continue
        if [ad, sc] in held.get("exclude", []) or p["o_status"] != "confirmed" or p["s_status"] != "confirmed" \
                or not meets(p["rate"], req) or rank(p, req, uv(ad, sc)) is None:
            continue
        if req["objective"] == "net_value" and (primary_value(p, req, uv(ad, sc)) or 0) <= 0:
            continue
        lim, _ = limit_in_force(sc, ad, as_of)
        room = [unalloc]
        if s["max_spend_usd"] is not None:
            room.append(s["max_spend_usd"] - by_scope.get(sc, 0))
        if lim:
            room.append(lim["max_spend_usd"] - funded.get((ad, sc), 0))
            if lim["remaining_capacity"] is not None and p["outcomes"]:
                room.append(lim["remaining_capacity"] * p["spend"] / p["outcomes"] - funded.get((ad, sc), 0))
        if (ad, sc) in blocks and (funded.get((ad, sc)) or blocks[(ad, sc)] > min(room) + EPS):
            continue  # a block is booked whole or not at all: no partial block fits the money left
        if min(room) >= 1:
            c.hard("D6", f"${unalloc:g} left unallocated while fundable {ad}|{sc} had ${min(room):.0f} of room")


# ----------------------------------------------------------------------------- D8: dollars from raw data
# Independent of the agent: its own SQL, its own limit-row choice, its own option parser and greedy fill. It does not
# call allocator, tools.scopes.ad_limits, limit_in_force (D4) or narrative.bad_numbers.
_OPT = re.compile(r"([A-Z][\w-]*(?: [\w-]+){0,3}): spend (\$[^.]*?)\.(?= |$)")
_OPT_LEG = re.compile(r"\$(\d+(?:\.\d+)?) on (?:([A-Z][\w.-]*) )?(ad_\d+)(?: in ([A-Z][\w.-]*))? for (\d+)")
_OPT_COUNTS = re.compile(r"from (\d+) installs with (\d+) expected uninstall")
_OPT_PROJ = re.compile(r"(\d+) (?:uninstalls? )?from (\d+) ([A-Z][\w.-]*) installs")
_MKT_CAP = re.compile(r"(\d+(?:\.\d+)?)% \w+ cap in every funded market", re.I)


def _case_scopes(cid):
    return [r["scope_id"] for r in rows("SELECT scope_id FROM case_scopes.case_scopes WHERE case_id = ?", (cid,))]


def _fixed_options(req):
    """[(label, [(ad, scope, usd, outcomes, uninstalls, installs)])] or None; the evaluator's own reading."""
    q = req.get("question") or ""
    if not re.search(r"fixed booking options|each option at most once", q, re.I):
        return None
    where = {r["region"]: r["scope_id"] for r in rows("SELECT scope_id, region FROM case_scopes.case_scopes "
                                                      "WHERE case_id = ?", (req["case_id"],))}
    proj = {pl: (int(u), int(i)) for u, i, pl in _OPT_PROJ.findall(q.split("The bundle projects")[-1])} \
        if "The bundle projects" in q else {}
    opts = []
    for label, body in _OPT.findall(q):
        legs = []
        for usd, pre, ad, post, k in _OPT_LEG.findall(body):
            place = pre or post
            cnt = _OPT_COUNTS.search(body)
            u, i = (int(cnt.group(2)), int(cnt.group(1))) if cnt else proj.get(place, (None, None))
            legs.append((ad, where.get(place), float(usd), int(k), u, i))
        if legs:
            opts.append((label, legs))
    return opts or None


def _combos(opts):
    import itertools
    for n in range(1, len(opts) + 1):
        for combo in itertools.combinations(opts, n):
            pairs = [(leg[0], leg[1]) for _, legs in combo for leg in legs]
            if len(set(pairs)) == len(pairs):
                yield combo


def _combo_amounts(combo):
    out = {}
    for _, legs in combo:
        for ad, sc, usd, *_ in legs:
            out[(ad, sc)] = out.get((ad, sc), 0) + usd
    return out


def _raw_limit(sc, ad, as_of):
    """(latest-effective row, most restrictive row) among limit rows visible at as_of."""
    rs = rows("SELECT limit_id, max_spend_usd, remaining_capacity, effective_on, reported_on, reason "
              "FROM ad_limits.ad_limits WHERE scope_id = ? AND ad_id = ?", (sc, ad))
    rs = [r for r in rs if r["reported_on"] <= as_of and r["effective_on"] <= as_of]
    if not rs:
        return None, None
    last = max(rs, key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"]))
    tight = min(rs, key=lambda r: r["max_spend_usd"] if r["max_spend_usd"] is not None else float("inf"))
    return last, tight


def _greedy(req, cands, use_tight=False, blocks=None, one=False):
    """Independent greedy fill: cands is [(key, ad, sc, pool)] already in rank order."""
    left, booked, scope_used = req["budget_usd"], {}, defaultdict(float)
    for ad, sc, p in cands:
        last, tight = _raw_limit(sc, ad, req["as_of"])
        lim = tight if use_tight else last
        room = [left]
        cap = scope_row(sc)["max_spend_usd"]
        if cap is not None:
            room.append(cap - scope_used[sc])
        if lim and lim["max_spend_usd"] is not None:
            room.append(lim["max_spend_usd"])
        if lim and lim["remaining_capacity"] is not None:
            room.append(lim["remaining_capacity"] * p["spend"] / p["outcomes"] if p["outcomes"] else 0)
        block = (blocks or {}).get((ad, sc))
        amt = (int(block) if min(room) + 1e-9 >= block else 0) if block is not None else int(min(room) + 1e-9)
        if amt > 0:
            booked[(ad, sc)] = amt
            left -= amt
            scope_used[sc] += amt
            if left < 1 or one:
                break
    return booked


def check_dollars(c, pools, uv, opts):
    req, cid = c.req, c.req["case_id"]
    one_block = _ONE_BLOCK.search(req.get("question") or "")
    if not (req["objective"] == "net_value" or one_block or opts):
        return
    booked = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
              for a in json.loads(c.row["allocations_json"])}
    if opts:  # every valid combination of whole options, best on the request's measure
        mcap = _MKT_CAP.search(req["question"])
        best = None
        for combo in _combos(opts):
            legs = [leg for _, ls in combo for leg in ls]
            amt = _combo_amounts(combo)
            usd, out = sum(amt.values()), sum(leg[3] for leg in legs)
            un, ins = sum(leg[4] for leg in legs), sum(leg[5] for leg in legs)
            if usd > req["budget_usd"] + EPS or not ins or not meets(100 * un / ins, req):
                continue
            if any(scope_row(sc)["max_spend_usd"] is not None and
                   sum(v for (a, s2), v in amt.items() if s2 == sc) > scope_row(sc)["max_spend_usd"] + EPS
                   for _, sc in amt) or any(not scope_row(sc)["eligible"] for _, sc in amt):
                continue
            if any((lim := _raw_limit(sc, ad, req["as_of"])[0]) and lim["max_spend_usd"] is not None and
                   v > lim["max_spend_usd"] + EPS for (ad, sc), v in amt.items()):
                continue
            if mcap and any(100 * sum(leg[4] for leg in legs if leg[1] == sc) /
                            sum(leg[5] for leg in legs if leg[1] == sc) > float(mcap.group(1)) + 1e-9
                            for sc in {leg[1] for leg in legs}):
                continue
            score = (out, -usd, -len(combo)) if req["objective"] != "cost_per_outcome" else (-usd / out, -usd, -len(combo))
            if best is None or score > best[0]:
                best = (score, {k: int(v) for k, v in amt.items()})
        want = best[1] if best else {}
        c.notes.append(f"D8 fixed options recomputed: {want or 'hold'}")
        if want != booked:
            c.hard("D8", f"independent recompute books {want or 'nothing'}, row books {booked or 'nothing'}")
        return
    d = c.trace.get("directives_applied") or {}
    held = set(d.get("hold_scopes") or []) | ({"*"} if d.get("hold_all") else set())
    excl = {tuple(x) for x in d.get("exclude") or []}
    blocks = {tuple(k.split("|")): v for k, v in (d.get("indivisible") or {}).items()}
    cands = []
    for (ad, sc), p in pools.items():
        s = scope_row(sc)
        if not s or s["case_id"] != cid or not s["eligible"] or sc in held or "*" in held or (ad, sc) in excl:
            continue
        if p["o_status"] != "confirmed" or p["s_status"] != "confirmed" or not meets(p["rate"], req):
            continue
        v = primary_value(p, req, uv(ad, sc))
        if v is None or (req["objective"] == "net_value" and v <= 0) or rank(p, req, uv(ad, sc)) is None:
            continue
        cands.append([ad, sc, p, rank(p, req, uv(ad, sc))])
    measure = None
    if one_block:
        m = req["question"].lower()
        measure = "outcomes" if "quoted budget" in m else \
            "net" if "reservation price" in m else None
        for x in cands:
            ad, sc, p = x[:3]
            if (ad, sc) not in blocks:
                last, _ = _raw_limit(sc, ad, req["as_of"])
                hits = _SIGNED_BLOCK.findall((last or {}).get("reason") or "")
                blocks[(ad, sc)] = float(hits[0].replace(",", "")) if len(hits) == 1 else \
                    (req["budget_usd"] if "full-budget alternatives" in m else None)
            blk = blocks[(ad, sc)]
            n = int(blk * p["outcomes"] / p["spend"] + 1e-9) if blk is not None and p["spend"] else None
            x.append(None if n is None or measure is None else n if measure == "outcomes" else
                     (round(n * (uv(ad, sc) - (req["incentive_cost_usd"] or 0)) - blk, 2) if uv(ad, sc) is not None else None))
        cands = [x for x in cands if blocks.get((x[0], x[1])) is not None and not (measure == "net" and x[4] is not None and x[4] <= 0)]
    if d.get("priority") and not measure:
        prio = {tuple(k): i for i, k in enumerate(d["priority"])}
    else:
        prio = {}
    cands.sort(key=lambda x: (-(x[4] if len(x) > 4 and x[4] is not None else -float("inf")),
                              prio.get((x[0], x[1]), len(prio)), -x[3], -(x[2]["outcomes"] or 0), x[0], x[1]))
    order = [(ad, sc, p) for ad, sc, p, *_ in cands]
    want = _greedy(req, order, blocks=blocks, one=bool(one_block))
    if want != booked:
        c.hard("D8", f"independent recompute books {want or 'nothing'}, row books {booked or 'nothing'}")
    alt = _greedy(req, order, use_tight=True, blocks=blocks, one=bool(one_block))
    c.notes.append(f"D8 dollars recomputed from raw data{' (model directives applied)' if any(d.values()) else ''}"
                   + (f"; the most-restrictive limit reading would book {alt}" if alt != want else ""))


# ----------------------------------------------------------------------------- run
def evaluate(req, row, trace, sample):
    c = Case(req, row, trace, sample)
    cited = check_evidence(c)
    pools, uv = check_metrics(c)
    check_creative(c, cited)
    check_comparisons(c, cited)
    check_rationale(c)
    check_decision(c, pools, uv)
    if sample is not None:
        a = {(x["ad_variant_id"], x["scope"]["scope_id"]): x["allocation_usd"] for x in json.loads(row["allocations_json"])}
        b = {(x["ad_variant_id"], x["scope"]["scope_id"]): x["allocation_usd"]
             for x in json.loads(sample["allocations_json"])}
        c.notes.append("matches worked sample allocation" if a == b else "differs from worked sample allocation")
    return c


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="run name under $ORCH_WORK_DIR/runs (traces and provisional tags)")
    ap.add_argument("--requests", default="scored")
    ap.add_argument("--csv", default=None, help="output CSV to evaluate (default: the run's CSV)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--summary", action="store_true", help="aggregates only: no case ids, no per-case table")
    a = ap.parse_args(argv)
    req_path = {"scored": SCORED_REQUESTS, "sample": SAMPLE_REQUESTS}.get(a.requests, Path(a.requests))
    run_dir = RUNS_DIR / a.run
    log = {}
    if (run_dir / "run_log.jsonl").exists():
        for line in (run_dir / "run_log.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                log[r["case_id"]] = r
    if a.csv:
        with open(a.csv, encoding="utf-8", newline="") as f:
            out_rows = {r["case_id"]: r for r in csv.DictReader(f)}
    else:
        from config import OUTPUT_HEADER
        out_rows = {cid: dict(zip(OUTPUT_HEADER, r["row"], strict=True)) for cid, r in log.items()}
    sample = {}
    if SAMPLE_OUTPUT.exists():
        with open(SAMPLE_OUTPUT, encoding="utf-8", newline="") as f:
            sample = {r["case_id"]: r for r in csv.DictReader(f)}
    reqs = load_requests(req_path)
    results = []
    for req in reqs:
        cid = req["case_id"]
        if cid not in out_rows:
            results.append((req, None))
            continue
        tf = TRACE_DIR / a.run / f"{cid}.json"
        trace = json.loads(tf.read_text(encoding="utf-8")).get("agent", {}) if tf.exists() else {}
        c = evaluate(req, out_rows[cid], trace, sample.get(cid))
        c.tags |= set(t for t in (log.get(cid, {}).get("provisional_tags") or []) if t in PROVISIONAL_RULES or t == "A1_decisive")
        c.route = (log.get(cid) or {}).get("tier")
        lr = log.get(cid) or {}
        c.models = ", ".join(lr.get("models") or []) or ("none" if lr else "")
        c.model_status = lr.get("model_status") or ("not recorded" if lr else "")
        c.fallback = (log.get(cid) or {}).get("fallback")
        results.append((req, c))
    out = Path(a.out) if a.out else (CODE / "evaluation" / "evaluation.md" if req_path == SCORED_REQUESTS
                                     else run_dir / "evaluation.md")
    write_report(out, a, req_path, results)
    v = Counter(("MISSING" if c is None else "FAIL" if c.fail else "WARN" if c.warn else "PASS") for _, c in results)
    print(f"evaluated {len(results)} cases: {dict(v)} -> {out}")
    return 0


def write_report(path, a, req_path, results):
    v = Counter()
    checks_f, checks_w = Counter(), Counter()
    tag_cases = defaultdict(list)
    for req, c in results:
        if c is None:
            v["MISSING"] += 1
            continue
        v["FAIL" if c.fail else "WARN" if c.warn else "PASS"] += 1
        for f in c.fail:
            checks_f[f.split(":")[0]] += 1
        for w in c.warn:
            checks_w[w.split(":")[0]] += 1
        for t in c.tags:
            tag_cases[t].append(req["case_id"])
    L = [f"# Evaluation: run `{a.run}`", "",
         f"Requests: `{Path(req_path).name}` ({len(results)} cases). Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC "
         "by `evaluation/main.py`, which recomputes every check from the raw tables with its own queries.", "",
         "Verdict: **FAIL** if a hard check fails, **WARN** if only soft checks flag, **PASS** otherwise.", "",
         "| Verdict | Cases |", "|---|---|"] + [f"| {k} | {v[k]} |" for k in ("PASS", "WARN", "FAIL", "MISSING") if v[k]]
    L += ["", "## Checks", "",
          "| Check | What it tests | Hard fails | Soft flags |", "|---|---|---|---|"]
    desc = {"E1": "cited ids exist and belong to the case", "E2": "cited records visible at as_of",
            "E3": "funded pairs cite deliveries, scope, limit in force (soft)", "R1": "metrics match an independent recompute",
            "R2": "creative claims supported by cited evidence", "R3": "completed-test findings and element credit",
            "R4": "proposed test design, cost and timing", "R5": "rationale numbers, budget and limit",
            "D1": "budget reconciles", "D2": "funded scopes eligible and owned", "D3": "shared scope caps",
            "D4": "ad limit in force at as_of", "D5": "funded pairs pass the secondary limit",
            "D6": "no fundable pair with room left while money is unallocated",
            "D7": "one-block question: one booking at its signed block price; fixed options booked whole; booking "
                  "wording no parser claimed (soft)",
            "D8": "net_value, one-block and fixed-option dollars recomputed from raw data (own SQL, own greedy)"}
    L += [f"| {k} | {d} | {checks_f[k]} | {checks_w[k]} |" for k, d in desc.items()]
    funded = sum(c.funded_pairs for _, c in results if c is not None)
    thin = [(req["case_id"], x) for req, c in results if c is not None for x in c.thin]
    L += ["", "## Limit margin (information only)", "",
          "The plan compares point rates with the secondary limit, as the worked samples do. This section shows how "
          "many funded pairs would still pass if the rate's 95% Wilson interval had to clear the limit.", "",
          f"- Funded pairs that pass D5: {funded}",
          f"- Of those, the 95% interval crosses the limit: {len(thin)}"]
    if thin and not a.summary:
        L.append("- " + ", ".join(f"{cid} {x}" for cid, x in thin))
    if a.summary:
        warns = Counter(w.split(": ", 1)[0] + ": " + re.sub(r"\bcase_\d+\b", "<case>", w.split(": ", 1)[1])
                        for _, c in results if c is not None for w in c.warn)
        if warns:
            L += ["", "## WARN reasons", "", "| Reason | Cases |", "|---|---|"] + \
                 [f"| {k.replace('|', '/')} | {n} |" for k, n in warns.most_common()]
    ms = Counter(c.model_status for _, c in results if c is not None and c.model_status)
    if ms:
        L += ["", "## Model involvement", "",
              "Which model touched each case is recorded per case in the run log" + ("." if a.summary else " and shown in the Models column below.") + " "
              "A case no model touched carries the code-only plan; its verdict is for that plan.", "",
              "| Model status | Cases |", "|---|---|"] + [f"| {k} | {v} |" for k, v in ms.most_common()]
    L += ["", "## Provisional-rule cases", "",
          "These cases depend on a rule the worked samples do not settle (DESIGN.md §17). They are listed so the choice "
          "can be discussed openly.", ""]
    for t, rule in list(PROVISIONAL_RULES.items()) + [("A1_decisive", "the latest limit row is not the lowest visible row")]:
        cs = sorted(tag_cases.get(t, []))
        L.append(f"- **{t}** ({rule}): {len(cs)} cases" + (f": {', '.join(cs)}" if cs and not a.summary else ""))
    if a.summary:
        L += ["", "Per-case verdicts are omitted here (`--summary`); run without it for the full table."]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")
        return
    L += ["", "## Verdicts", "", "| case_id | Verdict | Route | Models | Tags | Findings |", "|---|---|---|---|---|---|"]
    for req, c in results:
        if c is None:
            L.append(f"| {req['case_id']} | MISSING | | | no output row |")
            continue
        verdict = "FAIL" if c.fail else "WARN" if c.warn else "PASS"
        found = "; ".join(c.fail + c.warn + c.notes + ([f"fallback: {c.fallback}"] if c.fallback else [])) or "all checks pass"
        L.append(f"| {req['case_id']} | {verdict} | {c.route or ''} | {c.models} | {', '.join(sorted(c.tags))} | "
                 f"{found.replace('|', '/')} |")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    sys.exit(main())
