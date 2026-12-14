"""Fixed booking options: the request lists whole options (one or more legs, each a fixed spend on one ad in one
market with projected counts), to be bought "at most once" and never prorated. Code enumerates every combination,
keeps the valid ones and books the best on the request's own measure. Provisional rule A8 (config.PROVISIONAL_RULES).

Parsed wording (fails closed: if any option or leg cannot be read completely, parse() returns None and the
request is left to the wording classifier, gate.unclaimed, to report):
  "<Label>: spend $X on ad_N in <Place> for K qualifying orders from I installs with U expected uninstalls."
  "<Label>: spend $X on <Place> ad_N for K qualifying orders and $Y on <Place> ad_M for L."
  "The bundle projects U1 uninstall from I1 <Place> installs and U2 from I2 <Place> installs."
Two options that book the same (ad, market) overlap and are never combined ("The bundle overlaps both standalone
buys"). Limits: the request's secondary limit on the combined projected counts, and an optional
"N% ... cap in every funded market" on each market's own counts.
"""
import itertools
import re

_TRIGGER = re.compile(r"fixed booking options|each option at most once", re.I)
_SINGLE = re.compile(r"([A-Z][\w-]*(?: [\w-]+){0,3}): spend \$(\d+(?:\.\d+)?) on (ad_\d+) in ([A-Z][\w .-]*?) for "
                     r"(\d+) qualifying \w+ from (\d+) installs with (\d+) expected uninstalls?\.")
_MULTI = re.compile(r"([A-Z][\w-]*(?: [\w-]+){0,3}): spend ((?:\$\d+(?:\.\d+)? on [A-Z][\w.-]* ad_\d+ for \d+"
                    r"(?: qualifying \w+)?(?:,? and )?)+)\.")
_LEG = re.compile(r"\$(\d+(?:\.\d+)?) on ([A-Z][\w.-]*) (ad_\d+) for (\d+)")
_PROJECTS = re.compile(r"The bundle projects ((?:\d+ (?:uninstalls? )?from \d+ [A-Z][\w.-]* installs(?: and )?)+)\.")
_PROJ_LEG = re.compile(r"(\d+) (?:uninstalls? )?from (\d+) ([A-Z][\w.-]*) installs")
_MARKET_CAP = re.compile(r"(\d+(?:\.\d+)?)% \w+ cap in every funded market", re.I)


def _scope_of(place, scopes, case_id):
    hits = [sid for sid, s in scopes.items() if s.get("case_id") == case_id and (s.get("region") or "") == place]
    return hits[0] if len(hits) == 1 else None


def parse(request, scopes):
    """None, or {"options": [...], "market_cap_pct": float or None}. Each option: {"label", "legs": [{"ad", "scope",
    "place", "usd", "outcomes", "installs", "uninstalls"}]}."""
    q = request.get("question") or ""
    if not _TRIGGER.search(q):
        return None
    cid, options = request["case_id"], []
    for m in _SINGLE.finditer(q):
        label, usd, ad, place, k, inst, un = m.groups()
        options.append({"label": label, "legs": [{"ad": ad, "place": place, "usd": float(usd), "outcomes": int(k),
                                                  "installs": int(inst), "uninstalls": int(un)}]})
    multi = list(_MULTI.finditer(q))
    proj = list(_PROJECTS.finditer(q))
    if len(multi) > 1 or len(multi) != len(proj):
        return None  # shortcut: one multi-leg option with one "The bundle projects" sentence; extend when data has more
    for m in multi:
        legs = [{"ad": ad, "place": place, "usd": float(usd), "outcomes": int(k)}
                for usd, place, ad, k in _LEG.findall(m.group(2))]
        counts = {place: (int(u), int(i)) for u, i, place in _PROJ_LEG.findall(proj[0].group(1))}
        for leg in legs:
            if leg["place"] not in counts:
                return None
            leg["uninstalls"], leg["installs"] = counts[leg["place"]]
        options.append({"label": m.group(1), "legs": legs})
    if len(options) < 2:
        return None
    for o in options:
        for leg in o["legs"]:
            leg["scope"] = _scope_of(leg["place"], scopes, cid)
            if leg["scope"] is None:
                return None
    cap = _MARKET_CAP.search(q)
    return {"options": options, "market_cap_pct": float(cap.group(1)) if cap else None}


