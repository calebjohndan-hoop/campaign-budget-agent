# Checks

Each `check_*.py` is a plain script: it prints `PASS` lines and exits non-zero on failure. There is no test framework.

## Without data

These run on made-up inputs written into the script, so they need no dataset, no keys and no network:

| Script | What it checks |
|---|---|
| `check_claims.py` | Rationale claim checks (`narrative.text_problems`) catch claims that contradict the row. |
| `check_eval_quotes.py` | The evaluator reads text unit values per ad and verifies each quote on its own. |
| `check_fixedoptions.py` | Fixed booking options (rule A8): whole options, at most once, no overlapping pairs. |
| `check_labels.py` | Internal prompt labels never reach a rationale. |
| `check_oneblock.py` | One-block questions (rule A7) rank blocks by the measure the request names. |
| `check_providers.py` | The provider layer with mocked HTTP: settings, round-robin, failover on rate limits and rejected models, image format. |
| `check_recovery.py` | The code-built creative recommendations used when verification drops every model one. |
| `check_test_terms.py` | Proposed-test terms read by code from signed text, and the notes when a term is not given. |
| `check_unit_backstop.py` | The unit-value backstop finds exactly one signed contribution per pair. |
| `check_visual.py` | A visual detail counts only against the cached description of the ad it is about. |

Run them all with:

```bash
python tests/run_checks.py
```

CI runs the same command on every push (`.github/workflows/checks.yml`).

## With data

These read the dataset or a finished run from `$ORCH_WORK_DIR` (see the main README):

| Script | Needs |
|---|---|
| `check_data_layer.py` | The dataset and the worked samples. |
| `check_validator.py` | `dataset/sample_output.csv`. |
| `check_model_off.py` | The dataset; optionally a final `output.csv` to list rows that differ from the code-only plan. |
| `check_a1_note.py` | The dataset and `output.csv`. |
| `compare_sample.py` | A sample run's output and `dataset/sample_output.csv`. |

## Reports and probes

`run_report.py` and `stage_report.py` summarise a model run. `probe_models.py` makes live calls to check which free models answer, and needs keys.
