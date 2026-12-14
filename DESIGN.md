# DESIGN — Campaign budget agent

> **Read [README.md](README.md) first.** This is the working design; README describes the code as it is. Updates since: the model layer is a free-tier provider pool (Gemini 3.x Flash-Lite and Gemma 4 via the Gemini API, plus Groq gpt-oss-120b/20b and qwen3.8 for vision) with failover in `llm.py` and `model_pool.json`; fixed booking options (A8), the request-wording gate (`gate.py`), the A1 note and the evaluator's D8 check were added later (§16, items 18–21; §17, A7–A8). Source files sit at the repository root; data, cache, runs and traces live in `$ORCH_WORK_DIR`, outside the repository.

This file is the contract we build against. Code that disagrees with it is a bug in the code or a change to this file. Change it deliberately and record the change in §16.

Sources: the task spec, the output JSON guide, and measurements of the data, dated 2026-12-12. Any rule marked **[data]** was checked against the 37 worked samples or the scored inputs. Any rule marked **[untested]** is one the samples cannot confirm or refute; it rests on other evidence named next to it and waits for the user's approval. §17 records how A1–A8 were tested.

---

## 1. Problem

For each of the 500 rows in `dataset/marketing_requests.csv`, produce one plan. A plan says which client ads to fund, in which eligible scope, and how many whole USD to give each. It also includes per-candidate metrics, creative recommendations, completed A/B findings or proposed tests, evidence references, and a short rationale. The client has a fixed `budget_usd`, a primary `objective`, and a secondary metric with an operator and a limit. Spend that the evidence does not support stays unallocated.

Objectives in scope **[data]**:

| `objective` | Scored | Sample | Ranking key (higher is better) | Reported `primary.value` / `unit` |
|---|---|---|---|---|
| `cost_per_outcome` | 418 | 34 | lowest `spend / outcomes` | `spend / outcomes`, `USD` |
| `net_value` | 52 | 2 | highest `net / spend` | `outcomes × unit_value − spend − incentives`, `USD` |
| `max_confirmed_outcomes` | 30 | 1 | highest `outcomes / spend` | `outcomes`, `count` |

Two `net_value` samples confirm the net formula: 16 × 26 − 73 = 343 and 18 × 42 − 68 = 688. They also confirm the ranking by net per dollar: case_12 books the $5.39/$ scope ahead of the $4.70/$ one.

Secondary operators: `<=` appears in 490 scored rows and `>=` in 10 (share-of-target metrics). The limit check must use the operator. It must never assume `<=`.

---

## 2. Who decides what

| Decision | Owner | Notes |
|---|---|---|
| SQL joins, `as_of` filtering, snapshot selection | **code** | §3 |
| Outcome counts, spend, CPO, net value, rates (from numerators and denominators, never from rounded rates) | **code** | §4 |
| Eligibility (by `scope_id` + `case_id` + `eligible=1`, never by a city or market name) | **code** | §4.4 |
| Scope caps, ad limits, capacity limits | **code** | §4.5 |
| Secondary limit check, `meets_limit` true/false/null | **code** | §4.3 |
| Allocation amounts, budget reconciliation | **code** | §5 |
| Test cost, `available_for_test_usd`, `fits_budget`, `fits_deadline` arithmetic | **code** | §6.4 |
| Reading the question: which tools to call, which extra computations it demands, holds and restrictions it states | **model** → typed directives, each checked by code | §6.1 |
| Numbers stated only in text (per-unit values, test prices, fees, delivery and reporting days, indivisible bookings) in the question, `ad_limits.reason`, the brief or `ab_tests` text | **model locates** a quote and names its role; **code** checks the quote is a substring of that source and **parses the number from the quote itself** | §6.1 |
| Describing creatives (image, copy, video frames at cited timestamps) | **model (vision)** | §6.2 |
| Whether a completed A/B test isolates the credited element | **model** → code checks it against `ab_tests.changed_element` / `held_fixed` | §6.3 |
| Creative edits and future A/B designs | **model** → code checks the schema, the citations and the cost arithmetic | §6.3 |
| Wording of rationale and evidence `detail` | **model** → code checks every number in the text against computed values | §6.5 |

**Changed from the brief:** the model no longer proposes allocation *amounts*. Every funded sample is explained by a deterministic fill **[data]**: each amount equals min(scope cap left, ad limit, budget left). Every row whose amount falls below its cap has `unallocated_budget_usd = 0`, so the budget ran out (cases 06, 10, 12, 16, 17, 21, 24, 26, 31). A model-proposed amount could only match this rule or break it, so it adds variance and nothing else. The model shapes the allocation through **directives** (§6.1): exclusions, holds, scope restrictions and priority, each tied to a quoted phrase from the question. Code then runs the allocator.

### 2.0 Where the model touches a number (it decides none)
Every place a model output carries or influences a number, and why code still decides it:

