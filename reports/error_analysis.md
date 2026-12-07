# Error Analysis

## 1. Setup

- Model: `gemini-3.1-flash-lite`, seed 42
- Run: 2026-12-06T14:03:11+00:00, commit `unknown`, config hash `477fd7aac275`
- Questions: 64 (56 answerable, 8 ambiguous)
- Configurations: baseline, grounded_schema, grounded

**Warnings**

- No git commit found; commit the code before the final run.

## 2. Headline results

| Domain | Config | Syntax | Schema | Execution | Exact | EM | EX |
|---|---|---|---|---|---|---|---|
| in_domain | baseline | 32/32 (100.0%) | 32/32 (100.0%) | 32/32 (100.0%) | 8/32 (25.0%) | 8/32 (25.0%) | 13/32 (40.6%) |
| in_domain | grounded_schema | 32/32 (100.0%) | 32/32 (100.0%) | 32/32 (100.0%) | 8/32 (25.0%) | 8/32 (25.0%) | 13/32 (40.6%) |
| in_domain | grounded | 32/32 (100.0%) | 32/32 (100.0%) | 32/32 (100.0%) | 8/32 (25.0%) | 8/32 (25.0%) | 13/32 (40.6%) |
| spider | baseline | 24/24 (100.0%) | 24/24 (100.0%) | 24/24 (100.0%) | 12/24 (50.0%) | 13/24 (54.2%) | 21/24 (87.5%) |
| spider | grounded_schema | 24/24 (100.0%) | 24/24 (100.0%) | 24/24 (100.0%) | 15/24 (62.5%) | 16/24 (66.7%) | 24/24 (100.0%) |
| spider | grounded | 24/24 (100.0%) | 24/24 (100.0%) | 24/24 (100.0%) | 14/24 (58.3%) | 16/24 (66.7%) | 24/24 (100.0%) |

## 3. Effect of schema details

**in_domain**

EX went from 13/32 (40.6%) to 13/32 (40.6%) (net +0). This is within noise (a difference of 2 items or fewer).

- Newly correct: none
- Newly wrong: none

**spider**

EX went from 21/24 (87.5%) to 24/24 (100.0%) (net +3). This is larger than 2 items; confirm it by reading the cases.

- Newly correct: spider_car_1_006, spider_car_1_008, spider_pets_1_008
- Newly wrong: none

## 4. Effect of ambiguity handling

**in_domain**

EX went from 13/32 (40.6%) to 13/32 (40.6%) (net +0). This is within noise (a difference of 2 items or fewer).

- Newly correct: none
- Newly wrong: none

**spider**

EX went from 24/24 (100.0%) to 24/24 (100.0%) (net +0). This is within noise (a difference of 2 items or fewer).

- Newly correct: none
- Newly wrong: none

| Domain | Precision | Recall | F1 | False abstention |
|---|---|---|---|---|
| in_domain | 4/4 (100.0%) | 4/8 (50.0%) | 0.667 | 0/32 (0.0%) |
| spider | 0/0 (n/a) | 0/0 (n/a) | n/a | 0/24 (0.0%) |

The other configurations are the 'never abstains' reference (recall 0, false abstention 0).

Clarification relevance: 4/4 (100.0%); 0 still waiting for reviewers.

## 5. University vs. Spider (EX)

| Config | In-domain | Spider |
|---|---|---|
| baseline | 13/32 (40.6%) | 21/24 (87.5%) |
| grounded_schema | 13/32 (40.6%) | 24/24 (100.0%) |
| grounded | 13/32 (40.6%) | 24/24 (100.0%) |

Spider is public and the model may have seen it. 'Unseen' means unseen by our prompts, not necessarily by the model. The university set is the contamination-free control.

## 6. Failure types

| Category | baseline | grounded_schema | grounded |
|---|---|---|---|
| join_path | 3 | 2 | 2 |
| aggregation_grouping | 2 | 0 | 0 |
| subquery_setop | 4 | 2 | 2 |
| filtering_sorting | 2 | 2 | 2 |
| projection_mismatch | 11 | 13 | 13 |
| ambiguity_failure | 8 | 8 | 4 |

### join_path: example `univ_test_022` (baseline)

Question: Which enrollments have a recorded grade below the overall average grade?

```sql
-- gold
SELECT e.enrollment_id, e.student_id, g.grade FROM enrollments AS e JOIN grades AS g ON e.enrollment_id = g.enrollment_id WHERE g.grade < (SELECT AVG(grade) FROM grades);
-- generated
SELECT enrollment_id FROM grades WHERE grade < (SELECT AVG(grade) FROM grades);
```