def _rate(u, i):
    return 100.0 * u / i if i else None


def _ok(value, op, limit):
    return value is not None and (value <= limit + 1e-9 if op == "<=" else value >= limit - 1e-9)


def evaluate(request, parsed, scopes, limits):
    """Every non-empty combination of options with its totals and the first rule it breaks (None if valid), best
    first. Best = most projected outcomes (max_confirmed_outcomes) or lowest spend per outcome (cost_per_outcome);
    ties go to less spend, then fewer options."""
    opts, op, lim_pct = parsed["options"], request["secondary_operator"], request["secondary_limit_pct"]
    rows = []
    for n in range(1, len(opts) + 1):
        for combo in itertools.combinations(opts, n):
            legs = [leg for o in combo for leg in o["legs"]]
            pairs = [(leg["ad"], leg["scope"]) for leg in legs]
            usd = sum(leg["usd"] for leg in legs)
            out = sum(leg["outcomes"] for leg in legs)
            un, inst = sum(leg["uninstalls"] for leg in legs), sum(leg["installs"] for leg in legs)
            per_pair, per_scope = {}, {}
            for leg in legs:
                per_pair[(leg["ad"], leg["scope"])] = per_pair.get((leg["ad"], leg["scope"]), 0) + leg["usd"]
                u, i = per_scope.get(leg["scope"], (0, 0))
                per_scope[leg["scope"]] = (u + leg["uninstalls"], i + leg["installs"])
            broken = None
            if len(set(pairs)) < len(pairs):
                broken = "options overlap (same ad and market booked twice)"
            elif usd > request["budget_usd"] + 1e-9:
                broken = "over budget"
            for sid in per_scope:
                s = scopes.get(sid) or {}
                spent = sum(v for (a, s2), v in per_pair.items() if s2 == sid)
                if broken is None and s.get("eligible") != 1:
                    broken = f"{sid} not eligible"
                if broken is None and s.get("max_spend_usd") is not None and spent > s["max_spend_usd"] + 1e-9:
                    broken = f"{sid} spend cap"
            for (ad, sid), v in per_pair.items():
                chosen = (limits.get((sid, ad)) or {}).get("chosen")
                if broken is None and chosen and chosen["max_spend_usd"] is not None and v > chosen["max_spend_usd"] + 1e-9:
                    broken = f"{ad} limit in {sid}"
            rate = _rate(un, inst)
            if broken is None and not _ok(rate, op, lim_pct):
                broken = "combined secondary limit"
            if broken is None and parsed["market_cap_pct"] is not None:
                for sid, (u, i) in per_scope.items():
                    if not _ok(_rate(u, i), "<=", parsed["market_cap_pct"]):
                        broken = f"market cap in {sid}"
                        break
            rows.append({"labels": [o["label"] for o in combo], "legs": legs, "usd": usd, "outcomes": out,
                         "uninstalls": un, "installs": inst, "rate_pct": rate, "per_scope": per_scope,
                         "broken": broken})
    if request["objective"] == "cost_per_outcome":
        score = lambda r: -(r["usd"] / r["outcomes"]) if r["outcomes"] else float("-inf")  # noqa: E731
    else:
        score = lambda r: r["outcomes"]  # noqa: E731
    rows.sort(key=lambda r: (r["broken"] is not None, -score(r), r["usd"], len(r["labels"])))
    return rows


def claims(request, scopes):
    """True when this module handles the request (the router and the wording classifier ask this)."""
    return request["objective"] in ("max_confirmed_outcomes", "cost_per_outcome") and \
        parse(request, scopes) is not None