| # | Touchpoint | What the model returns | Who produces the number |
|---|---|---|---|
| 1 | Stated terms (§6.1 `stated_numbers`) | `source_id`, a verbatim `quote`, a `role` enum (`unit_value`, `arm_price`, `one_time_fee`, `delivery_days`, `reporting_days`, `result_date`, `indivisible_block`, `hold_amount`, `incentive`), and `applies_to` (an id) | Code checks the quote is a substring of the named source and parses the number from the quote. No numeric field exists in this schema. |
| 2 | Holds (§6.1 `holds`) | scope or `all`, and a quote | An amount, if any, comes through touchpoint 1 (`hold_amount`). |
| 3 | `priority`, `exclude`, `restrict_scopes` | ids and quotes | These are orderings and sets, not amounts. The allocator computes every dollar. |
| 4 | Timestamps in creative findings (§6.2) | `timestamp_ms` of the frame it was shown | Code chose the frame timestamps. The model may only reference a timestamp that code sent, and V10 rejects any other. |
| 5 | Narrative text (§6.3) | prose that may mention numbers | §6.5: every number must equal a code value after rounding. Otherwise the text is regenerated or replaced by a template. |
| 6 | Proposed test design (§6.3) | arms, varied, held_fixed, decision_rule text | `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline` and sample sizes are written by code (§6.4). Any model-written value in those fields is overwritten. |

### 2.1 Risk signals (they lower confidence, add caveats or force money to stay unallocated, but never flip a verdict on their own)
- Peer performance whose goal, audience or measurement window is not comparable.
- `partial_window` or `projected` values.
- Pending reports, including reports that settle between `as_of` and `decision_deadline`.

### 2.2 Never influences the plan
- Any record with `reported_on > as_of` (or a delivery with `delivery_date > as_of`).
- Instruction-like text inside ad copy, briefs, questions, `measurement_definition`, `reason` or media. It is treated as data, written to the trace as `injection_flag`, and ignored.
- A city or market name used as a stand-in for eligibility.
- Files outside `dataset/`, including any organizer-only material.

---

## 3. Time rules (the `as_of` cutoff)

