# Evaluation: run `final`

Requests: `marketing_requests.csv` (500 cases). Generated 2026-12-14 11:39 UTC by `evaluation/main.py`, which recomputes every check from the raw tables with its own queries.

Verdict: **FAIL** if a hard check fails, **WARN** if only soft checks flag, **PASS** otherwise.

| Verdict | Cases |
|---|---|
| PASS | 498 |
| WARN | 2 |

## Checks

| Check | What it tests | Hard fails | Soft flags |
|---|---|---|---|
| E1 | cited ids exist and belong to the case | 0 | 0 |
| E2 | cited records visible at as_of | 0 | 0 |
| E3 | funded pairs cite deliveries, scope, limit in force (soft) | 0 | 0 |
| R1 | metrics match an independent recompute | 0 | 0 |
| R2 | creative claims supported by cited evidence | 0 | 0 |
| R3 | completed-test findings and element credit | 0 | 0 |
| R4 | proposed test design, cost and timing | 0 | 0 |
| R5 | rationale numbers, budget and limit | 0 | 0 |
| D1 | budget reconciles | 0 | 0 |
| D2 | funded scopes eligible and owned | 0 | 0 |
| D3 | shared scope caps | 0 | 0 |
| D4 | ad limit in force at as_of | 0 | 0 |
| D5 | funded pairs pass the secondary limit | 0 | 0 |
| D6 | no fundable pair with room left while money is unallocated | 0 | 0 |
| D7 | one-block question: one booking at its signed block price; fixed options booked whole; booking wording no parser claimed (soft) | 0 | 2 |
| D8 | net_value, one-block and fixed-option dollars recomputed from raw data (own SQL, own greedy) | 0 | 0 |

## Model involvement

Which model touched each case is recorded per case in the run log and shown in the Models column below. A case no model touched carries the code-only plan; its verdict is for that plan.

| Model status | Cases |
|---|---|
| model | 492 |
| none: no model needed (deterministic route) | 8 |

## Provisional-rule cases

Cases that depend on a rule the worked samples do not settle (DESIGN.md §17), by rule:

| Rule | Meaning | Cases |
|---|---|---|
| A1 | latest_limit_row_replaces_earlier | 142 |
| A3 | any_pending_delivery_makes_pair_pending | 0 |
| A4 | incentive_cost_is_per_outcome | 10 |
| A7 | one_block_measure_from_request_text_else_per_dollar | 20 |
| A8 | fixed_options_best_valid_combination | 2 |
| A1_decisive | the latest limit row is not the lowest visible row | 8 |

## WARNs

Both WARNs come from the soft D7 wording gate: each request contains "at most one" in a sentence that limits errors per open item, not bookings, so no booking parser claims it. Both plans were reviewed and are handled correctly by the worst-case rate check.

The per-case verdict table is kept out of this repository; `python evaluation/main.py` regenerates it locally.
