"""Model-driven investigation loop (DESIGN.md §6). The model returns quotes and directives; code decides numbers.

Per request:
  0. router.route picks the tier; deterministic cases make no model call
  1. call 1: compact code overview -> the model names the evidence it needs (or submits); call 2: overview +
     that evidence -> submission (directives, quotes, creative, comparisons). Nothing is replayed between calls.
  2. verify every directive's quote against its source; drop and log failures
  3. code re-gathers (unit values), allocates, costs tests, builds comparisons and evidence
  4. one rationale call; every number it writes must be a number code knows
"""
import json
import os
import re

from pydantic import ValidationError

import llm
from allocator import allocate
from config import CODE_DIR
from feasibility import test_feasibility
from metrics import tolerable_count
from narrative import claim_context, claim_problems, keep_sentences, text_problems, bad_numbers, collect, scrub, \
    label_set, label_leaks, plain_labels, test_problems
from plan import reason_sentence, test_sentence, deterministic_plan, evidence_refs
from quotes import norm, parse, verify
from schemas import Submission
from tools.bundle import gather
from tools.frames import data_url, duration_ms, frame, label

REASONING_EFFORT = os.getenv("REASONING_EFFORT", "low")
PROMPTS = CODE_DIR / "prompts"
_INJECTION = re.compile(r"ignore (all|any|previous|prior) instructions|disregard .{0,30}instructions|system prompt|"
                        r"you are (an?|the) (ai|assistant|model)|allocate (all|everything)", re.I)


