"""Paths and the provisional rules. Everything else in DESIGN.md is fixed by the data or the spec."""
import os
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
# Everything that is not source code (the dataset, .env, the model cache, runs,
# traces, output.csv) lives in one work folder outside the repository: ORCH_WORK_DIR.
ROOT = Path(os.environ.get("ORCH_WORK_DIR") or CODE_DIR / "work").resolve()
DATASET = ROOT / "dataset"
BRIEFS = DATASET / "campaign_briefs"
OUTPUT_CSV = ROOT / "output.csv"
TRACE_DIR = ROOT / "traces"
CACHE_DIR = ROOT / ".cache"
RUNS_DIR = ROOT / "runs"

SCORED_REQUESTS = DATASET / "marketing_requests.csv"
SAMPLE_REQUESTS = DATASET / "sample_marketing_requests.csv"
SAMPLE_OUTPUT = DATASET / "sample_output.csv"

OUTPUT_HEADER = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]

# ---------------------------------------------------------------------------
# PROVISIONAL RULES (user-approved 2026-12-12, DESIGN.md §17).
# The 37 samples neither confirm nor refute these. Every case that exercises one
# is tagged in its trace and listed in evaluation/evaluation.md.
# ---------------------------------------------------------------------------
PROVISIONAL_RULES = {
    # A1: several visible ad_limits rows for one (scope, ad): the latest effective_on
    # (tie: latest reported_on) replaces the rest. Backed by reason text
    # ("Earlier provisional ..." vs "Current signed ..."), not by a sample.
    "A1": "latest_limit_row_replaces_earlier",
    # A3: a pooled (ad, scope) is pending if any of its deliveries is pending, so a
    # confirmed count is never pooled with a missing one. Never fires in this dataset.
    "A3": "any_pending_delivery_makes_pair_pending",
    # A4: incentive_cost_usd is charged once per qualifying outcome in net_value.
    # Backed by question wording ("per-order offer credit"), not by a sample.
    "A4": "incentive_cost_is_per_outcome",
    # A7: one-block questions (oneblock.py: ask_of, block_usd, measure_value; applied in allocator.allocate).
    # 20 scored cases: 10 single-block questions, 10 either-or reservation questions. The measure is read
    # from the request's own projection sentence: projected_outcomes = floor(block x outcomes / spend),
    # projected_net = projected_outcomes x (unit value - incentive) - block. No projection sentence: the
    # per-dollar ranking is the fallback. No sample is a one-block question, so neither measure nor the
    # fallback is confirmed by a worked example. Risk: a different reading of "project" (no rounding, or
    # rounding per delivery) could pick the other block.
    "A7": "one_block_measure_from_request_text_else_per_dollar",
    # A8: fixed booking options (fixedoptions.py: parse, evaluate, explain; applied in allocator._fixed, routed
    # by router.route). 2 scored cases (case_293, case_442). Every combination of whole options, each at most
    # once, options booking the same (ad, market) never combined; valid = budget, scope and ad caps, the
    # request's secondary limit on combined projected counts, and any "cap in every funded market"; best =
    # most projected outcomes, ties to less spend. No sample covers it. Risk: "overlaps" could mean only the
    # listed pairs, or projections could be meant to be re-derived from history; both readings agree here.
    "A8": "fixed_options_best_valid_combination",
}
