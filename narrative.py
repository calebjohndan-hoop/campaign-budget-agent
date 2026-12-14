"""Narrative number check (DESIGN.md §6.5): every number in model-written text must be one code knows."""
import re

_ID = re.compile(r"\b[a-z]+(?:[-_][a-z]+)*_\d+\b", re.I)           # ad_13, scope_110, outcome-report_02
_ISO = re.compile(r"\b20\d\d-\d\d-\d\d\b")
_TS = re.compile(r"\b\d{1,2}:\d{2}(?:\.\d+)?\b")                    # 00:04, 00:07.8
_MD = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b", re.I)
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
SMALL_INTS = set(range(0, 6))  # counts of arms, ads, scopes in prose


def collect(obj, out=None):
    """All numbers inside a nested structure (facts, request, verified terms)."""
    out = set() if out is None else out
    if isinstance(obj, bool) or obj is None:
        return out
    if isinstance(obj, (int, float)):
        out.add(round(float(obj), 2))
    elif isinstance(obj, str):
        for n in _NUM.findall(_ID.sub(" ", obj)):
            out.add(round(float(n.replace(",", "")), 2))
    elif isinstance(obj, dict):
        for v in obj.values():
            collect(v, out)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            collect(v, out)
    return out


def _ok(x, allowed):
    if x in SMALL_INTS:
        return True
    for a in allowed:
        if abs(a - x) < 0.006 or round(a) == x or round(a, 1) == x:
            return True
    return False


def bad_numbers(text, allowed):
    t = _ID.sub(" ", text or "")
    t = _ISO.sub(" ", t)
    t = _TS.sub(" ", t)
    t = _MD.sub(" ", t)
    return [n for n in _NUM.findall(t) if not _ok(round(float(n.replace(",", "")), 2), allowed)]


def scrub(text, allowed):
    """Drop sentences that carry an unknown number. Returns (clean_text, dropped_sentences)."""
    sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    keep, dropped = [], []
    for s in sentences:
        (dropped if bad_numbers(s, allowed) else keep).append(s)
    return " ".join(keep).strip(), dropped


# ----------------------------------------------------------------------------- claim checks (places, tests, room)
_SENT = re.compile(r"(?<=[.!?])\s+")
_PAIR = re.compile(r"\b(ad_\d+)\s*\|\s*(scope_\d+)\b")
_SCOPE = re.compile(r"\bscope_\d+\b")
_ROOM = re.compile(r"\broom\b|headroom|could (?:still )?(?:expand|grow|absorb|take more)|can (?:still )?(?:expand|grow|absorb|"
                   r"take more)|another dollar|additional (?:dollar|money|budget|spend)|more money|extra (?:dollar|money)|"
                   r"new money|released", re.I)
_NOROOM = re.compile(r"\bno (?:more |spare )?(?:room|headroom)|at (?:its|the) (?:scope |ad )?(?:cap|limit)|"
                     r"\b(?:is|are) (?:already )?(?:full|capped)|cannot (?:expand|grow|take)|can't", re.I)
_TEST = re.compile(r"\b(?:proposed|planned|recommended|new|follow-up|an?|the|this|that|any|such)\s+(?:a/b\s+)?(?:split\s+)?"
                   r"tests?\b(?![-_])|\bA/B\b|\bexperiment", re.I)
_BOUND = re.compile(r"(?:bound|limited|capped|held) (?:by|at) (?:the |its |their )?(scope cap|ad limit|ad cap|budget|"
                    r"capacity|scope limit)", re.I)
_BOUND_NAME = {"ad cap": "ad limit", "scope limit": "scope cap"}


# Data families a zero/none claim can be about, and the code fact that must show a zero for it.
_FAMILY = {
    "outcome": r"units?|outcomes?|orders?|conversions?|sales|sign-?ups?|demos?|installs?|workflows?|checkouts?|"
               r"purchases?|leads?|customers?|households?|completions?|redemptions?|subscriptions?|bookings?",
    "secondary": r"late(?: orders?| deliveries)?|returns?|returned|misroutes?|no-shows?|failures?|substitutions?|"
                 r"cancell?ations?|refunds?|complaints?|errors?|defects?|churn(?:ed)?",
    "spend": r"spend|spent|deliver(?:y|ies|ed)|impressions?|clicks?|reach",
}
_ZERO = {fam: re.compile(
    rf"\b(?:zero|no|nothing|none of (?:the|its|their))\s+(?:[\w'-]+\s+){{0,3}}?(?:{words})\b"
    rf"|\b(?:{words})\b[^.;]{{0,40}}?\b(?:is|are|was|were|stands? at|came to|totals?|equals?)\s+(?:zero|none|0)\b"
    rf"|\b(?:{words})\b[^.;]{{0,25}}?\bcount (?:is|was|of) (?:zero|0)\b"
    rf"|\bcount is (?:zero|0)\b", re.I) for fam, words in _FAMILY.items()}


