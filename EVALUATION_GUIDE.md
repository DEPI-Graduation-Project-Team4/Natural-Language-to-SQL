# Evaluation guide (Member 4, Stage 5)

## Setup

You need Python 3.11 or newer.

| System | Command, from the project folder |
|---|---|
| Windows (PowerShell) | `.\setup.bat` |
| macOS / Linux | `sh setup.sh` |

Setup creates `.venv`, installs the packages, runs the tests and runs a demo.
The first run needs an internet connection.

## What is in the package

| Path | Contents |
|---|---|
| `src/evaluate.py` | The evaluator |
| `src/__init__.py` | Package file (Member 5 owns the final one) |
| `tests/test_metrics.py` | Tests written before the code |
| `tests/test_evaluate_extra.py` | Edge cases and end-to-end tests |
| `demo/` | Sample data and a **fake** pipeline for trying the evaluator |
| `config/experiment_config.example.yaml` | Example config |
| `requirements.txt`, `pytest.ini`, `.gitignore`, `setup.bat`, `setup.sh` | Setup |

## Fitting the team repository

Copy the files from `text-to-sql-evaluation-for-team-repo.zip` into the team
repository root (`src/evaluate.py` and `tests/test_metrics.py` are empty there,
so they are simply replaced). The team's `requirements.txt` already contains
every library the evaluator needs, so install theirs and add nothing.

The evaluator reads the team's real layout (checked against their files):

| Item | Where it is read |
|---|---|
| Model ID | `llm.model_id` (a top-level `model_id` also works) |
| Seed, datasets, database paths | `seed`, `datasets`, `databases` |
| Row cap | `execution.max_rows` |
| Question sets | no `db_path` per item; it is looked up from `databases` |
| Pipeline | `TextToSQLPipeline(config_path=...)`, then `run(question, db_id, mode=...)` |
| Cache | the pipeline's `cache_hits` counter, compared before and after each question |
| Dataset hashes | `dataset_hashes`, compared ignoring CRLF/LF line endings |

`--split final` stops if a dataset no longer matches its recorded hash.
`--stub` runs the pipeline's offline fixture mode to check the plumbing; its
answers ignore the question, so the numbers mean nothing and it cannot be used
with `--split final`.

If 10 runs in a row crash (no API key, outage, quota) the run stops and keeps
its progress; fix the cause and run the same command again.

## Testing against the real pipeline

`tests/test_real_pipeline_integration.py` runs the evaluator through the team's
real schema loader, validator and executor on the real question sets, with only
the language model replaced by an oracle that answers from the gold SQL. A
correct evaluator must give a perfect oracle 100% on every answerable item. It
needs no API key and is skipped when the team's pipeline is not present.

## Running

Activate the environment first (`.venv\Scripts\Activate.ps1` on Windows,
`. .venv/bin/activate` elsewhere), and run from the project folder.

```
python -m demo.run_demo                      # sample data, fake pipeline
python -m src.evaluate --split dev           # 15 development questions
python -m src.evaluate --split final         # test set and Spider
python -m src.evaluate --split final --score-only   # rescore, no model calls
```

- Progress is saved after every question. If a run stops, repeat the command.
- If any question crashed, no reports are written until a repeat succeeds.
- If the config, data, databases or pipeline code change, the old responses are
  set aside (`*.old`), everything runs again and the change is logged in
  `run_metadata.json`.
- Do not delete `reports/checkpoint_final.json` after the final run.
- Commit the code with git before the final run.
- Delete `data/.llm_cache.json` before the final run if every answer must be
  freshly generated. Cached answers replay their original API time, so latency
  is unaffected, but the report counts how many answers came from the cache.

## Outputs

`reports/` for the final run, `reports/dev/` for development runs.

| File | Contents |
|---|---|
| `accuracy_comparison_table.csv` | Each config, in-domain and Spider |
| `hardness_and_schema_breakdown.csv` | By hardness, database, and both |
| `generated_sql_examples.json` | Gold SQL beside each config's answer |
| `error_analysis.md` | Results, comparisons, failure types, limitations |
| `run_metadata.json` | Config hash, model, seed, time, commit, history |
| `clarification_review.csv` | For the two reviewers |

## Reviewing clarifications

1. Open `clarification_review.csv` after a run.
2. Two reviewers enter `0` or `1` in `reviewer_1` and `reviewer_2`:
   does the question cover an expected clarification point?
3. If they differ, a third person fills `tiebreak`.
4. Save as CSV (comma separated) and run again with `--score-only`.

## After the final run

- Read the failures and every case in section 7 of `error_analysis.md`.
- Write your interpretation in a copy of the report. The generated file is
  overwritten on each run.
- Send the final numbers to M2.

## Rules chosen here that the team must approve

| Rule | Choice |
|---|---|
| Abstaining on a clear question | Fails every Suite A metric and counts as false abstention |
| Column order in results | Matters; column names do not |
| Filter values in EM | A different value is a mismatch (stricter than some Spider scoring) |
| ORDER BY in EM | The sequence of sort keys matters |
| Extra error categories | `execution_error`, `filtering_sorting`, `projection_mismatch`, `other_semantic` |
| One cause per failure | Earliest failed stage; then set operation or subquery, join, aggregation, filtering |
| Reviewer disagreement | A third reviewer decides |
| 95th percentile | Nearest-rank method |
| Cache hits | Kept in latency (the team's cache replays the original time); counted in the report |

If a rule changes, update the matching test first, then the code.

## Known limits

- EM and exact match are this project's own implementation, not the official
  Spider script, so the numbers are not comparable with published Spider scores.
- Some equivalent queries still count as different (for example a JOIN rewritten
  as a subquery). EX and section 7 help you find them.
- With `ORDER BY`, tied rows must come out in the same order. Gold queries need a
  tie-breaking column.
- Cache use is detected only if the pipeline exposes a `cache_hits` counter, as
  the team's does.
- Latency saved in a resumed run comes from the moment each question first ran.
- Tied sort keys in the team's data (checked against the databases):
  `spider_pets_1_004` keeps 5 cities but four share third place, and
  `univ_dev_008` keeps 3 departments but English and Business tie for the last
  place, so a correct answer can still be scored wrong. `univ_test_032` has ties
  inside its top 5 but a clear cutoff. Ask M1 to add a tie-breaking sort column
  to these gold queries (that changes a frozen dataset, so it needs the team's
  agreement and a new dataset hash). The evaluator also lists every answer that
  has the right rows in a different order, under "Same rows, different order" in
  `error_analysis.md`.
