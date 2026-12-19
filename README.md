# Campaign budget agent

[![checks](https://github.com/calebjohndan-hoop/campaign-budget-agent/actions/workflows/checks.yml/badge.svg)](https://github.com/calebjohndan-hoop/campaign-budget-agent/actions/workflows/checks.yml)

An agent that answers marketing budget requests such as "we have $120 for tomorrow's rollout: which ads should we fund, in which markets, and for how much?"

For each request it reads:
- a set of SQLite tables: ad deliveries, outcomes, secondary metrics such as uninstall or refund rates, spending limits, A/B tests and video segment metrics;
- the campaign briefs;
- the ads' images and videos.

It returns one record per request: the allocation, the metrics behind it, creative recommendations, completed or proposed A/B tests, cited evidence and a short rationale.

It was run on a set of 500 such requests, with 37 worked examples to check against; the data itself is not distributed here.

It is for readers who want to see one way to put a language model inside a money decision without letting the model choose the money.

## Quickstart

The data is not distributed, but the core logic can be checked without it. With Python 3.13:

```bash
pip install -r requirements.txt
python tests/run_checks.py    # 10 self-checks on made-up inputs: no dataset, no keys, no network
```

They cover the allocator's fixed-option and one-block rules, quote and unit-value verification, the rationale checks and the provider failover. [tests/README.md](tests/README.md) lists each check and which ones need the data. To run the agent itself, see [Run](#run).

## The principle

**Code owns every number and every dollar.**

- **The model reads and quotes.** It reads text and images, picks the evidence it wants to see, and returns *quotes*: verbatim spans of the request, a record or a cached image description. It never returns an amount.
- **Code checks every quote.** It checks each quote word for word and parses any number in it itself. Whatever does not verify is dropped.
- **Code checks the rationale.** The final rationale may be written by the model, but code checks it against the row:
  - no number that is not in the row;
  - no claim that contradicts the row;
  - no internal labels.

  If the draft fails, code writes the rationale instead.

So with the model switched off, the system still produces a complete, valid answer for every request (`--mode deterministic`). With the model on, an allocation can change only through a verified quote, such as a unit value stated in the request text or a hold the request asks for.

## Architecture

```mermaid
flowchart LR
    A[Load and gather<br/>code] --> B[Code-only plan<br/>allocator]
    B --> C{Route}
    C -->|deterministic| G[Write and validate]
    C -->|rationale| F[Rationale<br/>model, checked by code]
    C -->|investigate| D[Investigate<br/>model reads and quotes]
    D --> E[Verify quotes and rebuild<br/>code]
    E --> F
    F --> G
```

Every dollar amount comes from the allocator; the model's work enters only as verified quotes and checked text.

One request flows through these functions:

1. **Load and gather (code).**
   - `main.run` loads the requests with `tools/requests.load_requests`.
   - `tools/bundle.gather` then collects everything one request needs, filtered at the request's `as_of` cutoff.
   - `tools/scopes.ad_limits` picks the limit row in force for each (market, ad) pair (rule A1, below).
   - `metrics.pool` pools each pair's deliveries.
   - `metrics.pair_entry` computes the primary metric (`cost_per_outcome`, `net_value` or `max_confirmed_outcomes`) and checks the secondary limit.
2. **Code-only plan.**
   - `allocator.fundable` decides which pairs may be funded: an eligible market, a confirmed result, and the secondary limit met.
   - `allocator.allocate` funds them in rank order within the budget, the market's shared spending cap, the ad's limit and its remaining capacity.
   - Two request shapes are handled before the greedy fill: one-block questions (`oneblock.py`, rule A7) and fixed booking options (`fixedoptions.py`, rule A8).
   - `plan.deterministic_plan` turns this into a full row with code-built evidence and a code-built rationale.
3. **Route.**
   - `router.route` reads the request text and picks one of three routes:
     - `deterministic`: no model call;
     - `rationale`: one model call to write the explanation;
     - `investigate`: the full model loop.
   - The router can only add model work. It never changes a number.
   - Routes: 8 deterministic, 257 rationale, 235 investigate.
4. **Investigate (model, checked by code).**
   - `agent.investigate`: the model reads a code-built overview, asks once for the evidence it wants, then submits directives: priorities, holds, quoted terms, creative recommendations and a proposed test.
   - A vision model describes images and video frames once, and the descriptions are cached.
   - `agent.verify_submission` checks every item with `quotes.verify` (verbatim match) and `quotes.parse` (numbers parsed by code), and drops what fails.
   - Code also reads some terms without the model:
     - `agent.code_price_terms`: test prices and fees;
     - `agent.code_test_terms`: test timing;
     - `agent.signed_contribution_terms`: a signed per-order unit value the model missed (the "unit-value backstop").
5. **Build.**
   - `agent.build` turns the verified items into allocator directives (`agent.directives_from`) and runs `allocator.allocate` again.
   - It adds analysed and proposed tests (cost and timing from `feasibility.py`) and creative recommendations.
   - `agent.recover` rebuilds a creative recommendation in code when verification dropped them all.
6. **Rationale.**
   - `agent.write_rationale` asks the model for a short explanation built from code facts.
   - Code checks the draft:
     - `narrative.bad_numbers`: numbers not in the row;
     - `narrative.text_problems`: claims that contradict the row;
     - `narrative.label_leaks`: internal labels;
     - `narrative.test_problems`: a wrong test cost or timing.
   - A failing draft gets one retry. After that, code writes the rationale.
7. **Write.**
   - `writer.write_csv` writes the rows.
   - `validate_output.validate` checks the whole file against the output contract before it replaces `output.csv`.
   - `main.run` also reports any request whose booking wording no parser claimed (`gate.py`).

**Response cache (`llm.py`).**
- Each model answer is stored under a SHA-256 of the full request: endpoint, messages, parameters, purpose and a hash of `prompts/*.md`.
- `LLM_CACHE_ONLY=1` answers from the cache only. It needs no key and makes no network call. A cache miss is treated like a failed call; it is never sent.
- With the cache, a run is exactly reproducible.

**Providers (`llm.py`, `model_pool.json`).**
- The reference run used free tiers only: Gemini 3.x Flash-Lite and Gemma 4 through the Gemini API, and Groq gpt-oss-120b and gpt-oss-20b, with qwen3.8 on Groq for vision.
- `llm.py` fails over to another model on a rate limit and tracks daily caps.

The design notes written while building it are in [DESIGN.md](DESIGN.md).

## Run

Use Python 3.13. Everything that is not source code lives in one work folder outside the repository, named by the `ORCH_WORK_DIR` environment variable:

```
$ORCH_WORK_DIR/
  dataset/            the SQLite files, request CSVs, briefs and media (not distributed here)
  .env                model settings and keys (template: .env.example, names only)
  .cache/llm, .cache/vision
  runs/<run-name>/    checkpoint (run_log.jsonl), usage ledger, summary.json
  traces/<run-name>/  one trace per case
  output.csv
```

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt   # .venv/bin/python on macOS/Linux
export ORCH_WORK_DIR=/path/to/work

python main.py --mode deterministic --run-name code-only         # code-only plans: no model, no keys
LLM_CACHE_ONLY=1 python main.py --run-name replay                 # replay from a response cache: no keys
python main.py --run-name live                                    # live model calls (keys in .env)
python main.py --requests sample --run-name sample --out $ORCH_WORK_DIR/sample_output.csv
python validate_output.py                                         # checks $ORCH_WORK_DIR/output.csv
python evaluation/main.py --run replay [--summary]                # writes evaluation/evaluation.md
python tests/compare_sample.py $ORCH_WORK_DIR/sample_output.csv   # compares with the worked samples
```

A cache replay needs the same model settings the cache was keyed with. None of these are secrets:

```
MODEL_PROVIDER=groq
MODEL_NAME=openai/gpt-oss-120b
TEXT_MODELS=openai/gpt-oss-120b,openai/gpt-oss-20b
VISION_MODEL=qwen/qwen3.8-27b
```

Runs are resumable. Each finished case is appended to `runs/<run-name>/run_log.jsonl` before the next one starts. `--redo case_1,case_2` reruns the named cases inside a run.

## Provisional rules

These rules are my own interpretations. The 37 worked samples neither confirm nor refute them (`config.PROVISIONAL_RULES`). Every case that uses one is tagged in the run; [evaluation/evaluation.md](evaluation/evaluation.md) gives the count per rule.

| Rule | Where | What it decides | Cases | Risk |
|---|---|---|---|---|
| **A1** | `tools/scopes.ad_limits` | When several limit rows are visible for one (market, ad), the latest `effective_on` wins, then `reported_on`, then `limit_id`. | 142; decisive in 8 | In all 8 decisive cases the latest row is a "Current signed spend clearance" $20 above an "Earlier provisional allocation limit". The other reading, most restrictive wins, would move $20 between two funded ads; total spend and the funded ads would not change. These 8 rationales now name the row that was applied. |
| **A3** | `metrics.pool` | One pending delivery makes the pooled pair pending. | 0 | No effect in this data. |
| **A4** | `metrics.pair_entry` | `incentive_cost_usd` is charged per qualifying outcome in `net_value`. | 10 | A per-booking reading would raise these net values. |
| **A7** | `oneblock.py` (`ask_of`, `block_usd`, `measure_value`), applied in `allocator.allocate` | One-block questions rank whole blocks by the measure named in the request's projection sentence. `projected_outcomes` = floor(block × outcomes / spend). `projected_net` = that count × (unit value − incentive) − block. With no projection sentence, blocks are ranked per dollar. | 20: 10 single-block questions and 10 either-or reservation questions | **No sample is a one-block question**, so neither measure nor the fallback has a worked example. A different rounding could pick the other block. |
| **A8** | `fixedoptions.py` (`parse`, `evaluate`, `explain`), applied in `allocator._fixed`, routed by `router.route` | Fixed booking options. Every combination of whole options is tried, each option at most once. Options that book the same (ad, market) are never combined. A combination is valid when it fits the budget, the market and ad caps, the request's secondary limit on the combined projected counts, and any "cap in every funded market". The best valid combination on the request's measure is booked. | 2: case_293, case_442 | No sample covers it. "Overlaps" could be read more narrowly; in these two cases both readings give the same answer. |

## Evaluation

`evaluation/main.py` writes one verdict per case:

- **Evidence (E1–E3):** cited ids exist, belong to the case and were visible at `as_of`.
- **Reasoning (R1–R5):** metrics match a recompute from the raw tables. Creative claims are backed by cited evidence. Test findings, cost and timing are right. Rationale numbers are in the row.
- **Decision (D1–D8):**
  - the budget reconciles;
  - funded markets are eligible;
  - caps and limits hold;
  - the secondary limit passes;
  - no fundable room is left while money stays unallocated;
  - one-block and fixed-option bookings are whole;
  - D8: for every `net_value`, one-block and fixed-option request, the dollars are recomputed from the raw tables. D8 uses its own SQL, its own limit-row choice, its own option parser and its own greedy fill. It does not call the allocator, the agent's limit query or `narrative.bad_numbers`.

**Final run: 498 PASS, 2 WARN, 0 FAIL.**

- The 2 WARNs are case_642 and case_643. The wording gate flags a sentence in each that allows at most one error per open item. That is not a booking rule: both rows are handled correctly by a worst-case rate check. The gate reports them on every run so that a person reads them.
- D8 recomputed 64 cases and agreed with all of them.

Self-checks live in `tests/check_*.py`. Two of them back claims in this README:
- `check_model_off.py` drops every model item for all 500 requests and checks that the allocation equals `plan.deterministic_plan`, except where the unit-value backstop fires.
- `check_a1_note.py` lists the 8 A1-decisive cases and checks that each carries its note.

## How this compares

Open-source budget tools are mostly marketing-mix models (MMMs): [Meta Robyn](https://github.com/facebookexperimental/Robyn), [Google Meridian](https://github.com/google/meridian) and [PyMC-Marketing](https://github.com/pymc-labs/pymc-marketing). They answer a different question at a different level.

| | MMMs (Robyn, Meridian, PyMC-Marketing) | This agent |
|---|---|---|
| Question | How should next quarter's budget be split across channels? | Which ads, in which markets, for how many dollars, for this one request? |
| Input | Months of aggregate spend and sales per channel | Row-level deliveries, outcomes, limits, A/B tests and creatives, cut off at the request's `as_of` date |
| Method | Fitted response curves with saturation and carry-over, then an optimizer | Rules: fundability checks, hard caps, a secondary-limit check, a greedy fill by the request's own metric |
| Uncertainty | Credible intervals (Meridian, PyMC) or a set of candidate models (Robyn) | Point rates; the evaluator reports the margin (see [Known limits](#known-limits-and-honest-caveats)) |
| Language model | None | Reads and quotes text and images; never sets an amount |
| Audit trail | Model diagnostics | Every number cited to a record id, every quote checked word for word |

The commercial "agentic" ad tools converge on the same guardrail this repo uses: an LLM for analysis, a deterministic layer that owns spend, and numbers reconciled against source data before anything executes. What this repo adds is an evaluator that rechecks every row from the raw tables.

What an MMM does that this agent does not: model diminishing returns. Here an extra dollar is assumed to buy outcomes at the pair's historical rate, up to the caps. For small single-request budgets that is a reasonable approximation; at scale it would not be.

## Known limits and honest caveats

- **These are my interpretations of the spec.** A1, A3, A4, A7 and A8 are interpretations that the 37 worked samples cannot test. **The samples contain no one-block case** and no fixed-options case. The table above gives each rule's cases and risk.
- **The evaluator is mine too.** It was written alongside the agent and shares some of its assumptions:
  - D4 and D6 use the same A1 latest-row rule.
  - R5 uses the agent's own `narrative.bad_numbers`.
  - Unit values quoted from text come from the agent's trace, although each quote is checked again.

  So "498 PASS" is partly a consistency check, not independent proof. D8 and the model-off test are the parts that do not reuse the agent's code.
- **How much the model changes allocations.** 483 of 500 final allocations equal the code-only plan. The other 17 differ:
  - **15 come from the code backstop.** With every model item dropped, `agent.signed_contribution_terms` finds the same signed unit values, and `agent.build` reaches the same final allocation. In some of these, such as case_36, case_44 and case_296, the model had also quoted the same value. One more backstop case, case_470, stays unfunded because both of its net values are negative.
  - **2 need the model.** These are holds the request asks for, which the model quoted and code verified: case_232 and case_643.

  `tests/check_model_off.py` reproduces these counts.
- **No A/B test, no comparison.** 310 rows have no A/B test in the data, so they have no completed comparison. Their `comparisons_json` holds a proposed test or nothing.
- **Creative recommendations rebuilt in code.** In 80 rows, verification dropped every model recommendation. Code rebuilt each one from that ad's own facts: its measured video segment, its verbatim opening copy line, or its own image description. They are factual but formulaic, and they make no causal claim.
- **Code-built rationales.** In 44 rows the model's rationale failed the checks and code wrote it:
  - 37 repeated internal labels;
  - 6 contradicted the test's cost or timing;
  - 1 returned no usable draft.

  The 8 deterministic-route rows are code-built by design.
- **Which model wrote the rationales.** The usage ledger shows that rationale calls were answered by several models on the rationale route, not by one. Counting the last rationale call for each case:

  | Model | Cases |
  |---|---|
  | Gemini 3.1 Flash-Lite | 214 |
  | Gemini 3.5 Flash-Lite | 143 |
  | gpt-oss-20b | 80 |
  | Gemma 4 31B | 28 |
  | gpt-oss-120b | 27 |

  The trace field `rationale_model` records the endpoint chosen first, not the one that answered, so the ledger is the record to trust.
- **Fixed booking options.** Some requests offer a few whole booking options, each bought at most once. A8 tries every combination of whole options, never combines two that book the same (ad, market), keeps those within the budget, the caps and the secondary limit, and books the best on the request's measure. A per-dollar greedy plan would book amounts that are not one of the offers (for case_293 and case_442, $62 + $58). Two examples:
  - **case_293:** both standalone options, $60 + $60. They project 20 orders, with 4 of 40 installs uninstalled (10%).
  - **case_442:** the bundle, $42 + $58. It projects 17 orders and leaves $20 unallocated. The Seattle option alone has a 15% uninstall rate, which breaks this request's 12% cap in each funded market.

- **Model wording.** The checks cover numbers, labels and test claims, not every phrase.
- **Thin margins on the secondary limit.** The limit check uses point rates, as the worked samples do. Of the 585 funded pairs, 353 pass on the point rate but have a 95% interval that crosses the limit (for example 4 uninstalls in 40 installs is 10%, but could plausibly be 23%). The evaluator reports this count in its *Limit margin* section; it does not change any plan.

## What I would do next

- **Make the wording classifier a permanent gate.** Today it only reports. It should fail the run on any request whose booking wording no parser claimed, until a person marks it as reviewed.
- **Build an independent evaluator.** Someone who has not read the agent would write it from the spec, with their own reading of the limit, pooling and projection rules. Where it disagrees with the agent is the useful output.
- **Run an ablation with the model on and off.** Score the full model run, the code-only plan and the code-plus-backstop plan against the same held-out answers, to measure what the model adds beyond verified quotes and wording.