def claim_context(facts):
    """What the claim checks compare against: database places, funded bookings' room and binding cap, comparisons."""
    place = {sid: (s.get("region") or s.get("country")) for sid, s in facts["scopes"].items()}
    return {"scope_place": place, "places": {p for p in place.values() if p},
            "room": dict(facts.get("room_if_budget_grows", {})),
            "binding": {x["pair"]: x["binding"] for x in facts.get("binding_caps", [])},
            "has_comparison": bool(facts.get("comparisons")),
            "zeros": _zero_facts(facts), "test": test_context(facts)}


def _zero_facts(facts):
    """pair -> data families whose code-computed value is zero; key '*' holds zeros not tied to one pair."""
    z = {"*": set()}
    for p in facts.get("pairs", []):
        fams = set()
        if p.get("outcomes") == 0:
            fams.add("outcome")
        if (p.get("secondary") or {}).get("num") == 0:
            fams.add("secondary")
        if p.get("spend") == 0:
            fams.add("spend")
        z[f"{p['ad_id']}|{p['scope_id']}"] = fams
        z["*"] |= fams

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
        elif isinstance(o, (int, float)) and not isinstance(o, bool) and o == 0:
            z["*"].update(_FAMILY)  # a computed zero (for example a tolerable count of 0) backs any family
    walk(facts.get("computed") or {})
    return z


def zero_problems(sentence, ctx):
    """A zero/none/no-X claim about outcome, secondary or delivery data that no code fact backs."""
    probs = []
    pairs = [f"{a}|{s}" for a, s in _PAIR.findall(sentence)]
    for fam, rx in _ZERO.items():
        m = rx.search(sentence)
        if not m:
            continue
        zs = ctx.get("zeros", {"*": set()})
        backed = any(fam in zs.get(p, set()) for p in pairs) if pairs else fam in zs["*"]
        if not backed:
            probs.append(f"'{m.group(0).strip()}' claims zero {fam} data, but no code fact shows a zero "
                         f"{'for ' + ', '.join(pairs) if pairs else 'in this case'}")
    return probs


def claim_problems(sentence, ctx):
    """Problems in one sentence: a place that is not the database place of the scopes it names, a test when the
    plan has no comparison, room claimed for a booking the code says is full or unfunded, a wrong binding cap."""
    probs = []
    pairs = [f"{a}|{s}" for a, s in _PAIR.findall(sentence)]
    scopes = set(_SCOPE.findall(sentence))
    named = {p for p in ctx["places"] if re.search(rf"(?<![\w-]){re.escape(p)}(?![\w-])", sentence, re.I)}
    if scopes and named:
        here = {ctx["scope_place"].get(x) for x in scopes}
        for p in sorted(named - here):
            probs.append(f"'{p}' is not where {', '.join(f'{x} ({ctx['scope_place'].get(x)})' for x in sorted(scopes))} is")
    if not ctx["has_comparison"] and _TEST.search(sentence):
        probs.append("mentions a test, but the plan has no comparison")
    if _ROOM.search(sentence) and not _NOROOM.search(sentence):
        for key in pairs or sorted(scopes):
            if "|" in key:
                room = ctx["room"].get(key, "unfunded")
            else:
                rooms = [r for k, r in ctx["room"].items() if k.endswith("|" + key)]
                room = "unfunded" if not rooms else (None if None in rooms else max(rooms))
            if room == "unfunded":
                probs.append(f"{key} is not a funded booking, so it cannot be the one with room")
            elif room is not None and room <= 0:
                probs.append(f"{key} has no room left under its caps (code: 0)")
    probs += zero_problems(sentence, ctx)
    m = _BOUND.search(sentence)
    if m and len(pairs) == 1 and pairs[0] in ctx["binding"]:
        said = _BOUND_NAME.get(m.group(1).lower(), m.group(1).lower())
        if ctx["binding"][pairs[0]] and said != ctx["binding"][pairs[0]]:
            probs.append(f"{pairs[0]} is bound by its {ctx['binding'][pairs[0]]}, not its {said}")
    probs += test_problems(sentence, ctx.get("test"))
    return probs


def text_problems(text, ctx):
    return [p for s in _SENT.split((text or "").strip()) for p in claim_problems(s, ctx)]


def keep_sentences(text, ok):
    """Drop sentences for which ok(sentence) is false. Returns (clean_text, dropped_sentences)."""
    keep, dropped = [], []
    for s in _SENT.split((text or "").strip()):
        (keep if ok(s) else dropped).append(s)
    return " ".join(keep).strip(), dropped


