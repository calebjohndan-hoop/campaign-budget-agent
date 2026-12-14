"""Model-run report: dropped directives, tokens (fresh vs cache-served), fallbacks, rationale checks.

  python tests/run_report.py sample-model
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from config import CODE_DIR, RUNS_DIR, TRACE_DIR  # noqa: E402


def main(run):
    rd = RUNS_DIR / run
    usage = [json.loads(x) for x in (rd / "usage.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    tab = Counter()
    for u in usage:
        k = (u["provider"], u["model"], u["purpose"], "cache" if u["cached"] else "fresh")
        tab[k + ("calls",)] += 1
        tab[k + ("in",)] += u["prompt_tokens"]
        tab[k + ("out",)] += u["completion_tokens"]
    print("provider | model | purpose | source | calls | input tok | output tok")
    for k in sorted({k[:4] for k in tab}):
        print(" | ".join(k), "|", tab[k + ("calls",)], "|", tab[k + ("in",)], "|", tab[k + ("out",)])
    fresh = [u for u in usage if not u["cached"]]
    print(f"TOTAL fresh: {len(fresh)} calls, {sum(u['prompt_tokens'] for u in fresh)} in, "
          f"{sum(u['completion_tokens'] for u in fresh)} out; cache-served: {len(usage) - len(fresh)} calls")

    drops, why, fb, scrub, tools, forced = [], Counter(), [], 0, Counter(), 0
    rats = {}
    for f in sorted((TRACE_DIR / run).glob("case_*.json")):
        t = json.loads(f.read_text(encoding="utf-8"))
        a = t.get("agent", {})
        for d in a.get("dropped_directives", []):
            drops.append((t["case_id"], d))
            why[(d["kind"], d["why"].split(" ")[0] if d["why"].startswith("unknown") else d["why"])] += 1
        if a.get("fallback"):
            fb.append((t["case_id"], a["fallback"]))
        scrub += len(a.get("scrubbed", [])) + bool(a.get("rationale_scrubbed")) + len(a.get("rationale_retries", []))
        forced += bool(a.get("forced_submit"))
        for c in a.get("tool_calls", []):
            tools[c["tool"]] += 1
    print(f"\ndropped directives (failed verification): {len(drops)}")
    for (k, w), n in why.most_common():
        print(f"  {n:3d}  {k}: {w}")
    print(f"fallback cases: {len(fb)} {fb[:5]}")
    print(f"forced submit (tool cap hit): {forced}; narrative scrubs/retries: {scrub}")
    print("tool use:", dict(tools.most_common()))
    return drops


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sample-model")


def rationale_scores(csv_path, requests_path):
    """Heuristic flags for weak rationales: missing goal, budget or limit; template text; length."""
    import csv
    csv.field_size_limit(10**9)
    from tools.requests import load_requests
    reqs = {r["case_id"]: r for r in load_requests(requests_path)}
    out = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            q, t = reqs[r["case_id"]], r["rationale"]
            low = t.lower()
            flags = []
            goal_words = {"cost_per_outcome": ("cost per", "per order", "per sign", "per booking", "cheapest", "lowest cost"),
                          "net_value": ("net", "value"), "max_confirmed_outcomes": ("confirmed", "outcomes", "most")}
            if not any(w in low for w in goal_words[q["objective"]]):
                flags.append("goal not stated")
            if "budget" not in low and f"{q['budget_usd']:g}" not in t.replace(",", ""):
                flags.append("budget not mentioned")
            if f"{q['secondary_limit_pct']:g}%" not in t.replace(" %", "%") and "limit" not in low:
                flags.append("secondary limit not mentioned")
            if len(t) < 200:
                flags.append(f"short ({len(t)} chars)")
            if len(t) > 1100:
                flags.append(f"long ({len(t)} chars)")
            if re.search(r"\b(entries|pair|fundable|rank_key|scope_\d+\|)", t):
                flags.append("internal jargon")
            out.append((len(flags), r["case_id"], flags, t))
    return sorted(out, key=lambda x: -x[0])