def _prompt(name):
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def _j(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def _r(x, n=2):
    return None if x is None else round(x, n)


# ----------------------------------------------------------------------------- sources for quote checks
def sources(b):
    """source_id -> text the model may quote. Only text visible at as_of."""
    req, out = b["request"], {}
    out[req["case_id"]] = req["question"]
    out[req["campaign_id"]] = b["brief"]["text"]
    for v in b["limits"].values():
        for r in v["visible"] + v["future"]:
            out[r["limit_id"]] = r["reason"]
    for c in b["comparisons"]:
        if c["completed"]:
            out[c["comparison_id"]] = " ".join(f"{a['assignment_method']} {a['changed_element']} {a['held_fixed']}"
                                               for a in c["arms"].values())
    for ad in list(b["ads"].values()) + [p["ad"] for p in b["peers"]]:
        out[ad["ad_id"]] = f"{ad.get('ad_copy') or ''}\n{ad.get('cta') or ''}"
    return out


# ----------------------------------------------------------------------------- code-computed views
def _pair_view(b, e, res_notes):
    p, sid, ad = e["_"]["pool"], e["scope"]["scope_id"], e["ad_variant_id"]
    note = next((n for n in res_notes if n["pair"] == (ad, sid)), {})
    lim = (b["limits"].get((sid, ad)) or {}).get("chosen")
    return {
        "ad_id": ad, "scope_id": sid, "spend": _r(p["spend"]), "outcomes": p["outcomes"],
        "primary": {"value": _r(e["primary"]["value"]), "status": e["primary"]["status"]},
        "secondary": {"num": p["numerator"], "den": p["denominator"], "rate_pct": _r(p["rate_pct"]),
                      "status": p["secondary_status"], "meets_limit": e["secondary"]["meets_limit"]},
        "pending_until": sorted({d for _, _, d in p["pending"]}) or None,
        "fundable": note.get("fundable"), "why": note.get("reason"),
        "baseline_usd": note.get("allocated", 0),
        "ad_limit": None if not lim else {"limit_id": lim["limit_id"], "max_usd": lim["max_spend_usd"]},
        "deliveries": p["delivery_ids"],
    }


# ----------------------------------------------------------------------------- compact text views
def _m(x):
    return "n/a" if x is None else (f"${x:,.0f}" if abs(x - round(x)) < 0.005 else f"${x:,.2f}")


def _pair_line(b, e, notes):
    v = _pair_view(b, e, notes)
    s = v["secondary"]
    sec = (f"{s['num']}/{s['den']}={s['rate_pct']}% {'meets' if s['meets_limit'] else 'misses'}"
           if s["status"] == "confirmed" else s["status"])
    prim = f"{v['primary']['value']} {v['primary']['status']}" if v["primary"]["value"] is not None \
        else v["primary"]["status"]
    lim = f" limit {v['ad_limit']['limit_id']} {_m(v['ad_limit']['max_usd'])}" if v["ad_limit"] else ""
    pend = f" until {','.join(v['pending_until'])}" if v["pending_until"] and s["status"] != "confirmed" else ""
    why = "" if v["fundable"] else f" NOT FUNDABLE ({v['why']})"
    return (f"{v['ad_id']}|{v['scope_id']}: spend {_m(v['spend'])}, outcomes {v['outcomes']}, primary {prim}; "
            f"secondary {sec}{pend};{lim + ';' if lim else ''} baseline {_m(v['baseline_usd'])}{why}")


def overview_text(b, base):
    req = b["request"]
    notes = base["_alloc"]["notes"]
    lines = [
        f"CASE {req['case_id']} campaign {req['campaign_id']} | as_of {req['as_of']} | deadline "
        f"{req['decision_deadline']} | budget {_m(req['budget_usd'])}",
        f"GOAL {req['objective']} on {req['success_event']}; unit value {_m(req['outcome_value_usd'])}; incentive "
        f"{_m(req['incentive_cost_usd'])} | SECONDARY {req['secondary_metric']} {req['secondary_operator']} "
        f"{req['secondary_limit_pct']:g}% | brief testing allowance {_m(b['brief']['testing_allowance_usd'])}",
        f"QUESTION: {req['question']}",
        "ELIGIBLE SCOPES: " + "; ".join(
            f"{s['scope_id']} {s.get('region') or ''} {s.get('country') or ''} {s.get('platform') or ''} "
            f"{s.get('language') or ''} cap {_m(s['max_spend_usd'])}".replace("  ", " ")
            for s in b["scopes"].values() if s["eligible"]),
    ]
    inel = [s["scope_id"] for s in b["scopes"].values() if not s["eligible"]]
    if inel:
        lines.append("INELIGIBLE SCOPES: " + ", ".join(inel))
    lines.append("PAIRS (code metrics at as_of):")
    lines += ["  " + _pair_line(b, e, notes) for e in b["entries"]]
    lines.append("BASELINE PLAN: " + (", ".join(f"{a['ad_variant_id']}|{a['scope']['scope_id']} "
                                                 f"{_m(a['allocation_usd'])}" for a in base["allocations"])
                                      or "fund nothing") + f"; unallocated {_m(base['unallocated'])}")
    ev = Evidence(b, req["case_id"])
    if b["comparisons"]:
        lines.append(ev._ab().replace("[ab_tests]", "A/B TESTS:"))
    if 0 < len(b["segments"]) <= 10:
        lines.append(ev._segments().replace("[segments]", "VIDEO SEGMENTS"))
    menu = ["brief", "limits"]
    if len(b["segments"]) > 10:
        menu.append("segments")
    menu += [f"creative:{a['ad_id']} ({'+'.join(m['kind'] for m in a['media']) or 'text'})" for a in b["ads"].values()]
    if b["peers"]:
        menu.append(f"peers ({len(b['peers'])} competitor ads)")
    menu.append("pair:<ad_id>|<scope_id> (per-delivery reports)")
    lines.append("EVIDENCE YOU MAY FETCH: " + "; ".join(menu))
    return "\n".join(lines)


class Evidence:
    """Code renders compact evidence sections on request; tracks what was shown for citations."""

    def __init__(self, b, case_id):
        self.b, self.case_id = b, case_id
        self.observations, self.segments_seen, self.ads_seen, self.calls = [], set(), set(), []

    def render(self, keys):
        out = []
        for k in keys[:8]:
            k = str(k).strip()
            self.calls.append(k)
            try:
                if k == "brief":
                    out.append(f"[brief {self.b['request']['campaign_id']}]\n{self.b['brief']['text'].strip()}")
                elif k == "limits":
                    out.append(self._limits())
                elif k.startswith("ab_tests"):
                    out.append(self._ab())
                elif k.startswith("segments"):
                    out.append(self._segments())
                elif k.startswith("creative:"):
                    out.append(self._creative(k.split(":", 1)[1].split()[0]))
                elif k.startswith("peers"):
                    out.append(self._peers())
                elif k.startswith("pair:"):
                    out.append(self._pair(*k.split(":", 1)[1].split()[0].split("|")))
                else:
                    out.append(f"[{k}] unknown section")
            except llm.LLMFatal:
                raise  # a daily cap stops the run cleanly; it must not be swallowed as a rendering error
            except Exception as e:  # a bad key never breaks the case
                out.append(f"[{k}] error: {type(e).__name__}: {e}")
        return "\n".join(out)

    def _limits(self):
        rows = []
        for (sid, ad), v in sorted(self.b["limits"].items()):
            for r in v["visible"]:
                state = "in force" if v["chosen"] and r["limit_id"] == v["chosen"]["limit_id"] else "earlier"
                rows.append(f"{r['limit_id']} {ad}|{sid} {_m(r['max_spend_usd'])} eff {r['effective_on']} {state}: "
                            f"\"{r['reason']}\"")
            rows += [f"{r['limit_id']} {ad}|{sid} {_m(r['max_spend_usd'])} eff {r['effective_on']} FUTURE: "
                     f"\"{r['reason']}\"" for r in v["future"]]
        return "[limits]\n" + ("\n".join(rows) or "none")

    def _ab(self):
        out = ["[ab_tests]"]
        for c in self.b["comparisons"]:
            out.append(f"{c['comparison_id']} {'completed' if c['completed'] else 'NOT completed by as_of'}")
            for arm_id, a in c["arms"].items():
                p = a["pool"]
                cpo = f"{p['spend'] / p['outcomes']:.2f}/outcome" if p["outcomes"] else "no outcomes"
                sec = (f"{p['numerator']}/{p['denominator']}={_r(p['rate_pct'])}%"
                       if p["secondary_status"] == "confirmed" else p["secondary_status"])
                out.append(f"  {arm_id} {'/'.join(a['ad_ids'])} in {'/'.join(a['scope_ids'])}: spend {_m(p['spend'])}, "
                           f"outcomes {p['outcomes']} ({p['outcome_status']}), {cpo}, secondary {sec}; "
                           f"changed: \"{a['changed_element']}\"; held fixed: \"{a['held_fixed']}\"; "
                           f"assignment: {a['assignment_method']}")
        return "\n".join(out)

    def _segments(self):
        ad_of = {d["delivery_id"]: d["ad_id"] for d in self.b["deliveries"]}
        out = ["[segments] (CTA per 100 playbacks at segment start, computed by code)"]
        for s in self.b["segments"]:
            self.segments_seen.add(s["segment_report_id"])
            rate = (f"{100 * s['cta_clicks'] / s['playbacks_at_start']:.2f}"
                    if s["cta_clicks"] is not None and s["playbacks_at_start"] else "n/a")
            out.append(f"{s['segment_report_id']} {ad_of.get(s['delivery_id'])} {s['delivery_id']} "
                       f"{label(s['segment_start_ms'])}–{label(s['segment_end_ms'])}: starts {s['playbacks_at_start']}, "
                       f"ends {s['playbacks_at_end']}, cta {s['cta_clicks']} ({rate}/100)")
        return "\n".join(out)

    def _creative(self, ad_id):
        ad = self.b["ads"].get(ad_id) or next((p["ad"] for p in self.b["peers"] if p["ad"]["ad_id"] == ad_id), None)
        if ad is None:
            return f"[creative:{ad_id}] not an ad of this campaign"
        self.ads_seen.add(ad_id)
        vis = describe_ad(ad, self.case_id)
        self.observations += vis["observations"]
        obs = " ".join(f"({o['at']}) {o['description']} Text: {' / '.join(o['on_screen_text']) or 'none'}."
                       for o in vis["observations"]) or "; ".join(vis["not_inspected"]) or "no media"
        return (f"[creative:{ad_id}] {ad['ad_source']} {ad['brand']}; media {'+'.join(m['kind'] for m in ad['media'])}\n"
                f"copy: \"{(ad['ad_copy'] or '').strip()}\"\ncta: \"{ad['cta'] or ''}\"\nvisual: {obs}")

    def _peers(self):
        out = ["[peers] (benchmarks only when goal, audience and window match)"]
        for p in self.b["peers"]:
            d, ad = p["delivery"] or {}, p["ad"]
            ev = ", ".join(f"{e} {r['count']}" for e, r in p["events"].items())
            out.append(f"{ad['ad_id']} {ad['brand']} in {d.get('region') or d.get('country')} {d.get('language') or ''}: "
                       f"copy \"{(ad['ad_copy'] or '').strip()[:160]}\" cta \"{ad['cta']}\"; spend {_m(d.get('spend_usd'))}; "
                       f"{ev}; same goal event {p['same_goal']}, same secondary {p['same_secondary_metric']}")
        return "\n".join(out)

    def _pair(self, ad_id, scope_id):
        from tools.delivery import funnel, latest_secondary
        req = self.b["request"]
        dels = [d for d in self.b["deliveries"] if d["ad_id"] == ad_id and d["scope_id"] == scope_id]
        if not dels:
            return f"[pair:{ad_id}|{scope_id}] no visible delivery"
        ids = [d["delivery_id"] for d in dels]
        out = [f"[pair:{ad_id}|{scope_id}]"]
        out += [f"{d['delivery_id']} {d['delivery_date']}: spend {_m(d['spend_usd'])}, impressions {d['impressions']}, "
                f"clicks {d['clicks']}" for d in dels]
        out += [f"{r['report_id']} {r['delivery_id']} {r['event']} ({r['stage']}): {r['count']} reported {r['reported_on']} "
                f"settles {r['settles_on']}; def \"{r['measurement_definition']}\"" for r in funnel(ids, req["as_of"]).values()]
        out += [f"{r['report_id']} {r['delivery_id']} {r['metric']}: {r['numerator']}/{r['denominator']} window "
                f"{r['window_days']}d settles {r['settles_on']}"
                for r in latest_secondary(ids, req["secondary_metric"], req["as_of"]).values()]
        return "\n".join(out)


# ----------------------------------------------------------------------------- vision: one cached description per ad
def describe_ad(ad, case_id):
    """Fixed frames per ad (images: up to 3 files; video: 3 frames across its length), described once and cached
    on disk by ad id, media bytes, vision model and prompt, so every case that inspects the ad reuses it."""
    import hashlib
    from config import CACHE_DIR, DATASET
    prompt = _prompt("vision")
    media = b"".join((DATASET / m["path"]).read_bytes() for m in ad["media"] if m["exists"])

    def cache_path(ep_id):
        ep = llm.endpoint(ep_id)
        h = hashlib.sha256(((ep.model if ep.provider == "groq" else ep.id) + prompt).encode())  # groq keys unchanged
        h.update(media)
        return CACHE_DIR / "vision" / f"{ad['ad_id']}-{h.hexdigest()[:16]}.json"

    for ep_id in llm.route("vision"):  # a description from any pool model is reused, whichever is live today
        if cache_path(ep_id).exists():
            return json.loads(cache_path(ep_id).read_text(encoding="utf-8"))
    try:
        model = llm.vision_endpoint()
    except llm.DailyCapReached:
        return {"observations": [], "not_inspected": ["every image-capable pool model is capped for today"]}
    path = cache_path(model)
    out, frames = {"observations": [], "not_inspected": []}, []
    for m in ad["media"]:
        if not m["exists"]:
            out["not_inspected"].append(f"{m['path']}: file missing")
        elif m["kind"] == "image":
            frames.append((m["path"], 0, m["path"].rsplit("/", 1)[-1]))
        else:
            dur = duration_ms(m["path"])
            frames += [(m["path"], t, label(t)) for t in (int(dur * 0.1), dur // 2, int(dur * 0.9))]
    frames = frames[:llm.max_images(model)]
    imgs, ok = [], []
    for p, t, lab in frames:
        try:
            imgs.append(data_url(frame(p, t)))
            ok.append((p, t, lab))
        except Exception as e:
            out["not_inspected"].append(f"{p} at {lab}: {e}")
    if imgs:
        content = [{"type": "text", "text": f"{len(imgs)} image(s) from one ad."}] + \
                  [{"type": "image_url", "image_url": {"url": u}} for u in imgs]
        try:
            msg, _, _ = llm.chat([{"role": "system", "content": prompt}, {"role": "user", "content": content}],
                                 model=model, purpose="vision", case_id=case_id,
                                 response_format={"type": "json_object"}, max_tokens=900)
        except llm.DailyCapReached:  # not cached: tomorrow's run describes the ad
            return {"observations": [], "not_inspected": ["every image-capable pool model is capped for today"]}
        try:
            parsed = json.loads(msg["content"]).get("frames", [])
        except (json.JSONDecodeError, AttributeError):
            parsed = []
        for i, (p, t, lab) in enumerate(ok):
            f = next((x for x in parsed if isinstance(x, dict) and x.get("frame") == i + 1), None)
            if f is None:
                out["not_inspected"].append(f"{p} at {lab}: no description returned")
                continue
            out["observations"].append({"ad_id": ad["ad_id"], "media": p, "at": lab,
                                        "description": str(f.get("description", ""))[:300],
                                        "on_screen_text": [str(x)[:120] for x in (f.get("on_screen_text") or [])][:6],
                                        "cta": f.get("cta")})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


# ----------------------------------------------------------------------------- the two-call investigation
def _parse_json(content):
    try:
        return json.loads(content or "")
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content or "", re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            return None


_ASKS_TEST = re.compile(r"(?<!stress-)\btest(s|ing)?\b(?!\s+drives?)|experiment|\barms?\b", re.I)
_ASKS_CREATIVE = re.compile(r"\b(rewrite|redesign|edit|new creative|creative brief|borrow|angle|framing|opening|"
                            r"timestamp|thumbnail|headline|caption|wording|visual|sentence|copy)\b", re.I)
_ASKS_READOUT = re.compile(r"completed|comparison|caused|lift|winner|result of the test", re.I)


def _missing_outputs(b, sub):
    """Kinds of output the question plainly asks for but the submission left empty."""
    q, need = b["request"]["question"], []
    asks_new = re.search(r"propose|design|recommend|suggest|next|follow-up|how would you test|what should", q, re.I)
    if _ASKS_TEST.search(q) and asks_new and not sub.get("proposed_tests"):
        need.append("proposed_tests (arms, what varies, what stays fixed, decision rule; stated prices as stated_terms)")
    if any(c["completed"] for c in b["comparisons"]) and _ASKS_READOUT.search(q) and not sub.get("analyzed_comparisons"):
        need.append("analyzed_comparisons for the completed A/B test(s) shown")
    if (_ASKS_CREATIVE.search(q) or sub.get("proposed_tests")) and not sub.get("creative_recommendations"):
        need.append("creative_recommendations citing a segment_id, a verbatim copy line or a visual detail")
    return need


def investigate(b, base, case_id, trace, model):
    """Call 1: the model reads the code overview and either submits or names the evidence it needs (once).
    Call 2: overview + requested evidence -> submission. No turn is replayed, so nothing is paid for twice."""
    ev = Evidence(b, case_id)
    system = _prompt("investigator")
    ov = overview_text(b, base)
    trace["overview_chars"] = len(ov)
    user = ov + "\n\nReply with JSON: {\"fetch\": [...]} to see evidence first (one chance), or {\"submission\": {...}}."
    calls = []

    def ask(content, purpose):
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        try:
            msg, usage, cached = llm.chat(msgs, model=model, purpose=purpose, case_id=case_id,
                                          response_format={"type": "json_object"}, max_tokens=2500,
                                          reasoning_effort=REASONING_EFFORT)
        except (llm.ToolUseFailed, llm.CacheMiss) as e:  # a replay miss stands for a call that failed (never cached)
            trace.setdefault("rejected_generations", []).append(f"{purpose}: {str(e)[:200]}")
            return None
        calls.append({"purpose": purpose, **usage, "cached": cached,
                      "est_prompt_parts": {"system_prompt": len(system) // 4, "overview": len(ov) // 4,
                                           "evidence": max(0, (len(content) - len(user)) // 4)}})
        return _parse_json(msg["content"])

    first = ask(user, "investigate:select")
    sub_raw = (first or {}).get("submission")
    evidence = ""
    if sub_raw is None and isinstance((first or {}).get("fetch"), list):
        keys = [k for k in first["fetch"] if not str(k).startswith("creative:")]
        keys += [k for k in first["fetch"] if str(k).startswith("creative:")][:3]  # vision is costly: 3 ads max
        evidence = ev.render(keys)
        trace["evidence_chars"] = len(evidence)
        second = ask(ov + "\n\nEVIDENCE:\n" + evidence[:16000] + "\n\nNow reply with JSON {\"submission\": {...}}.",
                     "investigate:submit")
        sub_raw = (second or {}).get("submission", second)
    need = _missing_outputs(b, sub_raw if isinstance(sub_raw, dict) else {})
    if need and isinstance(sub_raw, dict):
        trace["completion_request"] = need
        if any(n.startswith("creative") for n in need) and not ev.ads_seen:
            ads = [a for c in b["comparisons"] if c["completed"] for x in c["arms"].values() for a in x["ad_ids"]]
            ads += [a["ad_variant_id"] for a in base["allocations"]] + list(b["ads"])
            evidence += "\n" + ev.render([f"creative:{a}" for a in dict.fromkeys(ads) if a in b["ads"]][:2])
        extra = ask(ov + ("\n\nEVIDENCE:\n" + evidence[:16000] if evidence else "")
                    + f"\n\nYOUR SUBMISSION: {_j(sub_raw)}\nThe question also requires: {'; '.join(need)}. "
                      "Reply with JSON {\"submission\": {...}} containing only the missing lists.", "investigate:complete")
        add = (extra or {}).get("submission", extra) or {}
        if isinstance(add, dict):
            for k, v in add.items():
                if isinstance(v, list) and v and not sub_raw.get(k):
                    sub_raw[k] = v
    trace["fetched"] = ev.calls
    trace["calls"] = calls
    if not isinstance(sub_raw, dict):
        trace["fallback"] = "no parsable submission"
        return None, ev
    try:
        sub = Submission.model_validate(sub_raw)
    except ValidationError as e:
        # keep the valid parts: validate list by list, drop malformed items, and log them
        clean, bad = {}, []
        for k, v in sub_raw.items():
            try:
                Submission.model_validate({k: v})
                clean[k] = v
            except ValidationError:
                if isinstance(v, list):
                    keep = []
                    for item in v:
                        try:
                            Submission.model_validate({k: [item]})
                            keep.append(item)
                        except ValidationError:
                            bad.append({"field": k, "item": item})
                    clean[k] = keep
        trace["malformed_items"] = bad
        sub = Submission.model_validate(clean)
    if sub.injection_flags:
        trace["injection_flags_model"] = sub.injection_flags
    return sub, ev


# ----------------------------------------------------------------------------- verification of directives
def _seen(detail, observations, ad_id=None):
    """Ad id whose cached observation backs a visual detail, else None. Backed = the detail is in one observation
    verbatim, or 80% of its content words are in it (paraphrase is allowed, invention is not). With ad_id, only that
    ad's own observations count: a detail seen on another ad is not evidence about this one."""
    words = [w for w in re.findall(r"[a-z0-9']+", norm(detail)) if len(w) > 3]
    for o in observations:
        if ad_id and o.get("ad_id") != ad_id:
            continue
        text = norm(f"{o['description']} {' '.join(o['on_screen_text'])} {o.get('cta') or ''}")
        if norm(detail) in text or (words and sum(w in text for w in words) >= 0.8 * len(words)):
            return o.get("ad_id")
    return None


def verify_submission(sub, b, ev):
    src = sources(b)
    req = b["request"]
    year = int(req["as_of"][:4])
    kept = {"terms": [], "holds": [], "excludes": [], "priority": [], "caveats": [], "creative": [],
            "analyzed": [], "proposed": []}
    dropped = []
    scope_ids = set(b["scopes"])
    ad_ids = set(b["ads"])
    limit_pair = {r["limit_id"]: (r["scope_id"], r["ad_id"]) for v in b["limits"].values()
                  for r in v["visible"] + v["future"]}

    def quote_ok(item, kind, only=None):
        if item.source_id not in src or (only and item.source_id not in only):
            dropped.append({"kind": kind, "item": item.model_dump(), "why": f"unknown or disallowed source "
                                                                            f"{item.source_id}"})
            return False
        if not verify(item.quote, src[item.source_id]):
            looks_json = bool(re.search(r'"\w+"\s*:', item.quote))
            dropped.append({"kind": kind, "item": item.model_dump(),
                            "why": "quoted tool output, not source text" if looks_json else "quote not found in source"})
            return False
        return True

    for t in sub.stated_terms:
        if not quote_ok(t, "stated_term"):
            continue
        value, why = parse(t.role, t.quote, year)
        if value is None:
            dropped.append({"kind": "stated_term", "item": t.model_dump(), "why": why})
            continue
        kept["terms"].append({"role": t.role, "value": value, "source_id": t.source_id, "quote": t.quote,
                              "applies_to": t.applies_to, "pair": limit_pair.get(t.source_id)})
    for h in sub.holds:
        if (h.scope_id == "all" or h.scope_id in scope_ids) and quote_ok(h, "hold", only={req["case_id"]}):
            kept["holds"].append(h.model_dump())
        elif h.scope_id != "all" and h.scope_id not in scope_ids:
            dropped.append({"kind": "hold", "item": h.model_dump(), "why": "scope not in this case"})
    for x in sub.excludes:
        if x.ad_id in ad_ids and (x.scope_id is None or x.scope_id in scope_ids) and quote_ok(x, "exclude"):
            kept["excludes"].append(x.model_dump())
        elif not (x.ad_id in ad_ids and (x.scope_id is None or x.scope_id in scope_ids)):
            dropped.append({"kind": "exclude", "item": x.model_dump(), "why": "ad or scope not in this case"})
    for p in sub.priority:
        if p.scope_id in scope_ids and (p.ad_id is None or p.ad_id in ad_ids) and quote_ok(p, "priority"):
            # a booking order must come from the text: the quote names the ad it puts first, or (kept for the
            # scope only) the scope's id or place; otherwise it is the model's own pick and code ranks instead
            item, q = p.model_dump(), norm(p.quote)
            place = norm(b["scopes"][p.scope_id].get("region") or "")
            last = place.split()[-1] if place else ""  # "London" names "Greater London"
            names_scope = p.scope_id in q or (len(place) > 3 and place in q) or \
                (len(last) >= 5 and re.search(rf"\b{re.escape(last)}\b", q) is not None)
            if p.ad_id and not re.search(rf"\b{re.escape(p.ad_id)}\b", q):
                if not names_scope:
                    dropped.append({"kind": "priority", "item": item, "why": "quote does not name the ad or scope"})
                    continue
                dropped.append({"kind": "priority", "item": item,
                                "why": "quote names the scope, not the ad: kept as a scope priority"})
                item = {**item, "ad_id": None}
            elif not p.ad_id and not names_scope:
                dropped.append({"kind": "priority", "item": item, "why": "quote does not name the scope"})
                continue
            kept["priority"].append(item)
        elif not (p.scope_id in scope_ids):
            dropped.append({"kind": "priority", "item": p.model_dump(), "why": "scope not in this case"})
    for c in sub.caveats:
        if c.quote and not (c.source_id in src and verify(c.quote, src[c.source_id])):
            dropped.append({"kind": "caveat", "item": c.model_dump(), "why": "quote not found in source"})
            continue
        kept["caveats"].append(c.model_dump())

    seg = {s["segment_report_id"]: s for s in b["segments"]}
    for r in sub.creative_recommendations:
        if r.ad_variant_id is not None and r.ad_variant_id not in ad_ids:
            dropped.append({"kind": "creative", "item": r.model_dump(), "why": "ad not a client ad of this campaign"})
            continue
        ref, source, how = None, r.ad_variant_id, None
        ad = b["ads"].get(r.ad_variant_id or "")
        s_ = seg.get(r.segment_id or "")
        if s_ is not None:
            ref, source, how = f"{label(s_['segment_start_ms'])}–{label(s_['segment_end_ms'])}", s_["segment_report_id"], "segment"
        elif ad and r.copy_quote and verify(r.copy_quote, f"{ad['ad_copy'] or ''}\n{ad['cta'] or ''}"):
            ref, how = r.copy_quote.strip(), "copy_line"
        elif r.image_detail and (seen_on := _seen(r.image_detail, ev.observations, r.ad_variant_id)):
            ref, source, how = r.image_detail.strip(), seen_on, "image_detail"  # source: the ad the cache shows it on
        elif r.reference_kind != "none" or r.segment_id or r.copy_quote or r.image_detail:
            why = (f"visual detail is not in the cached description of {r.ad_variant_id}"
                   if r.image_detail and r.ad_variant_id and _seen(r.image_detail, ev.observations) else
                   "no cited evidence verified (segment, copy line or seen visual detail)")
            dropped.append({"kind": "creative", "item": r.model_dump(), "why": why})
            continue
        if ref is None:  # nothing specific in the cache behind it: a vague recommendation is dropped, not kept
            dropped.append({"kind": "creative", "item": r.model_dump(),
                            "why": "cites no timestamp, copy line or cached visual detail"})
            continue
        kept["creative"].append({"rec": r, "reference": ref, "source_id": source})

    done = {c["comparison_id"]: c for c in b["comparisons"] if c["completed"]}
    for a in sub.analyzed_comparisons:
        c = done.get(a.comparison_id)
        if c is None:
            dropped.append({"kind": "analyzed", "item": a.model_dump(), "why": "not a completed comparison here"})
            continue
        changed = " ".join(x["changed_element"] for x in c["arms"].values())
        multi = bool(re.search(r"\bboth\b|\bseveral\b|\bas well as\b|\balso changed\b", changed, re.I))
        isolated = a.isolates_single_element and not multi
        if a.isolates_single_element and multi:
            dropped.append({"kind": "element_credit", "item": a.credited_element,
                            "why": "comparison changed several elements; element credit removed"})
        kept["analyzed"].append({"a": a, "c": c, "isolated": isolated})
    for t in sub.proposed_tests:
        if 2 <= len(t.arms) <= 4:
            kept["proposed"].append(t)
        else:
            dropped.append({"kind": "proposed_test", "item": t.model_dump(), "why": f"{len(t.arms)} arms"})
    return kept, dropped


# ----------------------------------------------------------------------------- assembling the plan
_PRICE_RULES = (
    ("arm_price_each", re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?(?:\s+of\s+media)?\s+(?:for\s+each|per|each)\s+arm", re.I)),
    ("arm_price_each", re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?-per-arm", re.I)),
    ("one_time_fee", re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s+once\b", re.I)),
    ("one_time_fee", re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s+(?:one-time|setup)\s+fee", re.I)),
)


def code_price_terms(b):
    """Prices code can read from the text with no judgment (a dollar amount per arm, a dollar amount charged once).
    Used only when the model supplied none; each is tagged source=code_regex in the trace."""
    out, year = [], int(b["request"]["as_of"][:4])
    texts = [(b["request"]["case_id"], b["request"]["question"])]
    texts += [(r["limit_id"], r["reason"] or "") for v in b["limits"].values() for r in v["visible"]]
    for sid, text in texts:
        for role, rx in _PRICE_RULES:
            for m in rx.finditer(text):
                value, _ = parse(role, m.group(0), year)
                if value is not None and not any(t["role"] == role and t["value"] == value for t in out):
                    out.append({"role": role, "value": value, "source_id": sid, "quote": m.group(0),
                                "applies_to": None, "pair": None, "origin": "code_regex"})
    return out


_DATE = r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|20\d\d-\d\d-\d\d)"
_NUMW = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
_TIME_RULES = (  # (role, pattern, where): read only what the text states; never inferred
    ("result_needed_by", re.compile(rf"\b(?:result|review|readout|settle[sd]?)\b[^.]{{0,40}}?\b(?:by|on|before)\s+{_DATE}", re.I), "question"),
    ("test_start_date", re.compile(rf"\b(?:start(?:s|ing)?(?:\s+on)?|begins)\s+{_DATE}", re.I), "limits"),
    ("review_days", re.compile(rf"\ballow\s+{_NUMW}\s+(?:more\s+)?days?\s+after\s+delivery", re.I), "limits"),
    ("sample_per_arm", re.compile(r"\b(?:takes|needs|requires)\s+\d+\s+(?:[a-z]+\s+){0,3}?(?:per|each)\s+arm", re.I), "limits"),
    ("daily_assignment_per_arm", re.compile(r"\b\d+\s+per\s+arm\s+(?:per|each)\s+day", re.I), "limits"),
    ("available_per_arm", re.compile(r"\b\d+\s+available\s+per\s+arm", re.I), "limits"),
)
_TEST_PRICE_ROLES = ("arm_price_each", "test_total_price", "one_time_fee")


def code_test_terms(b, terms):
    """Proposed-test terms code reads from the request and the visible limit records (DESIGN.md 6.4).
    Prices: code's reading replaces the model's when each price role has one unambiguous value (code owns numbers).
    Timing: fills only roles the model did not supply. Several values for a role are resolved by the sentence that
    holds the slot the model picked (its verified sample/price quote); otherwise the role is left out.
    Returns (terms, notes)."""
    year = int(b["request"]["as_of"][:4])
    lim = [(r["limit_id"], r["reason"] or "") for v in b["limits"].values() for r in v["visible"]]
    lim = list(dict(lim).items())  # one entry per limit record
    sents = lambda t: re.split(r"(?<=[.!?])\s+", t)  # noqa: E731
    found = {}
    for role, rx, where in _TIME_RULES:
        texts = [(b["request"]["case_id"], b["request"]["question"])] if where == "question" else lim
        for sid, text in texts:
            for sen in sents(text):
                for m in rx.finditer(sen):
                    v, _ = parse(role, m.group(0), year)
                    if v is not None:
                        found.setdefault(role, []).append({"role": role, "value": v, "source_id": sid, "quote": m.group(0),
                                                           "sentence": sen, "applies_to": None, "pair": None,
                                                           "origin": "code_regex"})
    model_quotes = [norm(t.get("quote") or "") for t in terms if t.get("origin") != "code_regex" and t.get("quote")]
    notes, out = [], [t for t in terms]
    have = {t["role"] for t in terms}
    for role, cands in found.items():
        if role in have:
            continue
        vals = {str(c["value"]) for c in cands}
        if len(vals) > 1:
            cands = [c for c in cands if any(q and q in norm(c["sentence"]) for q in model_quotes)]
            vals = {str(c["value"]) for c in cands}
        if len(vals) == 1:
            out.append({k: v for k, v in cands[0].items() if k != "sentence"})
        else:
            notes.append(f"{role}: several values in the text and no chosen slot to pick one")
    prices = code_price_terms(b)
    by_role = {r: {t["value"] for t in prices if t["role"] == r} for r in _TEST_PRICE_ROLES}
    if prices and all(len(v) <= 1 for v in by_role.values()):
        got, qs = {t["role"] for t in prices}, [norm(t["quote"]) for t in prices]
        # replaced: the roles code read, and any model price quoting the same words under another role (a per-arm
        # price taken as the total); a model price of another role from other words stays
        same = lambda t: t["role"] in got or (t["role"] in _TEST_PRICE_ROLES and any(  # noqa: E731
            q and (q in norm(t.get("quote") or "") or norm(t.get("quote") or "") in q) for q in qs if norm(t.get("quote") or "")))
        replaced = [t for t in out if same(t)]
        out = [t for t in out if not same(t)] + prices
        if replaced and {(t["role"], t["value"]) for t in replaced} != {(t["role"], t["value"]) for t in prices}:
            notes.append(f"price terms read by code replace the model's: {[(t['role'], t['value']) for t in replaced]}")
    return out, notes


def directives_from(kept, b):
    d = {"hold_all": any(h["scope_id"] == "all" for h in kept["holds"]),
         "hold_scopes": {h["scope_id"] for h in kept["holds"] if h["scope_id"] != "all"},
         "exclude": set(), "priority": [], "indivisible": {}}
    # best-ranked first, so a scope-level priority orders scopes but keeps the metric's order inside the scope
    ranked = sorted(b["entries"], key=lambda e: -(e["_"]["rank_key"] if e["_"]["rank_key"] is not None else -1e18))
    pairs = [(e["ad_variant_id"], e["scope"]["scope_id"]) for e in ranked]
    for x in kept["excludes"]:
        d["exclude"] |= {p for p in pairs if p[0] == x["ad_id"] and (x["scope_id"] in (None, p[1]))}
    for p in kept["priority"]:
        d["priority"] += [q for q in pairs if q[1] == p["scope_id"] and p["ad_id"] in (None, q[0])
                          and q not in d["priority"]]
    for t in kept["terms"]:
        if t["role"] == "indivisible_block_usd" and t["pair"]:
            sid, ad = t["pair"]
            d["indivisible"][(ad, sid)] = t["value"]
    return d


_SIGNED_UV = re.compile(r"[^.]*\bcontribution is \$\s?\d[\d,]*(?:\.\d+)? per qualifying [^.]*\.", re.I)


def signed_contribution_terms(b, kept):
    """Code-side backstop for a missed text unit value: a net_value request with no unit value in data, and a pair
    whose ad-limit record in force (visible at as_of) states exactly one signed 'Contribution is $X per qualifying ...'
    sentence. The sentence is the quote; the record is the source; the value is parsed by code."""
    req = b["request"]
    if req["objective"] != "net_value" or req["outcome_value_usd"] is not None:
        return []
    have = {t["applies_to"] or (t["pair"] or [None, None])[1] for t in kept["terms"] if t["role"] == "unit_value"}
    found = []
    for (sid, ad), lim in sorted(b["limits"].items()):
        rec = (lim or {}).get("chosen")
        if ad in have or not rec or ad not in b["ads"]:
            continue
        hits = _SIGNED_UV.findall(rec.get("reason") or "")
        if len(hits) != 1:
            continue
        quote = hits[0].strip()
        vals = re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)", quote)
        if len(vals) != 1:
            continue
        found.append({"role": "unit_value", "value": float(vals[0].replace(",", "")), "source_id": rec["limit_id"],
                      "quote": quote, "applies_to": ad, "pair": [sid, ad], "found_by": "code"})
        have.add(ad)
    # the request itself, when it states a signed dollar contribution for each ad
    for sent in re.split(r"(?<=\.)\s+", b["request"].get("question") or ""):
        if not re.search(r"\bsigned contribution\b", sent, re.I) or \
                any(d > req["as_of"] for d in re.findall(r"\b20\d\d-\d\d-\d\d\b", sent)):
            continue  # not a signed term, or a term not yet in effect at as_of
        for m in _REQ_UV.finditer(sent):
            ad = m.group(2)
            if ad in have or ad not in b["ads"]:
                continue
            found.append({"role": "unit_value", "value": float(m.group(1).replace(",", "")),
                          "source_id": req["case_id"], "quote": m.group(0), "applies_to": ad, "pair": None,
                          "found_by": "code"})
            have.add(ad)
    return found


_REQ_UV = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)(?: per qualifying \w+)? for (ad_\d+)\b")


def _unit_values(kept, b):
    vals = {}
    for t in kept["terms"]:
        if t["role"] != "unit_value":
            continue
        target = t["applies_to"] or (t["pair"][1] if t["pair"] else None)
        if target in b["ads"]:
            vals[target] = t["value"]
        elif target is None:
            for ad in b["ads"]:
                vals.setdefault(ad, t["value"])
    return vals


def _arm_finding(c, req):
    parts = []
    for arm_id, a in c["arms"].items():
        p = a["pool"]
        ads = "/".join(a["ad_ids"])
        if p["outcome_status"] != "confirmed":
            parts.append(f"{arm_id} ({ads}) outcomes {p['outcome_status']}")
            continue
        cpo = f"${p['spend'] / p['outcomes']:.2f} per outcome" if p["outcomes"] else "no outcomes"
        txt = f"{arm_id} ({ads}): ${p['spend']:.2f} spend, {p['outcomes']} outcomes, {cpo}"
        if p["secondary_status"] == "confirmed":
            ok = (p["rate_pct"] <= req["secondary_limit_pct"]) if req["secondary_operator"] == "<=" \
                else (p["rate_pct"] >= req["secondary_limit_pct"])
            txt += (f"; {req['secondary_metric'].replace('_', ' ')} {p['numerator']} of {p['denominator']} = "
                    f"{p['rate_pct']:.2f}% ({'meets' if ok else 'misses'} the {req['secondary_limit_pct']:g}% limit)")
        else:
            txt += f"; secondary {p['secondary_status']}"
        parts.append(txt)
    return ". ".join(parts) + "."


_PRIMARY_WORDS = {"cost_per_outcome": r"\bcost per\b", "net_value": r"\bnet value\b",
                  "max_confirmed_outcomes": r"\boutcomes?\b"}


def _default_rule(req):
    op = "at or below" if req["secondary_operator"] == "<=" else "at or above"
    goal = {"cost_per_outcome": "lowers cost per qualifying outcome", "net_value": "raises net value per dollar",
            "max_confirmed_outcomes": "raises confirmed outcomes per dollar"}[req["objective"]]
    return (f"Switch if the change {goal} and {req['secondary_metric'].replace('_', ' ')} stays {op} "
            f"{req['secondary_limit_pct']:g}% after both arms settle.")


def required_facts(kept_outputs, b, res):
    req, facts = b["request"], {}
    want = set(kept_outputs)
    for e in b["entries"]:
        p, key = e["_"]["pool"], f"{e['ad_variant_id']}|{e['scope']['scope_id']}"
        if "tolerable_count" in want and p["denominator"]:
            facts.setdefault("tolerable_count", {})[key] = {
                "max_count_within_limit": tolerable_count(p["denominator"], req["secondary_operator"],
                                                          req["secondary_limit_pct"]),
                "reviewed": p["denominator"], "observed": p["numerator"]}
        if "per_100_spend" in want and p["outcomes"] is not None and p["spend"]:
            facts.setdefault("outcomes_per_100_usd", {})[key] = round(100 * p["outcomes"] / p["spend"], 2)
        if ("net_per_dollar" in want or req["objective"] == "net_value") and e["primary"]["value"] is not None \
                and req["objective"] == "net_value" and p["spend"]:
            facts.setdefault("net_per_dollar", {})[key] = round(e["primary"]["value"] / p["spend"], 2)
        if "impact_if_one_reversed" in want and e["_"]["unit_value"] is not None:
            facts.setdefault("impact_if_one_reversed_usd", {})[key] = e["_"]["unit_value"]
    if "order_of_booking" in want:
        facts["booking_order"] = [f"{a['ad_variant_id']}|{a['scope']['scope_id']}" for a in res["allocations"]]
    return facts


# ----------------------------------------------------------------------------- code-built recovery (no model call)
_MEASURE = {"cost_per_outcome": "cost per outcome", "net_value": "net value per dollar spent",
            "max_confirmed_outcomes": "confirmed outcomes per dollar spent"}


def _score(e, req):
    """Higher is better, by the request's own ranking key; None when the row has no confirmed figure."""
    v, spend = e["primary"]["value"], e["_"]["pool"]["spend"]
    if v is None or e["primary"].get("status") != "confirmed":
        return None
    if req["objective"] == "cost_per_outcome":
        return -v
    return v / spend if spend else None  # net_value: net per $; max_confirmed_outcomes: outcomes per $


def _shown(e, req):
    v, spend = e["primary"]["value"], e["_"]["pool"]["spend"]
    where = f"in {e['scope']['scope_id']}"
    if req["objective"] == "cost_per_outcome":
        return f"${v:.2f} per outcome {where}"
    if req["objective"] == "net_value":
        return f"${v:,.2f} net on ${spend:,.2f} spend {where}"
    return f"{v:g} confirmed outcomes on ${spend:,.2f} spend {where}"


def _standing(ad_id, b):
    """One sentence placing this ad against the best other ad, on the request's measure, from the row's numbers.
    Returns (sentence, mode): "keep" when it strictly leads (or is the only measured ad) and does not miss the limit,
    "rework" when it trails or misses the limit, "control" when it ties or has no confirmed figure."""
    req, measure = b["request"], _MEASURE[b["request"]["objective"]]
    best = {}
    for e in b["entries"]:
        s = _score(e, req)
        if s is not None and (e["ad_variant_id"] not in best or s > best[e["ad_variant_id"]][0]):
            best[e["ad_variant_id"]] = (s, e)
    if ad_id not in best:
        return f"{ad_id} has no confirmed {measure} by the {req['as_of']} cutoff.", "control"
    s, e = best[ad_id]
    lim, misses = "", e["secondary"]["value"] is not None and e["secondary"]["meets_limit"] is False
    if e["secondary"]["value"] is not None:
        lim = (f"; it {'meets' if e['secondary']['meets_limit'] else 'misses'} the "
               f"{req['secondary_limit_pct']:g}% {req['secondary_metric'].replace('_', ' ')} limit")
    others = sorted(((s2, e2) for a, (s2, e2) in best.items() if a != ad_id), key=lambda x: -x[0])
    if not others:
        return (f"{ad_id} is the only ad here with a confirmed {measure} ({_shown(e, req)}){lim}.",
                "rework" if misses else "keep")
    s2, e2 = others[0]
    if s == s2:
        return (f"{ad_id} ties {e2['ad_variant_id']} on {measure} ({_shown(e, req)} vs {_shown(e2, req)}){lim}.",
                "rework" if misses else "control")
    word = "leads" if s > s2 else "trails"
    return (f"{ad_id} {word} {e2['ad_variant_id']} on {measure} ({_shown(e, req)} vs {_shown(e2, req)}){lim}.",
            "keep" if s > s2 and not misses else "rework")


def _first_line(copy):
    """The ad's opening line, verbatim: first line, then first sentence within it."""
    line = next((x.strip() for x in (copy or "").splitlines() if x.strip()), "")
    m = re.match(r"(.+?[.!?])(\s|$)", line)
    return (m.group(1) if m else line)[:160].strip()


def code_creative(ad_id, b, ev):
    """A creative recommendation built only from this ad's own facts: its measured video segments, its verbatim
    opening copy line, or a detail from its own cached vision description, plus its standing on the request's
    measure. None when the ad has none of these."""
    ad = b["ads"].get(ad_id)
    if ad is None:
        return None
    standing, mode = _standing(ad_id, b)
    keep = mode != "rework"  # segments: a control keeps its strongest segment as the baseline
    ad_dels = {d["delivery_id"] for d in b["deliveries"] if d["ad_id"] == ad_id}
    segs = sorted(((100 * s["cta_clicks"] / s["playbacks_at_start"], s["segment_report_id"], s) for s in b["segments"]
                   if s["delivery_id"] in ad_dels and s["cta_clicks"] is not None and s["playbacks_at_start"]),
                  key=lambda x: (x[0], x[1]))
    if len(segs) >= 2 and segs[0][0] != segs[-1][0]:
        (r_lo, _, lo), (r_hi, _, hi) = segs[0], segs[-1]
        pick, other, rp, ro = (hi, lo, r_hi, r_lo) if keep else (lo, hi, r_lo, r_hi)
        win = lambda s: f"{label(s['segment_start_ms'])}–{label(s['segment_end_ms'])}"  # noqa: E731
        return {"ad_variant_id": ad_id, "element": f"video segment {win(pick)}",
                "proposed_change": (f"{'Keep' if keep else 'Rework'} the {win(pick)} segment: it has the "
                                    f"{'highest' if keep else 'lowest'} CTA rate of this ad's measured segments "
                                    f"({rp:.2f} clicks per 100 playbacks at segment start vs {ro:.2f} for {win(other)})."),
                "reason": standing, "reference": win(pick), "source_id": pick["segment_report_id"]}
    line = _first_line(ad["ad_copy"])
    if len(line) >= 12 and verify(line, f"{ad['ad_copy'] or ''}\n{ad['cta'] or ''}"):
        return {"ad_variant_id": ad_id, "element": "opening copy line",
                "proposed_change": {"keep": "Keep this opening line unchanged in the next variant.",
                                    "control": "Use this opening line as the control in any copy test; this ad has no "
                                               "lead on the request's measure to credit to it yet.",
                                    "rework": "Rewrite this opening line and test it against the current one before "
                                              "adding spend."}[mode],
                "reason": standing, "reference": line, "source_id": ad_id}
    obs = [o for o in ev.observations if o.get("ad_id") == ad_id]  # this ad's own cache entry only
    if obs:
        detail = next((t for o in obs for t in o["on_screen_text"] if len(t) >= 8), None) or \
            re.split(r"(?<=[.!?])\s", obs[0]["description"].strip())[0]
        if _seen(detail, obs, ad_id):
            return {"ad_variant_id": ad_id, "element": f"visual ({obs[0]['at']})",
                    "proposed_change": {"keep": "Keep this visual in the next variant.",
                                        "control": "Use this visual as the control in any creative test; this ad has "
                                                   "no lead on the request's measure to credit to it yet.",
                                        "rework": "Replace this visual and test it against the current one before "
                                                  "adding spend."}[mode],
                    "reason": standing, "reference": detail, "source_id": ad_id}
    return None


def _winner(c, req):
    """One sentence naming the winning arm on the request's measure, from the arms' recomputed numbers."""
    arms = list(c["arms"].items())
    pend = [f"{i} outcomes are {a['pool']['outcome_status']}" for i, a in arms if a["pool"]["outcome_status"] != "confirmed"]
    if pend:
        return "No winner yet: " + "; ".join(pend) + "."
    per = {i: (a["pool"]["spend"] / a["pool"]["outcomes"] if a["pool"]["outcomes"] else None) for i, a in arms}
    if req["objective"] == "max_confirmed_outcomes":
        key = {i: (a["pool"]["outcomes"] / a["pool"]["spend"] if a["pool"]["spend"] else 0) for i, a in arms}
        show = {i: f"{a['pool']['outcomes']} on ${a['pool']['spend']:.2f}" for i, a in arms}
        measure, lead = "confirmed outcomes for the spend", ""
    else:
        key = {i: (-per[i] if per[i] is not None else float("-inf")) for i, _ in arms}
        show = {i: (f"${per[i]:.2f}" if per[i] is not None else "no outcomes") for i, _ in arms}
        measure = "cost per outcome"
        lead = ("The request ranks by net value, which the arms do not record; on cost per outcome, "
                if req["objective"] == "net_value" else "")
    order = sorted(arms, key=lambda x: -key[x[0]])
    (w, wa), (r, _) = order[0], order[1]
    ads = "/".join(wa["ad_ids"])
    if show[w] == show[r]:
        return f"{lead}The arms tie on {measure} ({show[w]})."
    txt = f"{lead}{w} ({ads}) wins on {measure} ({show[w]} vs {show[r]})"
    p = wa["pool"]
    if p["secondary_status"] != "confirmed":
        return txt + f", but its {req['secondary_metric'].replace('_', ' ')} is {p['secondary_status']}."
    ok = lambda q: (q["rate_pct"] <= req["secondary_limit_pct"]) if req["secondary_operator"] == "<=" \
        else (q["rate_pct"] >= req["secondary_limit_pct"])  # noqa: E731
    if ok(p):
        return txt + f" and meets the {req['secondary_limit_pct']:g}% limit."
    meet = [i for i, a in order[1:] if a["pool"]["secondary_status"] == "confirmed" and ok(a["pool"])]
    return txt + f", but misses the {req['secondary_limit_pct']:g}% limit" + \
        (f"; {meet[0]} is the arm that meets it." if meet else ".")


def _varied_held(c):
    """What changed and what was held fixed, as verbatim sentences of the recorded test description."""
    ch = next((a["changed_element"] for a in c["arms"].values() if "contains the change." in a["changed_element"]),
              next(iter(c["arms"].values()))["changed_element"])
    tail = ch.split("contains the change.", 1)[-1].strip()
    varied = [s.strip() for s in re.split(r"(?<=[.!?”])\s+", tail) if s.strip()] or [tail]
    hf = next(iter(c["arms"].values()))["held_fixed"]
    m = re.match(r"Both arms shared (.+?)\.(\s|$)", hf)
    held = [x.strip() for x in re.split(r",\s+(?:and\s+)?", m.group(1))] if m else [re.split(r"(?<=\.)\s", hf)[0]]
    return varied, held


def recover(plan, b, ev, dropped, trace):
    """After the rationale is written (so every model request is unchanged): fill a creative cell that verification
    emptied, add the two missing completed tests, and name the winner in each completed-test finding. Code-built
    from the row's own data only; allocations are never touched."""
    req, added = b["request"], {}
    if not plan["creative_recommendations"] and any(d["kind"] == "creative" for d in dropped):
        targets = [d["item"].get("ad_variant_id") for d in dropped if d["kind"] == "creative"]
        targets = [a for a in dict.fromkeys(targets) if a in b["ads"]]
        if not targets:  # the dropped ideas named no client ad: use the best-ranked client ad
            ranked = sorted((e for e in b["entries"] if _score(e, req) is not None and e["ad_variant_id"] in b["ads"]),
                            key=lambda e: -_score(e, req))
            targets = [ranked[0]["ad_variant_id"]] if ranked else []
        recs = [r for a in targets[:2] if (r := code_creative(a, b, ev))]
        plan["creative_recommendations"] = recs
        added["creative"] = [f"{r['ad_variant_id']}: {r['element']} ({r['source_id']})" for r in recs] or \
            ["none: no segment, copy line or own cached visual for the targeted ads"]
    have = {c["comparison_id"] for c in plan["comparisons"] if c["status"] == "analyzed"}
    for c in b["comparisons"]:
        if c["completed"] and c["comparison_id"] not in have:
            varied, held = _varied_held(c)
            plan["comparisons"].insert(0, {"status": "analyzed", "comparison_id": c["comparison_id"],
                                           "arms": list(c["arms"]), "varied": varied, "held_fixed": held,
                                           "finding": _arm_finding(c, req)})
            added.setdefault("comparisons_built", []).append(c["comparison_id"])
    done = {c["comparison_id"]: c for c in b["comparisons"] if c["completed"]}
    for c in plan["comparisons"]:
        if c["status"] == "analyzed" and c["comparison_id"] in done and "wins on" not in c["finding"] \
                and "No winner yet" not in c["finding"] and "tie on" not in c["finding"]:
            c["finding"] = c["finding"].rstrip() + " " + _winner(done[c["comparison_id"]], req)
            added.setdefault("winner_named", []).append(c["comparison_id"])
    if added:
        used = {"segments": {c["source_id"] for c in plan["creative_recommendations"]
                             if (c.get("source_id") or "").startswith("video-")} | ev.segments_seen,
                "ads": ev.ads_seen | {c["ad_variant_id"] for c in plan["creative_recommendations"] if c["ad_variant_id"]},
                "comparisons": {c["comparison_id"] for c in plan["comparisons"] if c["comparison_id"]},
                "limits": {r["source_id"] for r in plan["evidence_refs"] if r["source_id"].startswith("ad-limit")}}
        plan["evidence_refs"] = evidence_refs(b, plan["_alloc"], used)
        trace["code_recovery"] = added


def build(b, sub, ev, trace, model):
    req = b["request"]
    kept, dropped = verify_submission(sub, b, ev)
    backstop = signed_contribution_terms(b, kept)
    if backstop:
        kept["terms"] += backstop
        trace["unit_values_found_by_code"] = [f"{t['applies_to']}: ${t['value']:g} ({t['source_id']})" for t in backstop]
    trace["dropped_directives"] = dropped
    trace["verified_terms"] = kept["terms"]
    uv = _unit_values(kept, b)
    if uv and req["objective"] == "net_value" and req["outcome_value_usd"] is None:
        b = gather(req, unit_values=uv)  # recompute metrics with verified unit values
    d = directives_from(kept, b)
    trace["directives_applied"] = {k: sorted(v) if isinstance(v, set) else v for k, v in d.items()
                                   if k != "indivisible"} | {"indivisible": {f"{k[0]}|{k[1]}": v
                                                                             for k, v in d["indivisible"].items()}}
    res = allocate(req, b["entries"], b["scopes"], b["limits"], d)

    comparisons = []
    for x in kept["analyzed"]:
        a, c = x["a"], x["c"]
        credit = (f" The test isolates {a.credited_element}, so the result can be credited to it."
                  if x["isolated"] and a.credited_element else
                  " Several things changed between arms, so the result compares the full ads, not one element."
                  if not x["isolated"] else "")
        comparisons.append({"status": "analyzed", "comparison_id": c["comparison_id"], "arms": list(c["arms"]),
                            "varied": a.varied, "held_fixed": a.held_fixed,
                            "finding": _arm_finding(c, req) + credit, "_interpretation": a.interpretation})
    terms = kept["terms"]
    if kept["proposed"]:
        terms, notes = code_test_terms(b, terms)
        trace["code_test_terms"] = [t for t in terms if t.get("origin") == "code_regex"]
        if notes:
            trace.setdefault("feasibility_notes", []).extend(notes)
    for t in kept["proposed"]:
        entry = {"status": "proposed", "comparison_id": None, "arms": t.arms, "varied": t.varied,
                 "held_fixed": t.held_fixed, "decision_rule": t.decision_rule}
        feas, notes = test_feasibility(terms, req, res["unallocated"], b["brief"], len(t.arms))
        entry.update(feas)
        if notes:
            trace.setdefault("feasibility_notes", []).extend(notes)
        comparisons.append(entry)

    creative = []
    for x in kept["creative"]:
        r = x["rec"]
        item = {"ad_variant_id": r.ad_variant_id, "element": r.element, "proposed_change": r.proposed_change,
                "reason": r.reason}
        if x["reference"]:
            item["reference"] = x["reference"]
        if x["source_id"]:
            item["source_id"] = x["source_id"]
        creative.append(item)

    plan = {"case_id": req["case_id"], "allocations": res["allocations"], "unallocated": res["unallocated"],
            "decision_metrics": b["entries"], "creative_recommendations": creative, "comparisons": comparisons,
            "_alloc": res}
    used = {"segments": {c.get("source_id") for c in creative if (c.get("source_id") or "").startswith("video-")}
            | ev.segments_seen,
            "ads": ev.ads_seen | {c["ad_variant_id"] for c in creative if c["ad_variant_id"]},
            "comparisons": {c["comparison_id"] for c in comparisons if c["comparison_id"]},
            "limits": {t["source_id"] for t in terms if t["source_id"].startswith("ad-limit")}}
    plan["evidence_refs"] = evidence_refs(b, res, used)
    facts = {"request": {k: req[k] for k in ("budget_usd", "objective", "secondary_metric", "secondary_operator",
                                             "secondary_limit_pct", "as_of", "decision_deadline")},
             "question": req["question"],
             "allocation": res["allocations"], "unallocated_usd": res["unallocated"], "held": res["held"],
             "pairs": [_pair_view(b, e, res["notes"]) for e in b["entries"]],
             "binding_caps": [{"pair": "|".join(n["pair"]), "binding": n.get("binding"),
                               "limit_id": n.get("limit_id")} for n in res["notes"] if n.get("allocated")],
             "comparisons": [{k: v for k, v in c.items() if k != "_interpretation"} | (
                 {"interpretation": c["_interpretation"]} if c.get("_interpretation") else {}) for c in comparisons],
             "creative_recommendations": creative,
             "stated_terms": [{k: t[k] for k in ("role", "value", "source_id")} for t in terms],
             "computed": required_facts(sub.required_outputs, b, res),
             "caveats": [c["text"] for c in kept["caveats"]],
             "testing_allowance_usd": b["brief"]["testing_allowance_usd"],
             "limit_gap_pts": {f"{e['ad_variant_id']}|{e['scope']['scope_id']}":
                               round(e["secondary"]["value"] - req["secondary_limit_pct"], 2)
                               for e in b["entries"] if e["secondary"]["value"] is not None}}
    segs = {x["segment_report_id"]: x for x in b["segments"]}
    facts["segments_used"] = [{"segment_id": sid, "window": f"{label(x['segment_start_ms'])}–{label(x['segment_end_ms'])}",
                               "playbacks_at_start": x["playbacks_at_start"], "playbacks_at_end": x["playbacks_at_end"],
                               "cta_clicks": x["cta_clicks"],
                               "cta_per_100_playbacks": _r(100 * x["cta_clicks"] / x["playbacks_at_start"])
                               if x["cta_clicks"] is not None and x["playbacks_at_start"] else None}
                              for sid in sorted(used["segments"]) if (x := segs.get(sid))]
    facts["ads"] = {a["ad_id"]: {"media": [m["kind"] for m in a["media"]], "cta": a["cta"]} for a in b["ads"].values()}
    facts["scopes"] = {s["scope_id"]: {k: s[k] for k in ("country", "region", "platform", "audience", "language",
                                                          "max_spend_usd")} for s in b["scopes"].values()}
    facts["room_if_budget_grows"] = room_if_budget_grows(res, facts["scopes"])
    funded = {f"{a['ad_variant_id']}|{a['scope']['scope_id']}" for a in res["allocations"]}
    fp = [p for p in facts["pairs"] if f"{p['ad_id']}|{p['scope_id']}" in funded]
    facts["funded_totals"] = {"bookings": len(fp),
                              "confirmed_outcomes": sum(p["outcomes"] or 0 for p in fp) if fp else None,
                              "past_spend_usd": _r(sum(p["spend"] or 0 for p in fp)) if fp else None}
    model_fields = {"creative_recommendations", "comparisons"}
    allowed = collect({k: v for k, v in facts.items() if k not in model_fields}) | collect(req)
    for c in comparisons:  # code-computed parts of comparisons only
        allowed |= collect({k: v for k, v in c.items() if k not in ("varied", "held_fixed", "decision_rule",
                                                                     "_interpretation", "arms")})
    # Model-written fields carry no unknown numbers: drop offending sentences, keep a safe default.
    for c in comparisons:
        if c["status"] == "proposed":
            text, gone = scrub(c["decision_rule"], allowed)
            place = {k: v["region"] or v["country"] for k, v in b["scopes"].items()}
            c["decision_rule"] = plain_labels(text, req, place) if text else ""
            if not re.search(_PRIMARY_WORDS[req["objective"]], c["decision_rule"], re.I):
                trace.setdefault("decision_rule_replaced", []).append(c["decision_rule"])
                c["decision_rule"] = _default_rule(req)  # the rule must say which primary result would switch
            if f"{req['secondary_limit_pct']:g}%" not in c["decision_rule"].replace(" %", "%"):  # the limit, as a number
                op = "at or below" if req["secondary_operator"] == "<=" else "at or above"
                c["decision_rule"] = (c["decision_rule"].rstrip(". ") + f", and only if "
                                      f"{req['secondary_metric'].replace('_', ' ')} stays {op} {req['secondary_limit_pct']:g}%.")
            if gone:
                trace.setdefault("scrubbed", []).append({"field": "decision_rule", "dropped": gone})
        c.pop("_interpretation", None)
    for c in creative:
        for k in ("proposed_change", "reason"):
            text, gone = scrub(c.get(k, ""), allowed)
            if gone:
                trace.setdefault("scrubbed", []).append({"field": k, "dropped": gone})
                c[k] = text or ("See evidence." if k == "reason" else c[k])
    text = row_traceable(write_rationale(facts, allowed, b, res, trace, model), b, plan, trace)
    reason = (reason_sentence(req, plan, res, b["scopes"]) + " " + test_sentence(plan)).strip()
    trace["rationale_reason_sentence"] = reason
    plan["rationale"] = with_secondary(with_budget((text + " " + reason).strip(), b["request"], plan, trace),
                                       b["request"], plan, trace)
    recover(plan, b, ev, dropped, trace)
    return plan, b


def with_secondary(text, req, plan, trace=None):
    """A rationale must state the secondary limit. If it does not, append one sentence from the request's limit and
    the plan (every funded pair passed the code's limit check). No model call."""
    lim = f"{req['secondary_limit_pct']:g}%"
    if lim in text.replace(" %", "%") or "limit" in text.lower():
        return text
    name = (req.get("secondary_metric") or "secondary metric").replace("_", " ")
    op = "at or below" if req["secondary_operator"] == "<=" else "at or above"
    tail = f"The {name} limit is {op} {lim}" + \
        ("; every funded booking meets it." if plan["allocations"] else ".")
    if trace is not None:
        trace["rationale_secondary_sentence"] = tail
    return (text.rstrip() + " " + tail).strip()


def row_known(req, plan):
    """Every number a reader can find in this output row (or the request), as the row will be written."""
    from writer import row
    r = row({**plan, "rationale": ""})
    known = collect(json.loads(r[1])) | collect(json.loads(r[3])) | collect(json.loads(r[5])) | collect(req) | \
        {float(r[2])}
    for e in json.loads(r[3]):
        if e["secondary"]["value"] is not None:
            known |= {round(e["secondary"]["value"] - req["secondary_limit_pct"], 2),
                      round(abs(e["secondary"]["value"] - req["secondary_limit_pct"]), 2)}
    return known


def row_traceable(text, b, plan, trace):
    """Drop rationale sentences whose numbers are code facts the row does not show (per-dollar ranks, caps, limits):
    a reader must be able to trace every number. If every sentence would go, keep the text (the evaluator still flags
    it) rather than a template that may describe a different plan."""
    known = row_known(b["request"], plan)
    kept, gone = keep_sentences(text, lambda x: not bad_numbers(x, known))
    if gone and kept:
        trace["rationale_untraceable_dropped"] = gone
        return kept
    if gone:
        trace["rationale_untraceable_kept"] = "every sentence had a number the row does not show; text kept"
    return text


def _usd(x):
    return f"${x:,.0f}" if abs(x - round(x)) < 0.005 else f"${x:,.2f}"


def with_budget(text, req, plan, trace=None):
    """A rationale must account for the budget. If the model's text does not, append one sentence built only from
    code numbers: budget, amount allocated, amount left unallocated. No model call."""
    budget = float(req["budget_usd"])
    if "budget" in text.lower() or f"{budget:g}" in text.replace(",", ""):
        return text
    unalloc = float(plan["unallocated"])  # only numbers the row itself shows: the budget and what is left
    tail = (f"The full {_usd(budget)} budget is left unallocated." if not plan["allocations"] else
            f"The full {_usd(budget)} budget is allocated." if unalloc < 0.005 else
            f"Of the {_usd(budget)} budget, {_usd(unalloc)} is left unallocated.")
    if trace is not None:
        trace["rationale_budget_sentence"] = tail
    return (text.rstrip() + " " + tail).strip()


def room_if_budget_grows(res, scopes):
    """USD each funded booking could still take if more money came: its scope's shared cap minus everything booked
    in that scope, and its own ad limit and capacity. None = no cap applies (only the budget binds)."""
    inf = float("inf")
    booked = {}
    for a in res["allocations"]:
        booked[a["scope"]["scope_id"]] = booked.get(a["scope"]["scope_id"], 0) + a["allocation_usd"]
    room = {}
    for n in res["notes"]:
        if not n.get("allocated"):
            continue
        sid = n["pair"][1]
        cap = (scopes.get(sid) or {}).get("max_spend_usd")
        r = min([inf if cap is None else cap - booked.get(sid, 0)]
                + [v - n["allocated"] for k, v in (n.get("bounds") or {}).items() if k in ("ad limit", "capacity")])
        room["|".join(n["pair"])] = None if r == inf else round(max(0.0, r), 2)
    return room


def facts_text(f, b, res):
    """Compact text of the facts dict (every number here is in the dict, so the narrative check can trust it)."""
    q = f["request"]
    L = [f"BUDGET {_m(q['budget_usd'])} | GOAL {q['objective']} | SECONDARY {q['secondary_metric']} "
         f"{q['secondary_operator']} {q['secondary_limit_pct']:g}% | as_of {q['as_of']} | deadline {q['decision_deadline']}",
         f"QUESTION: {f['question']}",
         "PLAN: " + (", ".join(f"{a['ad_variant_id']}|{a['scope']['scope_id']} {_m(a['allocation_usd'])}"
                               for a in f["allocation"]) or "fund nothing")
         + f"; unallocated {_m(f['unallocated_usd'])}" + (f"; held by request: {f['held']}" if f["held"] else ""),
         "BINDING: " + ("; ".join(f"{x['pair']} bound by {x['binding']}" + (f" ({x['limit_id']})" if x["limit_id"] else "")
                                  for x in f["binding_caps"]) or "none"),
         "ROOM IF THE BUDGET GROWS (USD a funded booking could still take under its own caps; only these bookings "
         "can take more): " + ("; ".join(f"{k} {'no cap, only the budget binds' if v is None else (_m(v) if v else '0, full')}"
                                         for k, v in f["room_if_budget_grows"].items()) or "nothing is funded"),
         "PAIRS:"] + ["  " + _pair_line(b, e, res["notes"]) for e in b["entries"]]
    for c in f["comparisons"]:
        if c["status"] == "analyzed":
            L.append(f"COMPLETED TEST {c['comparison_id']}: {c['finding']}"
                     + (f" Meaning: {c['interpretation']}" if c.get("interpretation") else ""))
        else:
            cost = {k: c[k] for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "over_budget_by_usd",
                                      "room_after_test_usd", "result_date", "result_needed_by", "fits_deadline", "caveat")
                    if k in c}
            L.append(f"PROPOSED TEST arms {c['arms']}; varies {c['varied']}; holds {c['held_fixed']}; "
                     + (f"cost {cost}" if cost else "no price stated, needs a quote"))
    for c in f["creative_recommendations"]:
        L.append(f"CREATIVE {c['ad_variant_id'] or 'new'}: {c['element']} -> {c['proposed_change']}"
                 + (f" (ref {c['reference']})" if c.get("reference") else ""))
    for s in f["segments_used"]:
        L.append(f"SEGMENT {s['segment_id']} {s['window']}: {s['playbacks_at_start']} starts, {s['cta_clicks']} cta, "
                 f"{s['cta_per_100_playbacks']} per 100")
    if f["limit_gap_pts"]:
        L.append("GAP TO LIMIT (points, rate minus limit): " + "; ".join(f"{k} {v:+g}" for k, v in f["limit_gap_pts"].items()))
    if f["computed"]:
        L.append(f"COMPUTED: {_j(f['computed'])}")
    if f["stated_terms"]:
        L.append("TERMS: " + "; ".join(f"{t['role']}={t['value']} ({t['source_id']})" for t in f["stated_terms"]))
    if f["caveats"]:
        L.append("CAVEATS: " + " | ".join(f["caveats"]))
    L.append("ADS: " + "; ".join(f"{k} {'+'.join(v['media']) or 'text'}" for k, v in f["ads"].items()))
    L.append("PLACES: " + "; ".join(f"{k} {v['region'] or v['country']}" for k, v in f["scopes"].items()))
    t = f.get("funded_totals") or {}
    if t.get("bookings"):
        L.append(f"FUNDED TOTALS (code-computed over the funded bookings' history): {t['bookings']} bookings, "
                 f"{t['confirmed_outcomes']} confirmed outcomes, past spend {_m(t['past_spend_usd'])}")
    if not f["comparisons"]:
        L.append("TESTS: none in this plan")
    place = {k: v["region"] or v["country"] for k, v in f["scopes"].items()}
    # every scope id carries its database place, so the model never has to remember which is which
    tag = lambda m: f"{m.group(1)} ({place.get(m.group(1), '?')})"  # noqa: E731
    return "\n".join(x if x.startswith("PLACES:") else re.sub(r"\b(scope_\d+)\b", tag, x) for x in L)


def write_rationale(facts, allowed, b, res, trace, model):
    """Short model-written rationale from code facts. Checked for unknown numbers and for claims that contradict
    the facts (places, tests, room, binding cap); one retry naming the problems, then offending sentences are
    dropped, then the template is used."""
    case_id = b["request"]["case_id"]
    text_facts = facts_text(facts, b, res)
    ctx = claim_context(facts)
    avoid, problems_seen, drafts_leaked = [], [], []
    place = {k: v["region"] or v["country"] for k, v in facts["scopes"].items()}
    text = ""
    try:
        model = llm.pick("rationale")  # the rationale pool's first choice, never the case's scarcer investigate model
    except llm.DailyCapReached:
        trace["rationale_fallback"] = "template (rationale pool capped for today)"
        trace["model_capped"] = True  # retried after the reset
        return ""  # build adds the code-built reason, budget and limit sentences
    trace["rationale_model"] = model
    for attempt in range(2):
        hint = (f"\nDo not use these numbers, they are not in FACTS: {avoid}." if avoid else "") + \
               (f"\nYour last draft contradicted FACTS: {problems_seen}. Fix these." if problems_seen else "")
        messages = [{"role": "system", "content": _prompt("rationale")},
                    {"role": "user", "content": "FACTS:\n" + text_facts + hint}]
        try:
            msg, usage, _ = llm.chat(messages, model=model, purpose="rationale", case_id=case_id,
                                     response_format={"type": "json_object"}, max_tokens=900, reasoning_effort="low")
        except (llm.ToolUseFailed, llm.CacheMiss) as e:  # a replay miss stands for a call that failed (never cached)
            trace.setdefault("rejected_generations", []).append(f"rationale: {str(e)[:200]}")
            continue
        except llm.DailyCapReached:
            trace["model_capped"] = True
            break
        trace.setdefault("calls", []).append({"purpose": "rationale", **usage})
        raw = " ".join(str((_parse_json(msg["content"]) or {}).get("rationale", "")).split())
        bad, probs = bad_numbers(raw, allowed), text_problems(raw, ctx)  # on the raw draft: same retries as before
        text = plain_labels(raw, b["request"], place)
        leaks = label_leaks(text, LABELS, b["request"])
        if text and not bad and not probs and not leaks:
            return text
        trace.setdefault("rationale_retries", []).append({"text": text, "bad_numbers": bad, "claim_problems": probs,
                                                          "label_leaks": leaks})
        if leaks:
            drafts_leaked.append(leaks)
        avoid += bad
        problems_seen = probs
        if attempt == 0 and not bad and not probs:
            break  # only labels: a redraft would be the same request; no new call, fall back below
    if drafts_leaked and (not text or label_leaks(text, LABELS, b["request"])):
        trace["rationale_fallback"] = f"deterministic (draft repeated prompt labels: {drafts_leaked[-1]})"
        trace["rationale_label_rejected"] = text
        return ""
    if text and any(test_problems(x, ctx["test"]) for x in re.split(r"(?<=[.!?])\s+", text)):
        trace["rationale_fallback"] = "deterministic (draft contradicts the proposed test's cost or timing)"
        trace["rationale_test_rejected"] = text
        return ""  # a wrong test claim rejects the draft whole; the code-built test sentence replaces it
    text, gone = keep_sentences(text, lambda x: not bad_numbers(x, allowed) and not claim_problems(x, ctx))
    if text:
        if gone:
            trace["rationale_scrubbed"] = gone
        return text
    trace["rationale_fallback"] = "deterministic (no usable draft)"
    return ""


def choose_model(b, tier, models=None):
    """Endpoint for the case's main calls: ROUTE_INVESTIGATE for investigated cases, ROUTE_RATIONALE otherwise.
    On resume, the endpoint that already answered this case (cache hit) is reused."""
    if tier == "deterministic":
        return None
    kind = "investigate" if tier == "investigate" else "rationale"
    if tier == "investigate":
        base = deterministic_plan(b)
        ov = overview_text(b, base)
        msgs = [{"role": "system", "content": _prompt("investigator")},
                {"role": "user", "content": ov + "\n\nReply with JSON: {\"fetch\": [...]} to see evidence first "
                                                 "(one chance), or {\"submission\": {...}}."}]
        for m in llm.route(kind):
            if llm.is_cached(msgs, model=m, purpose="investigate:select", response_format={"type": "json_object"},
                             max_tokens=2500, reasoning_effort=REASONING_EFFORT):
                return m
    return llm.pick(kind)  # round-robin by case over the route's endpoints


def run_case(req, trace, model, tier):
    """tier from router.route: deterministic | rationale | investigate."""
    b = gather(req)
    base = deterministic_plan(b)
    trace["baseline"] = {"allocations": base["allocations"], "unallocated": base["unallocated"]}
    trace["tier"], trace["model"] = tier, model
    if tier == "deterministic":
        return base, b
    if tier == "rationale":
        return build(b, Submission(), Evidence(b, req["case_id"]), trace, model)
    sub, ev = investigate(b, base, req["case_id"], trace, model)
    if sub is None:
        trace["fallback"] = trace.get("fallback") or "fallback plan"
        return base, b
    trace["submission"] = sub.model_dump()
    return build(b, sub, ev, trace, model)


def _label_sources():
    import inspect
    return [(PROMPTS / f).read_text(encoding="utf-8") for f in sorted(os.listdir(PROMPTS)) if f.endswith(".md")] + \
        [inspect.getsource(facts_text)]


LABELS = label_set(_label_sources())