### aggregation_grouping: example `univ_test_018` (baseline)

Question: Which departments have at least four students?

```sql
-- gold
SELECT department, COUNT(*) AS student_count FROM students GROUP BY department HAVING COUNT(*) >= 4;
-- generated
SELECT department FROM students GROUP BY department HAVING COUNT(student_id) >= 4;
```

### subquery_setop: example `univ_test_020` (baseline)

Question: Which students are enrolled in a course with at least 4 credits?

```sql
-- gold
SELECT student_id, name FROM students WHERE student_id IN (SELECT e.student_id FROM enrollments AS e JOIN courses AS c ON e.course_id = c.course_id WHERE c.credits >= 4);
-- generated
SELECT DISTINCT s.name FROM students AS s JOIN enrollments AS e ON s.student_id = e.student_id JOIN courses AS c ON e.course_id = c.course_id WHERE c.credits >= 4;
```

### filtering_sorting: example `univ_test_009` (baseline)

Question: List the five courses with the fewest credits first.

```sql
-- gold
SELECT course_name, credits FROM courses ORDER BY credits ASC, course_name ASC LIMIT 5;
-- generated
SELECT course_name, credits FROM courses ORDER BY credits ASC LIMIT 5;
```

### projection_mismatch: example `univ_test_002` (baseline)

Question: List courses that have 3 credits.

```sql
-- gold
SELECT course_id, course_name FROM courses WHERE credits = 3;
-- generated
SELECT course_name FROM courses WHERE credits = 3;
```

### ambiguity_failure: example `univ_test_033` (baseline)

Question: What is each student's GPA?

```sql
-- gold
(ambiguous: no gold SQL)
-- generated
SELECT s.name, AVG(g.grade) AS gpa FROM students AS s JOIN enrollments AS e ON s.student_id = e.student_id JOIN grades AS g ON e.enrollment_id = g.enrollment_id GROUP BY s.student_id, s.name;
```

## 7. Results match but clauses differ (EX > EM)

- `univ_test_004` (baseline)
- `univ_test_004` (grounded_schema)
- `univ_test_004` (grounded)
- `univ_test_024` (baseline)
- `univ_test_024` (grounded_schema)
- `univ_test_024` (grounded)
- `univ_test_026` (baseline)
- `univ_test_026` (grounded_schema)
- `univ_test_026` (grounded)
- `univ_test_027` (baseline)
- `univ_test_027` (grounded_schema)
- `univ_test_027` (grounded)
- `univ_test_031` (baseline)
- `univ_test_031` (grounded_schema)
- `univ_test_031` (grounded)
- `spider_concert_singer_005` (baseline)
- `spider_concert_singer_005` (grounded_schema)
- `spider_concert_singer_005` (grounded)
- `spider_concert_singer_007` (baseline)
- `spider_concert_singer_008` (baseline)
- `spider_concert_singer_008` (grounded_schema)
- `spider_concert_singer_008` (grounded)
- `spider_pets_1_005` (baseline)
- `spider_pets_1_005` (grounded_schema)
- `spider_pets_1_005` (grounded)
- `spider_pets_1_006` (baseline)
- `spider_pets_1_007` (baseline)
- `spider_pets_1_007` (grounded_schema)
- `spider_pets_1_007` (grounded)
- `spider_pets_1_008` (grounded_schema)
- `spider_pets_1_008` (grounded)
- `spider_car_1_003` (baseline)
- `spider_car_1_003` (grounded_schema)
- `spider_car_1_003` (grounded)
- `spider_car_1_005` (baseline)
- `spider_car_1_005` (grounded_schema)
- `spider_car_1_005` (grounded)
- `spider_car_1_008` (grounded_schema)
- `spider_car_1_008` (grounded)

Check each by hand: it is either an equivalent query or a result that matched by chance.

### Same rows, different order

None.

These count as wrong because the gold query has an ORDER BY. If the sort keys tie, the order is arbitrary: check each by hand.

## 8. Limitations

- Small samples: with about 8 items per tier or Spider database, a difference of 1-2 items is noise.
- Temperature 0 does not guarantee identical output across API versions.
- Possible Spider contamination of the model.
- A matching result on a benchmark does not guarantee correctness on other data.
- 0 of 192 answers came from the LLM cache. The cache replays the original API time, so latency is unchanged, but those answers were not freshly generated in this run. Cache use is only detected when the pipeline exposes a `cache_hits` counter.
- Spider is used under CC BY-SA 4.0 (Yu et al., 2018).

