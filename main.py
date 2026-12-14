"""Campaign budget agent: one plan per request -> output.csv.

  python main.py                         # scored requests -> ./output.csv
  python main.py --requests sample --out $ORCH_WORK_DIR/runs/sample_output.csv
  python main.py --preflight             # provider and vision checks only

Mode 'deterministic' (step 2) uses only the data layer: no model call is made.
The file is written to a temp path, validated, and only then moved into place;
an invalid file fails the run and is left beside the target for inspection.
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from config import CODE_DIR, RUNS_DIR, OUTPUT_CSV, OUTPUT_HEADER, PROVISIONAL_RULES, SAMPLE_REQUESTS, SCORED_REQUESTS, TRACE_DIR  # noqa: E402
from plan import a1_note, deterministic_plan  # noqa: E402
from tools.bundle import gather  # noqa: E402
from tools.requests import load_requests  # noqa: E402
from validate_output import validate  # noqa: E402
from writer import clean, row  # noqa: E402


def trace(plan, b, run_id, extra=None, mode="deterministic"):
    """Per-case trace: what was retrieved, what was decided, which provisional rules applied."""
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    res = plan["_alloc"]
    t = {
        "run_id": run_id, "case_id": plan["case_id"], "mode": mode,
        "request": {k: v for k, v in b["request"].items() if k != "question"},
        "retrieved": {
            "brief": b["brief"]["file"], "scopes": sorted(b["scopes"]),
            "deliveries_visible": [d["delivery_id"] for d in b["deliveries"]],
            "deliveries_hidden_after_as_of": b["hidden_deliveries_after_as_of"],
            "comparisons": [{"comparison_id": c["comparison_id"], "completed": c["completed"]} for c in b["comparisons"]],
            "segments": len(b["segments"]), "peer_rows": len(b["peers"]),
            "limits": {f"{a}|{s}": {"chosen": (v["chosen"] or {}).get("limit_id"),
                                    "visible": [r["limit_id"] for r in v["visible"]],
                                    "future": [r["limit_id"] for r in v["future"]], "tags": v["tags"]}
                       for (s, a), v in b["limits"].items()},
        },
        "pairs": [{"pair": f"{e['ad_variant_id']}|{e['scope']['scope_id']}", "rank_key": e["_"]["rank_key"],
                   "pool": {k: e["_"]["pool"][k] for k in ("delivery_ids", "spend", "outcome_status", "outcomes",
                                                          "secondary_status", "numerator", "denominator",
                                                          "pending", "sources", "tags")}}
                  for e in b["entries"]],
        "ineligible_pairs": [f"{e['ad_variant_id']}|{e['scope']['scope_id']}" for e in b["ineligible_entries"]],
        "allocation_notes": [{**n, "pair": "|".join(n["pair"]),
                              "bounds": {k: (None if v == float("inf") else v) for k, v in n.get("bounds", {}).items()}}
                             for n in res["notes"]],
        "held": res["held"],
        "provisional_tags": b["provisional_tags"],
        "output": clean({k: plan[k] for k in ("allocations", "unallocated")}),
        "agent": extra or {},
    }
    d = TRACE_DIR / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{plan['case_id']}.json").write_text(json.dumps(t, indent=1, ensure_ascii=False, default=str),
                                                encoding="utf-8")


PROGRESS_EVERY = int(os.getenv("PROGRESS_EVERY", "25"))


def run(requests_path, out_path, mode, run_name, only=None, redo=None):
    """Resumable run. Each finished case is appended to run_log.jsonl (the checkpoint) before the next starts,
    so a rate limit or crash never loses finished work: rerun the same command to resume."""
    run_dir = RUNS_DIR / run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    ckpt = run_dir / "run_log.jsonl"
    if mode == "model":
        import llm
        llm.settings()  # fail fast on missing env, before any work
        for w in llm.check_endpoints():
            print(f"WARNING: {w}", flush=True)
        print("routes: " + "; ".join(f"{k} -> {', '.join(v)}" for k, v in llm.settings().items()), flush=True)
        llm.set_ledger(run_dir / "usage.jsonl")
    done = {}
    if ckpt.exists():  # append-only; the latest record per case wins; a line cut off by a crash is skipped
        for line in ckpt.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line) if line.strip() else None
            except json.JSONDecodeError:
                print(f"checkpoint: skipped one unreadable line in {ckpt.name}", flush=True)
                continue
            if rec:
                done[rec["case_id"]] = rec
    reqs = load_requests(requests_path)
    # a case that wanted a model but got its no-model plan (daily caps, stopped run) is retried on the next run
    retry = {c for c, r in done.items() if r.get("pending_model")} if mode == "model" else set()
    retry |= set(redo or ())  # cases named for a rerun after a fix; every other finished case is kept
    todo = [r for r in reqs if (r["case_id"] not in done or r["case_id"] in retry) and (not only or r["case_id"] in only)]
    bundles, routes = {}, {}
    if mode == "model":  # spend model calls where they earn points: highest expected value first
        from router import priority, route
        for r in todo:
            bundles[r["case_id"]] = b0 = gather(r)
            routes[r["case_id"]] = route(b0)
        order = {r["case_id"]: i for i, r in enumerate(reqs)}
        todo.sort(key=lambda r: (priority(*routes[r["case_id"]]), order[r["case_id"]]))
        counts = Counter(priority(*routes[r["case_id"]]) for r in todo)
        print("value order: " + ", ".join(f"{n} {lab}" for k, lab in enumerate(
            ("creative/test/comparison", "net_value unit value in text", "other investigated", "rationale only",
             "no model needed")) if (n := counts.get(k))), flush=True)
    print(f"run {run_name}: {len(done) - len(retry & set(done))} cases done, {len(todo)} to do "
          f"({len(retry)} retried after an earlier daily cap) (mode={mode})", flush=True)
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock, stop, counter = threading.Lock(), threading.Event(), {"n": 0, "errors": 0}
    models = []
    if mode == "model":
        import llm
        models = llm.text_endpoints()
    workers = int(os.getenv("WORKERS", str(max(1, len(models)))))

    def one(req):
        cid, t0, tr = req["case_id"], time.time(), {}
        status, pending = None, False
        try:
            if stop.is_set():  # a fatal error (auth) stopped model work: keep the CSV complete with the no-model plan
                b = gather(req)
                plan = deterministic_plan(b)
                status, pending = "none: run stopped before this case", True
            elif mode == "model":
                import agent
                import llm
                b0 = bundles.pop(cid, None) or gather(req)
                tier, why = routes.get(cid) or __import__("router").route(b0)
                tr["route_reasons"] = why
                model = agent.choose_model(b0, tier, models)
                try:
                    plan, b = agent.run_case(req, tr, model, tier)
                finally:
                    if model:
                        llm.release(model)
            else:
                b = gather(req)
                plan = deterministic_plan(b)
        except Exception as e:
            import llm
            b = gather(req)
            plan = deterministic_plan(b)
            if isinstance(e, llm.DailyCapReached):
                status, pending = "none: daily caps reached; no-model plan kept, retried after the reset", True
                tr["fallback"] = f"daily caps: {str(e)[:160]}"
            elif isinstance(e, llm.LLMFatal):
                stop.set()
                print(f"MODEL WORK STOPPED at {cid}: {e}. Remaining cases keep their no-model plan; "
                      "rerun the same command to retry them.", flush=True)
                status, pending = "none: run stopped (fatal provider error)", True
                tr["fallback"] = f"fatal: {str(e)[:160]}"
            else:
                with lock:
                    counter["errors"] += 1
                print(f"  {cid}: ERROR {type(e).__name__}: {e} -> deterministic fallback", flush=True)
                tr["fallback"] = f"exception: {type(e).__name__}: {e}"
        if note := a1_note(b):  # provisional rule A1 decided a cap: say which row, in the CSV itself
            plan["rationale"] = (plan["rationale"].rstrip() + " " + note).strip()
        trace(plan, b, run_name, extra=tr, mode=mode)
        rec = {"case_id": cid, "mode": mode, "tier": tr.get("tier"), "model": tr.get("model"), "row": row(plan),
               "provisional_tags": b["provisional_tags"], "held": plan["_alloc"]["held"], "fallback": tr.get("fallback"),
               "dropped_directives": len(tr.get("dropped_directives", [])), "seconds": round(time.time() - t0, 1)}
        used = []
        if mode == "model":
            import llm
            used = llm.touched(cid)
        if status is None and tr.get("model_capped"):  # some model step hit the daily caps: redo after the reset
            status, pending = ("partial: daily caps hit mid-case; retried after the reset" if used else
                               "none: daily caps reached; no-model plan kept, retried after the reset"), True
        if status is None:
            if used:
                status = "model" if not tr.get("fallback") else "partial: model calls made, plan fell back"
            elif tr.get("fallback"):
                status = "none: error before any model answered; no-model plan kept"
            else:
                status = "none: no model needed (deterministic route)" if mode == "model" else "none: deterministic mode"
        rec.update({"models": used, "model_status": status, "pending_model": pending,
                    "prompt_version": llm.PROMPT_VERSION if mode == "model" else None,
                    "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        with lock:
            with open(ckpt, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            done[cid] = rec
            counter["n"] += 1
            n = counter["n"]
        if n % PROGRESS_EVERY == 0 or n == len(todo):
            with lock:
                recs = [done[r["case_id"]] for r in reqs if r["case_id"] in done]
            day = __import__("llm").day_summary() if mode == "model" else "n/a"
            print(f"PROGRESS {n}/{len(todo)} this run | done {len(recs)}/{len(reqs)} | with a model "
                  f"{sum(1 for x in recs if x.get('models'))} | waiting for quota "
                  f"{sum(1 for x in recs if x.get('pending_model'))} | today: {day}", flush=True)
        print(f"  [{n}/{len(todo)}] {cid} {rec['tier'] or ''} {(rec['model'] or '').split('/')[-1]} {rec['seconds']}s "
              f"alloc={len(plan['allocations'])} unalloc={plan['unallocated']} dropped={rec['dropped_directives']}"
              f"{' FALLBACK' if rec['fallback'] else ''}", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, todo))
    errors = counter["errors"]
    if mode == "model":
        import llm
        print("requests per day: " + llm.day_summary(), flush=True)
    missing = [r["case_id"] for r in reqs if r["case_id"] not in done]
    if missing:
        print(f"{len(missing)} cases not done yet (filtered run); CSV not written.")
        return 0
    tmp = Path(str(out_path) + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(OUTPUT_HEADER)
        for r in reqs:
            w.writerow(done[r["case_id"]]["row"])
    problems = validate(tmp, requests_path)
    tags = {}
    for r in reqs:
        for t in done[r["case_id"]]["provisional_tags"]:
            tags.setdefault(t, []).append(r["case_id"])
    import gate
    flagged = {}
    for r in reqs:
        if gate.phrases(r):  # only requests with booking wording need their scopes gathered
            if hits := gate.unclaimed(r, gather(r)["scopes"]):
                flagged[r["case_id"]] = hits
    summary = {"run": run_name, "mode": mode, "requests": str(requests_path), "rows": len(reqs),
               "valid": not problems, "provisional_rules": PROVISIONAL_RULES, "provisional_cases": tags,
               "fallbacks": [r["case_id"] for r in reqs if done[r["case_id"]]["fallback"]], "errors_this_session": errors,
               "model_status": dict(Counter(done[r["case_id"]].get("model_status", "unknown") for r in reqs)),
               "pending_model": [r["case_id"] for r in reqs if done[r["case_id"]].get("pending_model")],
               "unclaimed_booking_wording": flagged}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    if problems:
        print(f"RUN FAILED VALIDATION ({len(problems)} errors); file left at {tmp}")
        for e in problems[:30]:
            print("  -", e)
        return 1
    os.replace(tmp, out_path)
    print(f"wrote {out_path} ({len(reqs)} rows, valid). log: {ckpt}")
    for k, v in summary["model_status"].items():
        print(f"  {v:4d} {k}")
    for t, cs in tags.items():
        print(f"  provisional {t}: {len(cs)} cases")
    print(f"  booking wording no parser claimed (gate.unclaimed): {len(flagged)} "
          + "; ".join(f"{c} {v}" for c, v in flagged.items()))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default="scored", help="'scored', 'sample', or a CSV path")
    ap.add_argument("--out", default=None)
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--mode", choices=["model", "deterministic"], default="model")
    ap.add_argument("--run-name", default=None, help="checkpoint folder under $ORCH_WORK_DIR/runs; reuse it to resume")
    ap.add_argument("--redo", default=None, help="comma-separated case_ids to rerun inside an existing run (after a fix)")
    ap.add_argument("--only", default=None, help="comma-separated case_ids (debugging; CSV is written only when all are done)")
    a = ap.parse_args(argv)
    if a.preflight:
        import preflight
        return preflight.main()
    path = {"scored": SCORED_REQUESTS, "sample": SAMPLE_REQUESTS}.get(a.requests, Path(a.requests))
    out = Path(a.out) if a.out else (OUTPUT_CSV if path == SCORED_REQUESTS else RUNS_DIR / "sample_output.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    name = a.run_name or f"{'scored' if path == SCORED_REQUESTS else 'sample'}-{a.mode}"
    only = set(a.only.split(",")) if a.only else None
    redo = set(a.redo.split(",")) if a.redo else None
    return run(path, out, a.mode, name, only, redo)


if __name__ == "__main__":
    sys.exit(main())
