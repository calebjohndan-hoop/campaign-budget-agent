"""Token usage and cost report from a run's usage ledger (spec: Token Usage and Cost Analysis).

  python evaluation/usage_report.py --run <run_name> [--out PATH]

fresh        = calls sent to a provider in this run (tokens billed now)
cache-served = answers replayed from the on-disk response cache (no provider call in this run; the tokens are
               those of the original call, billed when that call was first made, shown as embodied cost)
Per-request averages divide by the number of scored requests (dataset/marketing_requests.csv), not run-log lines.
"""
import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from config import CODE_DIR, RUNS_DIR, SCORED_REQUESTS  # noqa: E402


def money(x):
    return "n/a" if x is None else f"${x:,.4f}"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    rd = RUNS_DIR / a.run
    usage = [json.loads(x) for x in (rd / "usage.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    log = [json.loads(x) for x in (rd / "run_log.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    latest = {r["case_id"]: r for r in log}  # run_log also holds --redo reruns; the last line per case is the live one
    with SCORED_REQUESTS.open(encoding="utf-8", newline="") as f:
        n_req = sum(1 for _ in csv.DictReader(f))
    assert len(latest) == n_req, f"run covers {len(latest)} cases, expected {n_req} scored requests"
    prices = json.loads((CODE / "prices.json").read_text(encoding="utf-8"))
    agg = defaultdict(lambda: defaultdict(int))
    for u in usage:
        key = (u["provider"], u["model"])
        src = "cache" if u["cached"] else "fresh"
        g = agg[key]
        g[f"{src}_calls"] += 1
        g[f"{src}_in"] += u["prompt_tokens"]
        g[f"{src}_out"] += u["completion_tokens"]
        g[f"{src}_pcached"] += u.get("provider_cached_tokens", 0)
        g[f"{src}_thoughts"] += u.get("thoughts_tokens", 0)
        g["rejected"] += 1 if u.get("rejected") else 0
        g[f"stage:{u.get('stage', u['purpose'])}"] += u["prompt_tokens"] + u["completion_tokens"]

    def cost(prov, model, tin, tout):
        p = prices.get(f"{prov}/{model}")
        return None if p is None else tin / 1e6 * p["input"] + tout / 1e6 * p["output"]

    tiers = defaultdict(int)
    for r in latest.values():
        tiers[r.get("tier") or "deterministic"] += 1
    L = [f"# Token usage and cost: run `{a.run}`", "",
         f"Scored requests: **{n_req}** (final routes: " + ", ".join(f"{k} {v}" for k, v in sorted(tiers.items())) + "). "
         f"Per-request averages divide by these {n_req}; the run log has {len(log)} lines because `--redo` reruns "
         "append a line per rerun case, and the tokens of those reruns are included in the totals below.",
         "Prices: `prices.json` (USD per 1M tokens, provider list prices). No API keys or configuration values appear here.", "",
         "**Fresh** = sent to the provider in this run. **Cache-served** = replayed from the on-disk response cache, so no call "
         "was made in this run; its cost is shown as *embodied* (what the original call cost when it was made).", "",
         "## Per model", "",
         "| Provider | Model | Source | Calls | Input tokens | of which provider-cached | Output tokens | of which thinking | Total tokens | Est. cost |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    tot = defaultdict(float)
    unknown = False
    for (prov, model), g in sorted(agg.items()):
        for src, label in (("fresh", "fresh"), ("cache", "cache-served (embodied)")):
            calls = g[f"{src}_calls"]
            if not calls:
                continue
            tin, tout = g[f"{src}_in"], g[f"{src}_out"]
            c = cost(prov, model, tin, tout)
            unknown |= c is None
            L.append(f"| {prov} | {model} | {label} | {calls} | {tin:,} | {g[f'{src}_pcached']:,} | {tout:,} | "
                     f"{g[f'{src}_thoughts']:,} | {tin + tout:,} | {money(c)} |")
            for k, v in (("calls", calls), ("in", tin), ("out", tout), ("cost", c or 0)):
                tot[f"{src}_{k}"] += v
    L += ["", "## Overall", "",
          "| Source | Calls | Input tokens | Output tokens | Total tokens | Tokens per request | Est. cost | Cost per request |",
          "|---|---|---|---|---|---|---|---|"]
    for src, label in (("fresh", "Fresh (sent in this run; est. paid-tier cost)"), ("cache", "Cache-served (embodied)")):
        t_all = tot[f"{src}_in"] + tot[f"{src}_out"]
        L.append(f"| {label} | {int(tot[f'{src}_calls'])} | {int(tot[f'{src}_in']):,} | {int(tot[f'{src}_out']):,} | "
                 f"{int(t_all):,} | {t_all / n_req:,.0f} | {money(tot[f'{src}_cost'])} | {money(tot[f'{src}_cost'] / n_req)} |")
    t_in, t_out = tot["fresh_in"] + tot["cache_in"], tot["fresh_out"] + tot["cache_out"]
    t_cost = tot["fresh_cost"] + tot["cache_cost"]
    L.append(f"| **All (as if run from an empty cache)** | {int(tot['fresh_calls'] + tot['cache_calls'])} | {int(t_in):,} | "
             f"{int(t_out):,} | {int(t_in + t_out):,} | {(t_in + t_out) / n_req:,.0f} | {money(t_cost)} | {money(t_cost / n_req)} |")
    days = defaultdict(lambda: defaultdict(float))  # by UTC day: the first full run and the later --redo reruns
    for u in usage:
        d = days[time.strftime("%Y-%m-%d", time.gmtime(u["ts"]))]
        src = "cache" if u["cached"] else "fresh"
        d[f"{src}_calls"] += 1
        d[f"{src}_tok"] += u["prompt_tokens"] + u["completion_tokens"]
        d[f"{src}_cost"] += cost(u["provider"], u["model"], u["prompt_tokens"], u["completion_tokens"]) or 0
    L += ["", "## By UTC day (the full run, then the `--redo` reruns inside the same run)", "",
          "| Day | Fresh calls | Fresh tokens | Fresh est. cost | Cache-served calls | Cache-served tokens |",
          "|---|---|---|---|---|---|"]
    for day, d in sorted(days.items()):
        L.append(f"| {day} | {int(d['fresh_calls'])} | {int(d['fresh_tok']):,} | {money(d['fresh_cost'])} | "
                 f"{int(d['cache_calls'])} | {int(d['cache_tok']):,} |")
    L += ["", "## Tokens by stage (fresh + cache-served)", "", "| Model | Stage | Tokens |", "|---|---|---|"]
    for (prov, model), g in sorted(agg.items()):
        for k, v in sorted(g.items()):
            if k.startswith("stage:"):
                L.append(f"| {model} | {k[6:]} | {v:,} |")
    pc = sum(g["fresh_pcached"] for g in agg.values())
    L += ["", "## Notes", "",
          "- Two kinds of cache: **cache-served** rows were answered from this project's on-disk response cache (no "
          "request sent); **provider-cached** input tokens were sent but matched the provider's own prompt cache "
          "(Groq `cached_tokens`, Gemini `usageMetadata.cachedContentTokenCount`). "
          f"Provider-cached input in fresh calls: {pc:,} tokens, priced at the full input rate here, so cost is an upper bound.",
          "- Gemini output tokens include thinking tokens (`thoughtsTokenCount`), which Google bills as output.",
          f"- Generations the provider returned but the agent could not use (for example cut off at the output limit) "
          f"are counted: {sum(g['rejected'] for g in agg.values())} call(s). Calls Groq rejected with HTTP 400 "
          "before returning usage report no token counts and are not included.",
          "- **Gemini cost is an estimate; the amount actually billed was $0.** The run used the Gemini API free tier, "
          "which charges nothing. Gemini rows show what the same tokens would cost at paid-tier list prices "
          "(`prices.json`; Flash-Lite input priced at the text rate, so vision-call image tokens are priced as text). "
          "Gemma 4 models have no paid tier, so they show $0.",
          "- The Groq calls used the Groq free tier, so they were also billed $0 in practice; Groq rows show Developer-plan list prices.",
          "- Deterministic-route cases make no model call."]
    if unknown:
        L.append("- Some models have no price in `prices.json`; their cost shows n/a and is excluded from totals.")
    out = Path(a.out) if a.out else rd / "usage_report.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    sys.exit(main())