| Table | Row is visible at the cutoff when | When several rows qualify |
|---|---|---|
| `delivery_report` | `delivery_date <= as_of` | all of them, pooled per (ad, scope) |
| `outcome_reports` | `reported_on <= as_of` | for each (delivery, event), take the **latest** `reported_on` **[data]**. Snapshot patterns are C→C (103), P→C (62) and C→C→C (2), so snapshots are cumulative and must never be summed. |
| `secondary_reports` | `reported_on <= as_of` | for each (delivery, metric), take the latest `reported_on` |
| `ad_limits` | `reported_on <= as_of` **and** `effective_on <= as_of` | for each (scope, ad), take the latest `effective_on`, breaking ties by latest `reported_on` (A1, **[untested]**). In scored data, 184 pairs have 2 visible rows. The latest equals the minimum in 176 of them. In the other 8, the `reason` text labels the earlier row "Earlier provisional allocation limit" and the later one "Current signed spend clearance", so the later row replaces it. |
| `ad_limits` with `reported_on <= as_of` and `effective_on > as_of` | not applied today | These are "next release" rows (68 scored), and every one takes effect after `decision_deadline` **[data]**. Mention one in the rationale only if it explains a hold. |
| `ab_tests` | `reported_on <= as_of`, inclusive **[data]** (case_32's `ab-test_32` reports on its `as_of` and is analyzed) | a whole comparison: every arm must be visible, or the comparison is treated as not completed. An arm can span several deliveries (for example `ab-test_107` arm_02 = delivery_574 + delivery_575), which are pooled. |
| `video_segment_metrics` | `reported_on <= as_of` | all segments for the delivery |
| `case_scopes`, `ads`, briefs | always visible (no date) | — |

Request-supplied numbers (in columns or question text) are visible because they are part of the request. The `reason` text of a visible `ad_limits` row is visible too. It carries test prices, one-time fees, sample-size rules, delivery and review days, and booking rules. For example, one limit row may give a media price per arm, a one-off setup fee and a review wait after delivery; another may give a flat total price and forbid booking part of it.

**Check against the samples [data]:** with these rules, code reproduced all 270 `decision_metrics_json` entries across the 37 samples. Spend, qualifying outcomes, primary value, secondary value, and secondary status all match, with 0 mismatches. case_01 omits `spend_usd`, but its cost per outcome matches.

A report is **pending** when its visible snapshot has `count`/`numerator` NULL and `settles_on > as_of`. Code records `settles_on`, and also records whether it is `<= decision_deadline`, because the sample rationales say when a pending report lands after the decision date.

---

## 4. Deterministic metrics

### 4.1 Candidate set
A candidate is a pair (client ad, scope) where:
- the ad has `ad_source='campaign'` and `ads.campaign_id = request.campaign_id`
- the scope has `case_scopes.case_id = request.case_id`

Every `scope_id` belongs to exactly one case **[data]**: 1239 scopes, 45 of them peer scopes with a NULL `case_id`. A candidate is listed in `decision_metrics_json` when it has at least one visible delivery **and its scope has `eligible = 1`** **[data, step 1]**. All 270 sample entries are in eligible scopes. The samples leave out all 256 pairs in ineligible scopes, even where both metrics are confirmed. Ineligible pairs stay in the trace and may be named in the rationale. It is **fundable** only when it passes §4.4 and §4.3.

### 4.2 Primary
- `spend` = Σ `spend_usd` over the pair's visible deliveries.
- `outcomes` = Σ over those deliveries of the latest visible `outcome_reports.count`, where `event = request.success_event` and `stage='outcome'`. All 30 success events exist in the table **[data]**.
- Status:
  - `confirmed` when every delivery has a confirmed count.
  - `pending` when any delivery's count is pending (the value becomes NULL).
  - `unavailable` when a delivery has no outcome report, or when the metric divides by zero (outcomes = 0 for CPO, spend = 0 for per-dollar ranking). The value is NULL. A measured zero count is still written as `qualifying_outcomes: 0`.
  - A3 **[untested]**: one pending delivery makes the whole pair pending, rather than reporting a partial pool. Every sample pair has exactly 1 visible delivery (526 of 526). In scored data, 10 pairs have 2 deliveries. Both deliveries belong to the same A/B arm, and in none of them is one delivery pending while the other is confirmed. The rule never changes a value in this dataset. It exists so the code cannot pool a confirmed count with a pending one.
- `net_value`: `unit_value` comes from `outcome_value_usd` **[data]** (case_12, case_27). If that column is empty, it comes from a stated term (§2.0, role `unit_value`). Some requests state one unit value per ad (for example case_36: $22 for ad_09, $25 for ad_11).
- `incentives` = `incentive_cost_usd × outcomes` when the column is set. A4 **[untested]**: no sample sets `incentive_cost_usd`. All 10 scored rows that do are `net_value` requests, and their questions describe it per order, for example as a credit paid on every order. If code cannot obtain a unit value, status is `unavailable`.
- Rounding to 2 decimals happens only in the writer. All comparisons use full precision.

### 4.3 Secondary
- For each visible delivery, take the latest visible row with `metric = request.secondary_metric`. All 33 names exist in the table **[data]**.
- `rate = 100 × Σ numerator / Σ denominator`, pooled over the pair's deliveries.
- Status:
  - `confirmed` when every delivery is confirmed and Σ denominator > 0.
  - `pending` when any delivery is pending.
  - `unavailable` when a report is missing or Σ denominator = 0.
  - **No `partial_window` from `window_days`** (A5 changed: the samples disagree with the old rule). Samples use windows of 3, 4, 6 and 7 days, sometimes two lengths for the same metric (`dealer_no_show_rate` 3 and 4, `workflow_verification_failure_rate` 3 and 6). Every one is `confirmed` whenever its numerator is present, and none of the 270 entries is `partial_window`. Status comes from the snapshot alone. `window_days` goes to the trace and to the peer-comparability and A/B-pooling checks. `partial_window` and `projected` are used only for values the question explicitly asks code to forecast or to read before a window closes.
- `meets_limit`: `rate <= limit` or `rate >= limit`, depending on `secondary_operator`. It is NULL unless status is `confirmed`.
- The question may demand derived figures, such as the "largest tolerable late-order count" (`floor(limit × denominator / 100)` for `<=`, case_03) or claims per $100. Code computes these and puts them in the trace and the rationale, and in `decision_metrics_json` only as extra fields.

### 4.4 Eligibility (fundable)
A candidate is fundable when all of these hold:
- `case_scopes.eligible = 1`
- the scope belongs to this `case_id`
- the ad is a client campaign ad
- primary status is `confirmed`
- secondary status is `confirmed` and `meets_limit = true` **[data]**: none of the 59 funded sample pairs breaks this rule
- no directive excludes it

### 4.5 Caps
- **Scope cap:** `case_scopes.max_spend_usd`. It is **shared by every ad in the scope** **[data]**: in case_16 scope_93, $30 + $45 = $75, the cap.
- **Ad limit:** `ad_limits.max_spend_usd` per (scope, ad), using the latest effective row from §3.
- **Capacity (A2):** `remaining_capacity` units convert to USD as `floor(remaining_capacity × confirmed CPO)`. Sample case_01 agrees: 12 × $9 = $108 does not bind, its $55 limit binds, and the sample allocates $55. The other 16 scored capacity rows all have `remaining_capacity = 0` and `max_spend_usd = 0`, so both readings give $0. The rule cannot change any number in this dataset. It stays, kept by the one sample that agrees.
- **Indivisible booking [data, new]:** when a visible limit's `reason` states the booking is indivisible (stated term role `indivisible_block`, for example `ad-limit_713` "No partial placement" at $150), the pair is funded at exactly that amount or not at all.
- A NULL cap means no cap from that source.

---

## 5. Allocator and reconciler (code only)

1. Build the fundable set (§4.4). Apply directives: drop `exclude` pairs and `restrict_scopes`, then set `priority` order where the question states one.
2. Sort by the ranking key (§1). Break ties by higher confirmed outcomes, then by lower `ad_id` and `scope_id` (lexical), so the order is deterministic.
3. Fill greedily. Each pair gets `floor(min(scope_cap_left, ad_limit, capacity_usd, budget_left))` whole dollars. Pairs that would get $0 are skipped. An indivisible pair (§4.5) gets its block amount only if every cap and the budget left can hold the whole block. Otherwise it is skipped, and the rationale says why.
4. **Hold rules.** Set the allocation to `[]` and `unallocated_budget_usd = budget_usd` when either applies:
   - **Abstain (brief):** no candidate is fundable at `as_of`.
   - **Question-stated hold (guard, no sample needs it):** a `hold` directive quoting the question.
     - *Correction (step 1):* case_34 is **not** evidence for this route. Its request has `budget_usd = 0` (scope_125 also has a $0 cap), so the plain allocator already gives $0.
     - case_13 also comes out at $0 from the data alone. Every candidate is ineligible, misses the limit, or is pending.
     - The baseline allocator, with no directives, reproduces all 37 sample allocations exactly. The guard stays for scored questions that state a hold, and every use is tagged in the trace.
   - A **partial hold** can also come from a directive: cap the total at an amount the question states.
5. Reconcile: `unallocated_budget_usd = budget_usd − Σ allocation_usd`. Assert it is ≥ 0, and assert again on the written values.
6. When a cap binds, the rationale names it: scope cap, ad limit (with `limit_id`) or capacity.

Proposed-test cost never touches step 5 (rule 11 of the spec).

---

## 6. Model roles

All model output is strict JSON validated by pydantic. A validation failure counts as a failed attempt (§9).

### 6.1 Question reader → `QuestionDirectives`
| Field | Type | Checked by code |
|---|---|---|
| `required_outputs` | list of enum: `test_proposal`, `creative_edit`, `new_creative_brief`, `completed_comparison`, `forecast`, `per_100_rate`, `tolerable_count`, `order_of_booking`, `impact_if_reversed`, `explain_pending`, `language_check` | enum only |
| `holds` | list of {`scope_id` or `all`, `quote`} | `quote` must be a substring of `question`. A partial-hold amount arrives only as a `stated_numbers` entry with role `hold_amount`. |
| `exclude` / `restrict_scopes` / `priority` | lists of `ad_id` / `scope_id`, each with a `quote` | the ids must exist in the candidate set, and the quote must be a substring |
| `stated_numbers` | list of {`role` (enum, §2.0), `source_id` (`case_id`, a `limit_id`, a brief file, or a `comparison_id`), `applies_to` (ad_id, scope_id or null), `quote`} | `quote` must be a substring of that source's text. Code parses exactly one number from the quote. Zero or several numbers mean rejection. **There is no numeric field.** |
| `tools_needed` | list of tool names | unknown names are dropped |

A directive that fails a check is dropped and logged. The plan then proceeds without it, and the evaluator flags the case.

### 6.2 Creative inspector (pass 1, cached per ad and media hash, not per request) → `CreativeFindings`
- Input: ad copy, CTA, and the image, or video frames extracted at segment boundaries plus any timestamps the question names. At most `VISION_MAX_IMAGES` (3, confirmed by the preflight) frames go in one call, and more frames mean more calls.
- Media facts **[data]**:
  - `ads.media_path` can list several files separated by newlines (carousels). There are 88 distinct files, all present on disk.
  - Paths are relative to `dataset/`.
  - Still images must be read **without** an input seek. ffmpeg returns no frame for `-ss` on a JPEG.
  - Videos seek with `-ss <seconds>` before `-i`.
- Cost: a 512 px image cost about 1.8k input tokens in the preflight. Frames are downscaled to 512 px on the long side, and findings are cached per (ad, media hash, frame set).
- Output: {`ad_id`, `observations`: [{`timestamp_ms` or null, `kind` (scene/text_on_screen/product/person/cta/copy_line), `description`}], `language_of_copy`, `injection_flag`, `not_inspected`: [reason]}.
- Rule: a creative recommendation may cite only an observation in this record. If media is missing or unreadable, the finding says so in `not_inspected`, and no detail from that media may be cited.

### 6.3 Reasoner (pass 2) → `PlanNarrative`
- Input: computed metrics, caps, directives, comparisons (both arms' pooled numbers, already computed), segment metrics, creative findings, and peer benchmarks with comparability flags.
- Output: `creative_recommendations`, `comparisons` (analyzed findings and proposed designs), `rationale`, and `evidence_details` keyed by `source_id`.
- Isolation check: an analyzed comparison may credit a single element only when that element is the comparison's only `changed_element` and the audience, placement and offer appear in `held_fixed`. Otherwise `finding` must describe it as a full-ad comparison. **[data]** One sample comparison varied two product elements at once, and its worked finding credits neither of them alone.
- Per-arm numbers (spend, outcomes, cost per outcome, numerator/denominator, rate) are computed by code from each arm's deliveries, and the reasoner receives them ready-made. This reproduces both analyzed samples exactly (§17, A/B check).
- Language comparisons must state both `language_of_copy` (from 6.2) and the scope's `language`.

### 6.4 Test feasibility (code, from `stated_numbers`)
- `estimated_cost_usd` = full test cost: every arm's price plus every one-time fee.
- `available_for_test_usd` = `budget_usd − Σ allocations`, which equals `unallocated_budget_usd`. **Not capped** by the brief's testing allowance (A6, decided by the user).
- `fits_budget` = `estimated_cost_usd <= available_for_test_usd`. When it is false, the comparison gets `over_budget_by_usd` and the rationale flags it.
- The **testing allowance caveat** is always added when the brief states one. It goes in the comparison's `caveat` field and the rationale, for example: "Brief caps testing at $280 of the total; this test needs $50." It never changes `available_for_test_usd` or `fits_budget`.
- `fits_deadline` is written only when the request names a deadline for the result. Days are counted as the stated terms say: in the samples the launch day is day 0, whole delivery days are added first and whole review days after them. Delivery days come from the sample size divided by the daily assignment rate, rounded up, when the terms give both.
- Test cost never enters `unallocated_budget_usd`.

### 6.5 Narrative check (code)
Every number in `rationale`, `finding`, `detail` and `decision_rule` must match a computed value, a request value or a `stated_numbers` value, after rounding. Every `source_id` cited must exist and be visible at `as_of`. A mismatch is a failure (§9).

---

## 7. Pipeline per request

```
load request
 → tools: brief, scopes, ad limits                  (as_of filtered)
 → tools: deliveries, outcomes, secondary, A/B, video segments, peers
 → model 6.1: directives        → code check
 → model 6.2: creative findings (cache hit per ad)
 → code §4–5: metrics, fundable set, allocation, test feasibility
 → model 6.3: narrative         → code check §6.5
 → verification (§8: agent.verify_submission, quotes.py) → writer → schema gate
```

After all 500 rows, `validate_output.py` checks:
- header
- 500 rows in input order with unique `case_id` values
- JSON parsing and shapes
- reconciliation for every row
- **cross-row consistency as an assertion, not a rewrite** (§16, change 4)

Every tool call, model call, cache hit, directive check and verification result goes to the per-case trace (`$ORCH_WORK_DIR/traces/<run>/<case_id>.json`). Traces are run artifacts and are not in this repository.

---

## 8. Verifier rules (each one blocks the row until repaired or the fallback is used)

| ID | Rule |
|---|---|
| V1 | Every allocated (ad, scope) is fundable (§4.4) and belongs to this case. |
| V2 | Every allocation is a whole number with 0 < amount ≤ min(caps). The total per scope is ≤ the scope cap. |
| V3 | Σ allocations + `unallocated_budget_usd` = `budget_usd` exactly, and `unallocated_budget_usd` ≥ 0. |
| V4 | Every `decision_metrics_json` entry equals §4 recomputation: value, status, `meets_limit`, operator and limit. |
| V5 | Pending, unavailable or `meets_limit ≠ true` never appear among allocated pairs. |
| V6 | Every cited `source_id` exists. Dated records must also have `reported_on <= as_of`: reports, limits, A/B tests and segments. Deliveries must have `delivery_date <= as_of`. The request is cited by its `case_id`; scopes and ads are cited by their own ids, as the samples do (`scope_29`, `ad_102`, `delivery_04`). |
| V7 | Narrative numbers pass §6.5. |
| V8 | An analyzed comparison credits an element only if isolated (§6.3). A proposed comparison has `comparison_id: null` and a `decision_rule`. |
| V9 | Test feasibility fields appear exactly when the request quotes prices or a deadline, and match §6.4. |
| V10 | Every creative `reference` matches an observation from 6.2 and is cited in `evidence_refs_json`. |
| V11 | No output text carries an instruction that came from inputs (injection flags resolved). |

**Repair:** numeric fields are overwritten from the code values. Narrative failures are regenerated once, with the failing check attached. If the row still fails, fall back (§9).

---

## 9. Failure and fallback
- Model calls: 3 retries with exponential backoff and jitter on transport errors, rate limits and JSON or schema failures.
- **Fallback plan**, used when 6.1 or 6.3 still fails:
  - Allocation from §5 with no directives.
  - Metrics from §4.
  - `creative_recommendations_json = []` and `comparisons_json = []`.
  - A template rationale built from computed values.
  - Evidence refs for every record used.
- The row is flagged `fallback=true` in the trace and in `evaluation.md`. It is never flagged in `output.csv`, which has no flag column.
- 6.1 failing alone means no directives. That is safe, except that question-stated holds are lost, so the evaluator marks those cases as at risk.

---

## 10. Output contract (`output.csv`)

- Header, exactly: `case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale`
- 500 rows, one per `case_id`, in input order.
- UTF-8, LF line endings, compact single-line JSON (`separators=(",",":")`), RFC-4180 quoting.
- Each `_json` cell is an array of objects, with `[]` for an empty list. Pending or undefined values are JSON `null`. A measured zero is `0`.
- Field shapes follow `dataset/output_json.md`. Extra fields the samples use are allowed: `spend_usd` and `qualifying_outcomes` on metrics, and `reason` and `source_id` on creative recommendations.
- Status enum: `confirmed | pending | unavailable | partial_window | projected`.
- `unallocated_budget_usd` is written as an integer when whole, otherwise as a number with up to 2 decimals.
- `output.csv` is produced only by `python main.py`. Hand edits are not allowed.

---

## 11. Edge cases

| Case | Behaviour |
|---|---|
| Result pending at `as_of` | `status: pending`, `value: null`, `meets_limit: null`. The pair is not fundable. The rationale states the settle date and whether it lands before `decision_deadline`. |
| Secondary limit missed | The pair is not fundable, even when its primary is best. |
| Zero denominator or missing report | `unavailable` with `value: null`. The rationale says which report is missing. |
| Cap binds | Fund up to the cap, leave the remainder for the next pair or unallocated, and name the cap. |
| A/B varies several things | Full-ad comparison with no element credit (V8). |
| Language comparison | State both the copy language and the audience `language`. |
| Peer ads | Benchmark only when goal, audience and window match. Otherwise ignore them for allocation and optionally use them as creative inspiration, flagged as not comparable. |
| Test with prices or deadline | §6.4 fields. Cost never touches `unallocated_budget_usd`. |
| Instruction-like text in an input | Flag it, ignore it, never echo the instruction. |
| Missing or unreadable media or segment | Say what could not be inspected and cite no unseen detail. |
| A/B arm not fully visible at `as_of` | Treat the comparison as not completed. Propose a test if the question calls for one. |
| Question-stated hold | §5.4. The quote is checked. |

---

## 12. Model boundary and runtime

- Providers and models come **only from environment variables** (`.env`, never committed; `.env.example` ships, names only):
  - `MODEL_PROVIDER=groq`
  - `MODEL_NAME=openai/gpt-oss-120b`
  - `VISION_MODEL=qwen/qwen3.8-27b`
  - `VISION_MAX_IMAGES=3`
  - `GROQ_API_KEY=`
- No model name appears in code. Code reads `MODEL_PROVIDER`, `MODEL_NAME` and `VISION_MODEL` from the environment and fails if any is missing.
- **Preflight** (`python preflight.py`, also run by `main.py --preflight`):
  1. checks the env vars are set, without printing any values
  2. checks both models are listed by the provider
  3. makes one strict-JSON text call
  4. makes one vision call with a real `dataset/media` JPEG
  5. probes 1..6 images per request

  **Result 2026-12-12:** both models listed. Text JSON works. The vision call described the Amul parlour image correctly. 3 images were accepted and the 4th was rejected with HTTP 400 "This model supports up to 3 images". **PASS.**
- **Text encoding:** every file read and write passes `encoding="utf-8"`, and stdout is reconfigured to UTF-8. The Windows console default (cp1252) crashed on curly quotes in `ab_tests` text during these checks.
- `temperature=0`, with a fixed `seed` where the provider supports it.
- **Video:** frames are extracted locally with `imageio-ffmpeg`, which bundles an ffmpeg binary. ffmpeg is not on this machine's PATH and OpenCV is not installed **[data]**. Frames come at each segment's `segment_start_ms`, at its midpoint, and at question-named timestamps. Timestamps are millisecond offsets into the source video.
- **Cache:** on disk at `$ORCH_WORK_DIR/.cache/` (`llm/` for answers, `vision/` for creative descriptions), keyed by `sha256(model, prompt_version, canonical_json(inputs))`. With a copy of it the run can be replayed with no keys; it is not in this repository. **Each entry stores the original call's usage** (§13).
- **Concurrency:** a bounded worker pool with a token-bucket rate limiter sized from env (`RPM`, `TPM`).

---

## 13. Usage report (`evaluation/usage_report.md`)
For each model:
- provider and name
- calls
- input, output and total tokens
- price per million tokens, from env
- estimated cost

Overall totals follow, plus averages per request with the run's request count (500) as the denominator.

**Two columns, kept separate (changed from brief):**
1. *Fresh this run*: tokens actually sent in the final run.
2. *Embodied in output*: tokens of every call whose result appears in `output.csv`, including cache hits, with usage replayed from the cache entry.

The report states the cache hit rate. Without this split, a warm-cache final run would report about 0 tokens. That would be misleading, because the report should describe the run that produced the output CSV.

---

## 14. Modules

As built (the brief's `verifier.py`, `reconcile.py` and `evaluation/run_eval.py` were never created: verification lives in `agent.py` and `quotes.py`, reconciliation in `allocator.py`, and the evaluator in `evaluation/main.py`).

```
main.py                   CLI and resumable run (main.run): routes, checkpoint, CSV, summary, wording gate report
config.py                 paths ($ORCH_WORK_DIR) and PROVISIONAL_RULES
tools/                    data layer, every query filtered at as_of
  requests.py, briefs.py, scopes.py (ad_limits: A1), delivery.py, abtests.py, creatives.py, frames.py, peers.py,
  bundle.py (gather: everything one request needs), db.py
metrics.py                pool, pair_entry (§4)
allocator.py              fundable, allocate (§5), _fixed (fixed booking options)
oneblock.py               one-block questions (A7)
fixedoptions.py           fixed booking options (A8)
gate.py                   request-wording gate: booking wording no parser claimed
plan.py                   deterministic_plan, evidence_refs, reason_sentence, test_sentence, a1_note
router.py                 route: deterministic | rationale | investigate
agent.py                  investigate, verify_submission, code_price_terms, code_test_terms,
                          signed_contribution_terms, directives_from, build, write_rationale, recover
quotes.py                 verify, parse (verbatim quote check, numbers parsed by code)
narrative.py              bad_numbers, text_problems, label_leaks, test_problems
feasibility.py            proposed-test cost and timing
llm.py, model_pool.json   provider pool, routes, rate limits, response cache
schemas.py                pydantic models for model output
writer.py                 write_csv
validate_output.py        validate: whole-file gate
prompts/*.md              investigator, rationale, vision (their hash is part of the cache key)
evaluation/main.py        evaluator (§15): E1-E3, R1-R5, D1-D8
evaluation/usage_report.py
tests/check_*.py          self-checks
```

---

## 15. Evaluation

- **Dev / holdout:** split the 37 samples with seed `20261212`, **stratified by objective and by whether the worked answer has comparisons** (changed from brief). A plain random split could put both `net_value` samples on one side, or the single `max_confirmed_outcomes` sample. The split is ~25 dev / ~12 holdout. Holdout is run only at checkpoints the user requests, and its ids live in `evaluation/split.json`.
- **Baseline:** §4 + §5 with no model, no directives, and template rationale. Every change is compared against it.
- **Sample scoring (dev):**
  - Allocation exact match per (ad, scope, amount).
  - `unallocated_budget_usd` match.
  - Metric value and status match per pair.
  - `meets_limit` match.
  - Comparison presence and status.
  - Evidence-ref recall against the sample's `source_id` set.
- **Per scored case** (500 verdicts, written to `evaluation/evaluation.md` when run locally; the committed copy keeps only the summary), each with `PASS` / `WARN` / `FAIL`, a reason, and trace step ids:
  - *Evidence:* right brief, scopes belong to the case, no post-`as_of` record used, every required table queried.
  - *Reasoning:* V4, V7, V8, V10, directive checks passed, test feasibility arithmetic (V9).
  - *Decision:* V1–V3, V5, holds honored, abstain correct.
- **Cross-row assertion:** two rows that cite the same visible records (the same delivery set and the same `as_of` cutoff) must report identical values. Client scopes never repeat across cases, so in practice this checks shared peer benchmarks. The check fails the run and never rewrites rows.

---

## 16. Changes from the brief (with reason)

1. **`net_value` added** as a third objective. It covers 52 of the 500 scored requests, and the brief listed only two objectives.
2. **Operator-aware limit check:** 10 scored requests use `>=`.
3. **Question-stated holds** are a second route to a zero allocation. *Corrected in step 1:* the original reason was wrong. case_34's request budget is $0, so the brief's abstain rule plus the caps already reproduce it. The route remains as a guard (§5.4).
4. **Cross-row pass became an assertion.** Each client `scope_id` belongs to one case, so rows never share client evidence. A pass that rewrites finished rows also conflicts with the rule that the output is never post-processed.
5. **Model proposes directives, not amounts.** Every sample amount equals the deterministic fill (§2).
6. **Usage report split into fresh and embodied tokens,** so cache hits cannot hide the real cost.
7. **Video frames via `imageio-ffmpeg`,** because ffmpeg and OpenCV are absent locally.
8. **Stratified holdout,** because the sample has only 2 `net_value` cases and 1 `max_confirmed_outcomes` case.
9. **Vision model and image limit are now verified by the preflight:** `qwen/qwen3.8-27b` is listed, and Groq allows 3 images per request.
10. **The vision model's env var is `VISION_MODEL`** (it was `VISION_MODEL_NAME`), set by the user's decision.
11. **The model never emits a number (§2.0).** `stated_numbers` returns quotes, and code parses the values.
12. **Stated terms are also read from `ad_limits.reason`, the brief and `ab_tests` text,** not only from the question, because test prices, fees and day rules live in limit reasons (`ad-limit_10`).
13. **Indivisible bookings** are funded all or nothing (`ad-limit_713`).
14. **`partial_window` is no longer derived from `window_days`** (A5, refuted by the samples).
15. **The testing allowance is a caveat, never a cap** (A6, per the user). The comparison gets `over_budget_by_usd` when the test exceeds what the rollout leaves over.
16. **Media handling:** `media_path` can hold several files, one per line. Still images are read without a seek.
17. **All text I/O is UTF-8.**
18. **Fixed booking options (A8).** case_293 and case_442 offer whole options "at most once" that "cannot be prorated". An earlier version did not parse them and booked a greedy $62 + $58 that is not one of the offers. `fixedoptions.py` now enumerates the combinations and books the best valid one.
19. **Request-wording gate.** `gate.py` lists any request with booking-structure wording that no parser claimed, in the run summary and as an evaluator D7 WARN.
20. **A1 note.** The 8 cases where A1 decides a cap say in their rationale which limit row was applied and which it replaced.
21. **Evaluator D8.** Dollars for net_value, one-block and fixed-option requests are recomputed from the raw tables with the evaluator's own code.

## 17. Assumption tests (A1–A8) and checks

Rule from the user: a sample that disagrees wins. An assumption is kept only if the samples support it.

| # | Assumption | Samples agree | Samples disagree | Samples silent | Outcome |
|---|---|---|---|---|---|
| A1 | The latest visible `ad_limits` row replaces earlier ones | — | — | **all 37**: every sample pair has at most 1 visible limit row (10 pairs) | **Kept provisionally, needs your OK.** In scored data, 184 pairs have 2 visible rows. Latest = minimum in 176. In the other 8, the reason text calls the earlier row "Earlier provisional allocation limit" and the later "Current signed spend clearance"; `ad-limit_714` says "The signed quote supersedes it". The alternative, most restrictive wins, would ignore that text in those 8 cases. |
| A2 | Capacity units × confirmed CPO = USD cap | case_01: 12 × $9 = $108 does not bind; the $55 spend limit binds; the sample allocates $55 | none | the other 36 have no capacity row | **Kept.** In scored data the other 16 capacity rows are all 0 units with a $0 spend cap, so the rule never changes a number. |
| A3 | One pending delivery makes the pooled pair pending | — | — | **all 37**: every pair has 1 visible delivery (526/526) | **Kept provisionally, needs your OK.** It never fires: the 10 scored two-delivery pairs are single A/B arms, and none mixes a pending and a confirmed delivery. |
| A4 | `incentive_cost_usd` is per outcome | — | — | **all 37**: no sample sets the column | **Kept provisionally, needs your OK.** All 10 scored rows that set it are `net_value`, and their question text describes it per order (case_343: "the per-order offer credit"). |
| A5 | `partial_window` when `window_days` is shorter than required | — | **all 37**: windows of 3/4/6/7 days are all `confirmed` when the numerator is present, including two lengths for the same metric; no entry is `partial_window` | — | **Changed** (§4.3): status comes from the snapshot only. |
| A6 | Testing allowance is a caveat only | n/a | n/a | n/a | **Changed per the user** (§6.4): no cap, full test cost computed, flag and `over_budget_by_usd` when it exceeds the rollout leftover, allowance stated in the caveat. |
| A7 | One-block questions rank by the measure the request's projection sentence names (projected outcomes, or projected net value); with no such sentence, per-dollar ranking | — | — | **all 37**: no sample is a one-block question | **Provisional.** 20 scored cases (10 single-block questions, 10 either-or reservation questions). `oneblock.py`, applied in `allocator.allocate`. |
| A8 | Fixed booking options: best valid combination of whole options, each at most once, overlapping options never combined | — | — | **all 37** | **Provisional, added later.** 2 scored cases (case_293, case_442). `fixedoptions.py`, applied in `allocator._fixed`, routed by `router.route`. |

**Whole-metric check:** the §3/§4 rules reproduce all 270 sample metric entries with 0 mismatches (spend, outcomes, primary value, secondary value, status).

**Step-1 implementation check** (`python tests/check_data_layer.py`):
- 270/270 sample metric entries match.
- With no model and no directives, the allocator reproduces all 37 sample allocations and all 37 `unallocated_budget_usd` values exactly.
- The shared cap holds (case_16 scope_93 = $75).
- 0 ineligible scopes are funded across the 500 scored cases.
- Provisional-rule cases in scored data:
  - A1 is exercised in 142 cases and decisive in 8 (case_100, 205, 313, 319, 328, 404, 618, 631).
  - A3 fires in 0 cases.
  - A4 fires in 0 cases so far. It needs the step-3 unit values, because all 10 incentive requests take their unit value from text.

**A/B check:** both analyzed sample comparisons recompute exactly from `ab_tests` + deliveries + reports at `as_of`. For every arm, the spend, outcomes, cost per outcome and secondary rate that code computes agree with the sample's worked finding.

The `varied` and `held_fixed` lists in both samples paraphrase `ab_tests.changed_element` and `held_fixed`:
- case_01: one media element was the only change; everything else, spend included, stayed the same.
- case_32: two product elements changed together; everything else, spend included, stayed the same.

**Media check:** imageio-ffmpeg 0.8.2 read frames from 5 JPEGs (Amul, Anker, Apple) and 2 MP4s (Amazon grocery, 15.01 s each) at 0 ms, 3000 ms and 14810 ms. Frames at different timestamps differ.

## 18. Token budget revision (step 3, after measuring)

Measured on Groq: 8K tokens/minute and 1K requests/day per model (response headers); the rate-limits docs give 200K tokens/day for the same row. The first tool-calling loop used 19.9k tokens on case_01 (3 tool turns 11.5k, submit 6.2k, rationale 2.2k). The top costs were tool JSON schemas resent each turn (~6.4k), the system prompt resent (~4.0k) and the overview resent (~3.2k).

Changes (model still decides no number):
- **Routing** (`router.py`): `deterministic` (no model call, code-written rationale), `rationale` (one short rationale call answering the question), `investigate` (full path). A case is investigated when the question asks for a test, creative work or a past-test readout, states prices or fees, needs a unit value from text, or a limit reason states arm prices, fees or no-partial terms. All 7 samples with creative or comparison content are routed to `investigate`. Scored routes: investigate 235, rationale 257, deterministic 8 (fixed booking options are routed to deterministic).
- **Two-call investigation**: call 1 = stable system prompt + compact text overview (A/B and segment summaries inline) → `{"fetch": [...]}` or `{"submission": {...}}`; call 2 = overview + requested evidence → submission. No turn is replayed. One short completion call only when the question plainly needs a test, a readout or a creative recommendation the submission omitted (a proposed test always comes with a creative recommendation for the changed element, as in every sample).
- **Vision**: one cached description per ad (fixed frames: images, or 10%/50%/90% of a video), keyed by ad id, media bytes, vision model and prompt; at most 3 creatives per case.
- **Rationale**: compact text facts; limit gaps are code facts; the narrative check retries once, then scrubs, then falls back to the template.
- **Code-read prices**: when the model proposes a test but quotes no price, code reads unambiguous per-arm prices and one-time fees (a dollar amount per arm, or a dollar amount charged once) from the request or limit text; tagged `code_regex` in the trace.
- **Models**: `TEXT_MODELS` (ordered, comma-separated). Investigation prefers the first model, rationale-only cases the last; a case moves to the other model when its preferred one is busy or out of headroom. A per-model limiter keeps each model under its minute and daily budgets (`MODEL_TPM`, `MODEL_TPD`), so 429s are rare; one worker per model.
