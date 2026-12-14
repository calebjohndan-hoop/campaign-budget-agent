# Token usage and cost: run `full-free`

Scored requests: **500** (final routes: deterministic 6, investigate 235, rationale 259). Per-request averages divide by these 500; the run log has 2745 lines because `--redo` reruns append a line per rerun case, and the tokens of those reruns are included in the totals below.
Prices: `prices.json` (USD per 1M tokens, provider list prices). No API keys or configuration values appear here.

**Fresh** = sent to the provider in this run. **Cache-served** = replayed from the on-disk response cache, so no call was made in this run; its cost is shown as *embodied* (what the original call cost when it was made).

## Per model

| Provider | Model | Source | Calls | Input tokens | of which provider-cached | Output tokens | of which thinking | Total tokens | Est. cost |
|---|---|---|---|---|---|---|---|---|---|
| gemini | gemini-3.1-flash-lite | fresh | 406 | 533,187 | 0 | 333,802 | 266,249 | 866,989 | $0.6340 |
| gemini | gemini-3.1-flash-lite | cache-served (embodied) | 1736 | 2,477,875 | 0 | 1,496,808 | 1,155,787 | 3,974,683 | $2.8647 |
| gemini | gemini-3.5-flash-lite | fresh | 467 | 716,441 | 0 | 77,295 | 0 | 793,736 | $0.4082 |
| gemini | gemini-3.5-flash-lite | cache-served (embodied) | 2112 | 3,395,250 | 0 | 374,801 | 0 | 3,770,051 | $1.9556 |
| gemini | gemma-4-26b-a4b-it | fresh | 3 | 3,713 | 0 | 6,483 | 5,908 | 10,196 | $0.0000 |
| gemini | gemma-4-26b-a4b-it | cache-served (embodied) | 12 | 17,274 | 0 | 27,428 | 25,234 | 44,702 | $0.0000 |
| gemini | gemma-4-31b-it | fresh | 47 | 52,339 | 0 | 99,452 | 94,699 | 151,791 | $0.0000 |
| gemini | gemma-4-31b-it | cache-served (embodied) | 152 | 189,133 | 0 | 288,977 | 270,594 | 478,110 | $0.0000 |
| groq | openai/gpt-oss-120b | fresh | 62 | 61,474 | 9,728 | 13,962 | 0 | 75,436 | $0.0302 |
| groq | openai/gpt-oss-120b | cache-served (embodied) | 278 | 275,008 | 48,896 | 62,148 | 0 | 337,156 | $0.1349 |
| groq | openai/gpt-oss-20b | fresh | 131 | 134,920 | 27,392 | 23,796 | 0 | 158,716 | $0.0315 |
| groq | openai/gpt-oss-20b | cache-served (embodied) | 687 | 708,230 | 146,432 | 125,998 | 0 | 834,228 | $0.1658 |
| groq | qwen/qwen3.8-27b | fresh | 22 | 49,644 | 0 | 5,050 | 0 | 54,694 | $0.0599 |
| groq | qwen/qwen3.8-27b | cache-served (embodied) | 22 | 49,648 | 0 | 4,631 | 0 | 54,279 | $0.0582 |

## Overall

| Source | Calls | Input tokens | Output tokens | Total tokens | Tokens per request | Est. cost | Cost per request |
|---|---|---|---|---|---|---|---|
| Fresh (sent in this run; est. paid-tier cost) | 1138 | 1,551,718 | 559,840 | 2,111,558 | 4,223 | $1.1638 | $0.0023 |
| Cache-served (embodied) | 4999 | 7,112,418 | 2,380,791 | 9,493,209 | 18,986 | $5.1791 | $0.0104 |
| **All (as if run from an empty cache)** | 6137 | 8,664,136 | 2,940,631 | 11,604,767 | 23,210 | $6.3429 | $0.0127 |

## By UTC day (the full run, then the `--redo` reruns inside the same run)

| Day | Fresh calls | Fresh tokens | Fresh est. cost | Cache-served calls | Cache-served tokens |
|---|---|---|---|---|---|
| 2026-12-12 | 1040 | 1,912,893 | $1.0366 | 47 | 111,352 |
| 2026-12-13 | 98 | 198,665 | $0.1272 | 4952 | 9,381,857 |

## Tokens by stage (fresh + cache-served)

| Model | Stage | Tokens |
|---|---|---|
| gemini-3.1-flash-lite | investigate:complete | 880,341 |
| gemini-3.1-flash-lite | investigate:select | 981,226 |
| gemini-3.1-flash-lite | investigate:submit | 1,067,089 |
| gemini-3.1-flash-lite | rationale | 1,889,236 |
| gemini-3.1-flash-lite | vision | 23,780 |
| gemini-3.5-flash-lite | investigate:complete | 1,043,156 |
| gemini-3.5-flash-lite | investigate:select | 1,967,554 |
| gemini-3.5-flash-lite | investigate:submit | 672,449 |
| gemini-3.5-flash-lite | rationale | 777,435 |
| gemini-3.5-flash-lite | vision | 103,193 |
| gemma-4-26b-a4b-it | investigate:select | 52,603 |
| gemma-4-26b-a4b-it | vision | 2,295 |
| gemma-4-31b-it | investigate:select | 208,508 |
| gemma-4-31b-it | investigate:submit | 67,354 |
| gemma-4-31b-it | rationale | 354,039 |
| openai/gpt-oss-120b | rationale | 412,592 |
| openai/gpt-oss-20b | rationale | 992,944 |
| qwen/qwen3.8-27b | vision | 108,973 |

## Notes

- Two kinds of cache: **cache-served** rows were answered from this project's on-disk response cache (no request sent); **provider-cached** input tokens were sent but matched the provider's own prompt cache (Groq `cached_tokens`, Gemini `usageMetadata.cachedContentTokenCount`). Provider-cached input in fresh calls: 37,120 tokens, priced at the full input rate here, so cost is an upper bound.
- Gemini output tokens include thinking tokens (`thoughtsTokenCount`), which Google bills as output.
- Generations the provider returned but the agent could not use (for example cut off at the output limit) are counted: 8 call(s). Calls Groq rejected with HTTP 400 before returning usage report no token counts and are not included.
- **Gemini cost is an estimate; the amount actually billed was $0.** The run used the Gemini API free tier, which charges nothing. Gemini rows show what the same tokens would cost at paid-tier list prices (`code/prices.json`; Flash-Lite input priced at the text rate, so vision-call image tokens are priced as text). Gemma 4 models have no paid tier, so they show $0.
- The Groq calls used the Groq free tier, so they were also billed $0 in practice; Groq rows show Developer-plan list prices.
- Deterministic-route cases make no model call.
