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

Clarification relevance: 0/0 (n/a); 4 still waiting for reviewers.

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

_Write your interpretation here and keep a copy: this file is regenerated on every run._