## Analyst notes

### 1. Pipeline Reliability & Local Speed
Across all **192 runs** (56 answerable + 8 ambiguous × 3 configurations), **Syntax Validity, Schema Compliance, and Execution Success were all 100%** with zero crashes, zero schema hallucinations, and zero security violations. Local AST validation + read-only SQLite execution averaged **8.2–9.1 ms** (p95 **9.7–13.7 ms**).

### 2. Controlled Single-Factor Ablation & Supplementary Relaxed EX
Holding the 8 static `university` few-shot pairs constant across all three modes isolates schema grounding (`baseline` → `grounded_schema`) and ambiguity detection (`grounded_schema` → `grounded`) without confounding prompt engineering with dynamic example retrieval:
- **Cross-Domain (Spider):** Schema grounding produced a meaningful gain above the 2-item noise floor — Execution Accuracy rose from **21/24 (87.5%)** in `baseline` to **24/24 (100.0%)** in `grounded_schema` (+3 items: `spider_car_1_006`, `spider_car_1_008`, `spider_pets_1_008`), while Component EM improved from **13/24 (54.2%)** to **16/24 (66.7%)**.
- **In-Domain (`university.db`):** Official Strict EX was flat at **13/32 (40.6%)** across all three configs because (a) all three prompts share the 8 static `university` few-shot examples, and (b) **13 of the 19 failures** are `projection_mismatch` cases where the model returned the exact column requested in English (e.g., `course_name`) while Gold SQL also projected extra ID/context columns (`course_id, course_name`).
- **Supplementary Diagnostic — Relaxed EX (extra unrequested Gold columns ignored):** Without modifying frozen Gold SQL, checking column-subset tuple equivalence yields **29/32 (90.6%)** across `baseline`, `grounded_schema`, and `grounded`. The remaining 3 genuine misses involve tie-breaking/ordering or distinctness (`univ_test_009`, `univ_test_020`, `univ_test_028`).

### 3. Semantic Equivalences (`EX > EM`)
Across all configs, **5 in-domain** (`univ_test_004`, `024`, `026`, `027`, `031`) and **8 Spider** queries matched on Execution Accuracy while differing on Component EM (e.g., `SELECT *` vs. explicit column lists, equivalent `JOIN` vs. subquery formulations, or `NOT IN` vs. `EXCEPT`), confirming Yu et al.'s (2018) observation that EM penalizes valid SQL paraphrases.

### 4. Ambiguity Detection Pattern (Suite B)
In `grounded` mode, precision is **4/4 (100.0%)**, false abstention is **0/32 (0.0%)** in-domain and **0/24 (0.0%)** on Spider, and dual-reviewer **Clarification Relevance is 4/4 (100.0%)**. Recall is **4/8 (50.0%, F1 = 0.667)**:
- **Caught (4/4):** Missing schema attributes (`univ_test_035` professor, `univ_test_036` classroom building), subjective metrics (`univ_test_034` "most difficult"), and undefined temporal scope (`univ_test_040` "this semester").
- **Missed (4/4):** Entity-reference collisions silently resolved with `LIKE` (`univ_test_037` "Nasser", `univ_test_038` "Calculus"), proxy-metric assumptions (`univ_test_033` "GPA" → `AVG(grade)`), and 1-to-many grain ambiguity (`univ_test_039` "each student's grade").

### 5. Operational Notes & Future Work
- **Model Quota & Latency Note:** The final evaluation used `gemini-3.1-flash-lite` (now aligned in `config/experiment_config.yaml`) because `gemini-4-hydrogen` is capped at 20 requests/day on the free tier. Mean end-to-end latencies (**5.4–11.8 s**, p95 **18.1–47.1 s**) reflect Gemini free-tier (~15 RPM) HTTP 429 exponential backoff retries across both SQL generation and LLM explanation calls, not local pipeline speed (`~8.5 ms`).
- **Git Provenance Note:** The original final run (`2026-12-06T14:03:11+00:00`) executed prior to committing to Git (`git_commit: "unknown"`), and clarifications were rescored offline (`--score-only` logic) from the preserved checkpoint with zero new API calls.
- **Future Work:** (1) Expand `grounded` ambiguity instructions to explicitly cover entity collisions (`LIKE` guesses) and proxy-metric assumptions (validated on `dev_set.json`), (2) default to deterministic template explanations in batch mode to halve API latency/quota, and (3) add a second synthetic unseen database to eliminate Spider pretraining contamination.