# ----------------------------------------------------------------------------- leaked prompt labels
_CAPS = re.compile(r"\b[A-Z]{2,}(?: [A-Z]{2,})*\b")
_SNAKE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")       # field names; ids carry digits so never match
_MARK = re.compile(r"[{}<>|=\[\]]|->")                # template markers: braces, brackets, pair bars, role=value


def label_set(sources):
    """Labels a reader must never see, taken from the prompt texts the model was given (prompt files and the FACTS
    template): all-caps headings of 4+ letters, and snake_case field names."""
    caps = {m for s in sources for m in _CAPS.findall(s) if len(m.replace(" ", "")) >= 4}
    return caps, {m for s in sources for m in _SNAKE.findall(s)}


def label_leaks(text, labels, req=None):
    """Labels, field names and template markers in text. The request's own metric ids (shown to the model in FACTS
    as GOAL and SECONDARY) count as field names too."""
    caps, fields = labels
    fields = fields | {v for k in ("objective", "secondary_metric") if req and "_" in (v := req.get(k) or "")}
    t = text or ""
    return sorted({m for m in _CAPS.findall(t) if any(m == c or f" {c} " in f" {m} " for c in caps)}
                  | {m for m in _SNAKE.findall(t) if m in fields} | set(_MARK.findall(t)))


def plain_labels(text, req, place):
    """Rewrite the mechanical FACTS notation into words: ad|scope pairs, comparison operators, the request's metric
    ids. place: {scope_id: place name}. Anything else label-like is left for label_leaks to reject."""
    t = re.sub(r"\b(ad_\d+)\s*\|\s*(scope_\d+)(?:\s*\(([^)]*)\))?",
               lambda m: f"{m[1].lower()} in {m[3] or place.get(m[2].lower(), m[2])}", text or "", flags=re.I)
    t = re.sub(r"\b(\d+)\s*(?:/|of)\s*(\d+)\s*=\s*(\d+(?:\.\d+)?%)", r"\3 (\1 of \2)", t)  # 17/289=5.88%
    t = re.sub(r"\s*(<=|=<|≤)\s*", " at or below ", t)
    t = re.sub(r"\s*(>=|=>|≥)\s*", " at or above ", t)
    t = re.sub(r"\s+<\s+", " below ", re.sub(r"\s+>\s+", " above ", t))
    for k in ("objective", "secondary_metric"):
        v = req.get(k) or ""
        if "_" in v:
            t = re.sub(rf"\b{re.escape(v)}\b", v.replace("_", " "), t)
    return " ".join(t.split())


# ----------------------------------------------------------------------------- proposed-test claims
_NEG = re.compile(r"\b(not|cannot|can't|isn't|doesn't|won't|unless|only if|without|if it|if a|insufficient|"
                  r"too little|short|over budget|exceeds?)\b|n't\b", re.I)
_FIT = re.compile(r"\b(fits?|covers?|affordable|enough|sufficient|can be (run|funded))\b", re.I)
_NEEDS_PRICE = re.compile(r"\b(needs?|requires?|lacks?|without|no|until)\b[^.;]{0,20}\b(price|quote)\b", re.I)
_DEADLINE = re.compile(r"\b(deadline|in time|result by|by the review|before the review|result date)\b", re.I)


def test_context(facts):
    t = next((c for c in facts.get("comparisons", []) if c.get("status") == "proposed"), None)
    return None if t is None else {"priced": "estimated_cost_usd" in t, "fits_budget": t.get("fits_budget"),
                                   "fits_deadline": t.get("fits_deadline")}


def test_problems(sentence, t):
    """Claims about the proposed test that contradict the code's cost and timing check (clause by clause)."""
    if not t or not re.search(r"\btests?\b|\bexperiment\b|\bcomparison\b", sentence, re.I):
        return []
    probs = []
    for cl in re.split(r",|;|\bbut\b|\bwhile\b|\band\b", sentence):
        neg, fit = bool(_NEG.search(cl)), bool(_FIT.search(cl))
        if t["priced"] and _NEEDS_PRICE.search(cl) and not re.search(r"\bincrease|more money|larger budget", cl, re.I):
            probs.append("the proposed test has a stated price; say whether it fits the leftover instead")
        elif _DEADLINE.search(cl):
            if t["fits_deadline"] is False and fit and not neg or t["fits_deadline"] is True and neg:
                probs.append(f"the test's result date {'misses' if t['fits_deadline'] is False else 'meets'} the deadline")
        elif fit and re.search(r"budget|leftover|unallocated|balance|remaining|\$", cl, re.I):
            if not t["priced"] and not neg:
                probs.append("the proposed test has no price, so it cannot be said to fit")
            elif t["fits_budget"] is False and not neg or t["fits_budget"] is True and neg:
                probs.append(f"the test {'does not fit' if t['fits_budget'] is False else 'fits'} the leftover")
    return sorted(set(probs))