def _usd(x):
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def _combo_text(r):
    return (f"{' plus '.join(r['labels'])}: {_usd(r['usd'])}, {r['outcomes']} projected qualifying orders, "
            f"{r['uninstalls']} of {r['installs']} installs uninstalled ({r['rate_pct']:.2f}%)")


def explain(request, parsed, rows):
    """(rationale, evidence refs). Code-built: the booked combination, the rule each shown alternative breaks, and
    one evidence ref per option and per combination the text names, so every number in the text is in the row."""
    cid = request["case_id"]
    refs = []
    for o in parsed["options"]:
        r = next(x for x in rows if x["labels"] == [o["label"]])
        legs = " and ".join(f"{_usd(leg['usd'])} on {leg['ad']} in {leg['place']} ({leg['scope']})" for leg in o["legs"])
        if len(o["legs"]) > 1:
            legs += f"; {_usd(r['usd'])} in total"
        refs.append({"source_id": cid, "detail": f"Fixed booking option {o['label']} ({legs}): {r['outcomes']} "
                     f"projected qualifying orders, {r['uninstalls']} of {r['installs']} installs uninstalled "
                     f"({r['rate_pct']:.2f}%)" + "".join(
                         f"; {leg['place']} {leg['uninstalls']} of {leg['installs']} "
                         f"({100.0 * leg['uninstalls'] / leg['installs']:.2f}%)" for leg in o["legs"]
                         if len(o["legs"]) > 1)})
    best = rows[0] if rows and rows[0]["broken"] is None else None
    metric = request["secondary_metric"].replace("_", " ")
    lim = f"{request['secondary_limit_pct']:g}%"
    s = [f"The signed plan offers {len(parsed['options'])} fixed booking options that cannot be prorated, each bought "
         f"at most once, so code checks every combination against the {_usd(request['budget_usd'])} budget, the market "
         f"and ad spending caps, and the {lim} {metric} limit on combined projected counts"
         + (f", plus the {parsed['market_cap_pct']:g}% cap in each funded market." if parsed["market_cap_pct"] else ".")]
    if best is None:
        s.append("No combination passes every rule, so the full budget is held.")
        return " ".join(s), refs
    named = [best]
    s.append(f"Book {' plus '.join(best['labels'])}: {_usd(best['usd'])} for {best['outcomes']} projected qualifying "
             f"orders, with {best['uninstalls']} of {best['installs']} installs uninstalled "
             f"({best['rate_pct']:.2f}%), within the {lim} limit.")
    shown = 0
    for r in rows[1:]:
        if shown == 3:
            break
        if r["broken"] and r["broken"].startswith(("options overlap", "over budget")):
            continue
        name = " plus ".join(r["labels"])
        named.append(r)
        if r["broken"] is None:
            s.append(f"{name} also passes but projects only {r['outcomes']} orders.")
        elif r["broken"].startswith("market cap"):
            sid = r["broken"].split()[-1]
            u, i = r["per_scope"][sid]
            place = next(leg["place"] for leg in r["legs"] if leg["scope"] == sid)
            s.append(f"{name} would bring {r['outcomes']} orders but {place} has {u} of {i} installs "
                     f"uninstalled ({100.0 * u / i:.2f}%), above the {parsed['market_cap_pct']:g}% market cap.")
        elif r["broken"] == "combined secondary limit":
            s.append(f"{name} would bring {r['outcomes']} orders but {r['uninstalls']} of {r['installs']} installs "
                     f"uninstalled ({r['rate_pct']:.2f}%) breaks the {lim} limit.")
        else:
            s.append(f"{name} breaks the {r['broken']}.")
        shown += 1
    if any(len(o["legs"]) > 1 for o in parsed["options"]):
        s.append("Options that book the same ad in the same market overlap, so they are never combined.")
    left = request["budget_usd"] - best["usd"]
    s.append(f"{_usd(left)} stays unallocated because no further option fits." if left >= 1
             else "Nothing is left unallocated.")
    refs += [{"source_id": cid, "detail": "Combination " + _combo_text(r)} for r in named if len(r["labels"]) > 1]
    return " ".join(s), refs
