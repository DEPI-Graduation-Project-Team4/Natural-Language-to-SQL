# Research Connection: The Spider Benchmark and Cross-Domain Semantic Parsing

**Authors:** Team 4 (Member 2: Prompt, Schema Grounding, Ambiguity & Research Engineer)  
**Reference Paper:** Yu, T., Zhang, R., Yang, K., Yasunaga, M., Wang, D., Li, Z., Ma, J., Li, I., Yao, Q., Roman, S., Zhang, Z., & Radev, D. (2018). *Spider: A Large-Scale Human-Labeled Dataset for Complex and Cross-Domain Semantic Parsing and Text-to-SQL Task*. Proceedings of EMNLP 2018.

---

## 1. Introduction & Problem Formulation

The seminal work by Yu et al. (2018) introduced **Spider**, establishing the benchmark for evaluating whether natural language interfaces to databases can generalize across diverse domains. Prior to Spider, Text-to-SQL research relied largely on single-domain datasets such as ATIS (flight reservations) and GeoQuery (geography). While models achieved high accuracy on those benchmarks, they did so largely by memorizing domain-specific column names, domain vocabularies, and fixed query templates. When deployed to a new database schema, their performance collapsed.

Spider reformulated Text-to-SQL as a **cross-domain semantic parsing problem**:
$$\text{Given a natural language question } Q \text{ and an arbitrary relational database schema } S = \langle T, C, R \rangle \text{ (tables, columns, foreign key relations)},$$
$$\text{generate an executable, read-only SQL query } Y \text{ that correctly retrieves the requested information.}$$

Our project builds directly upon the principles established in the Spider paper, adopting its schema representation standards, hardness classification taxonomy, and cross-domain database-split methodology.

---

## 2. The Database-Split Methodology

Spider introduced the **database-split** paradigm to test true generalization:

* **Traditional Split (Question-Split):** Training and test sets share the same database schemas; only natural language questions differ. This measures how well a model interpolates within a known schema.
* **Database-Split (Cross-Domain):** The databases present in the evaluation split are **strictly disjoint** from those used during model training or few-shot demonstration.

### Application in Our Architecture
To evaluate both in-domain depth and cross-domain generalization, our project establishes two complementary evaluation regimes:
1. **In-Domain Evaluation (`university.db`):** A custom, freshly authored university schema used for tuning (`dev_set.json`) and held-out in-domain evaluation (`test_set.json`).
2. **Cross-Domain Evaluation (`spider_subset.json`):** 24 carefully stratified question-SQL pairs evaluated across three unseen Spider databases:
   * `concert_singer.sqlite` (Music/entertainment domain)
   * `pets_1.sqlite` (Veterinary/animal adoption domain)
   * `car_1.sqlite` (Automotive specifications domain)

None of these three Spider databases are ever shown in our few-shot demonstration examples.

---

## 3. Query Hardness & Metric Definitions

### 3.1 Hardness Tiers
Yu et al. categorized SQL queries into four distinct hardness levels based on syntactic and structural complexity:
* **Easy:** Single-table queries using simple filtering (`WHERE`), basic projections, and limit clauses without complex nesting.
* **Medium:** Involves aggregations (`COUNT`, `AVG`, `SUM`, `MIN`, `MAX`), `GROUP BY`, `HAVING`, basic two-table `JOIN` operations, or sorting with `ORDER BY`.
* **Hard:** Multi-table joins across three or more tables, nested subqueries in `WHERE` or `HAVING`, and set operations (`INTERSECT`, `UNION`, `EXCEPT`).
* **Extra Hard:** Queries requiring multiple complex components simultaneously (e.g., subqueries combined with multiple joins, group-by aggregations, and windowing/set operations).

Our held-out benchmark (`test_set.json` and `spider_subset.json`) maintains a strict balance across all four hardness tiers (8 items per tier in the university test set; 2 items per tier across each of the 3 Spider databases).

### 3.2 Evaluation Metrics
The Spider benchmark highlighted the trade-off between structural string comparison and execution correctness:

1. **Exact-Match (EM) / Component Set Match:**
   * Compares the generated SQL against the Gold SQL AST component by component (e.g., `SELECT` columns, `WHERE` conditions, `JOIN` clauses).
   * *Limitation:* EM suffers from significant false negatives due to **semantic equivalence**. For instance, inner joins can be specified in different table orders (`A JOIN B` vs `B JOIN A`), aliases can vary, or equivalent logic can be formulated via a subquery rather than a join.
2. **Execution Accuracy (EX):**
   * Executes both the generated query and the Gold SQL query against the SQLite database and verifies whether the returned result sets (tuples) match.
   * *Limitation:* Accidental false positives can occur if the database state is sparse, causing two semantically different queries to yield identical empty or single-row result sets.

Our Stage 5 evaluation suite (`src/evaluate.py`) computes and reports both metrics independently to capture this exact nuance.

---

## 4. Critical Research Limitations & The Contamination Caveat

Modern Large Language Models (e.g., Gemini 1.5, GPT-4) postdate the publication of the Spider dataset by several years. This introduces critical methodological challenges that our project explicitly addresses:

### 4.1 LLM Pretraining Data Contamination
Because Spider is an open-source, highly cited academic benchmark published on GitHub, Kaggle, and paper repositories, its schemas, questions, and Gold SQL queries are undoubtedly part of the public web text crawled during LLM pretraining.
* In our experimental design, **"unseen" strictly means unseen by our prompts, few-shot examples, and pipeline code**; it does not guarantee that the foundation model has never encountered the Spider strings before.
* **Our Solution:** The custom `university.db` serves as our **contamination-free control**. Because `university.db` was authored and seeded entirely within this project, it represents a genuinely zero-contamination benchmark.

### 4.2 The Real-World Ambiguity Blind Spot in Spider
A fundamental assumption of the Spider benchmark is that every natural language query is well-formed, fully specified, and unambiguous. In real-world enterprise databases, this assumption fails routinely. Users ask underspecified questions such as:
* *"Who is the best student?"* (Undefined metric: highest GPA? most credits? fewest failed courses?)
* *"Show student phone numbers."* (Missing attribute in schema)
* *"Who enrolled recently?"* (Vague temporal window)

Standard Spider-trained systems will aggressively hallucinate an arbitrary metric or column to return SQL. In contrast, our Stage 3 **Grounded** system implements explicit **Ambiguity Detection & Structured Abstention**: when a query is vague or underspecified, the model asks a targeted clarification question rather than executing invalid or misleading queries.

---

## 5. Architectural Influence on Our System

The insights from Yu et al. (2018) directly shaped our system architecture across all five members:

```
[Natural Language Question]
           │
           ▼
┌──────────────────────────────────────────────┐
│  Stage 2 & 3: Prompt & Schema Grounding (M2) │
│  - Dynamic schema extraction via PRAGMA      │
│  - Demonstration few-shot isolation          │
│  - Single-factor ablation configs            │
│  - Ambiguity detection & structured output   │
└──────────────────────────────────────────────┘
           │
           ▼
┌──────────────────────────────────────────────┐
│  Stage 4: AST Security & Validation (M3)     │
│  - sqlglot AST verification & lowercase norm │
│  - Strict read-only SQLite URI (mode=ro)     │
└──────────────────────────────────────────────┘
           │
           ▼
┌──────────────────────────────────────────────┐
│  Stage 5: Spider-Compliant Evaluation (M4)   │
│  - EM (normalized AST) vs EX (tuples)        │
│  - Stratification by hardness & domain       │
└──────────────────────────────────────────────┘
```

1. **Schema-Agnostic Programmatic Extraction (`src/schema_loader.py`):** Rather than hardcoding table schemas, our loader uses SQLite `PRAGMA` introspection, allowing the pipeline to seamlessly switch from `university.db` to any arbitrary Spider database without code modifications.
2. **Cross-Schema Few-Shot Isolation (`src/prompts.py`):** To prevent the LLM from confusing the demonstration schema with the target database, static few-shot pairs are isolated under `[Demonstration Schema: university]` while the current query target is labeled `[Target Database Schema: <db_id>]`.
3. **Controlled Single-Factor Ablation:** We systematically ablate `baseline` (names only) vs `grounded_schema` (full DDL, foreign keys, and sample rows) vs `grounded` (+ ambiguity detection) to isolate the exact contribution of each component.

---

## 6. Empirical Results & Analysis

The table below reports the final Stage 5 evaluation results (`gemini-3.1-flash-lite`, `temperature=0.0`, `seed=42`, `0` cache hits) across all three configurations on `test_set.json` (`n = 40`: 32 answerable + 8 ambiguous) and `spider_subset.json` (`n = 24`: 3 unseen DBs × 8):

| Configuration | Domain | Syntax Validity (%) | Schema Compliance (%) | Execution Accuracy (EX %) | Component EM (%) | Ambiguity F1 | Mean Latency (ms) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Baseline** | In-Domain (University, n=32/40) | 100.0% (32/32) | 100.0% (32/32) | 40.6% (13/32)* | 25.0% (8/32) | N/A (Never abstains; R=0%, FA=0%) | 9,349.2 |
| **Baseline** | Cross-Domain (Spider, n=24) | 100.0% (24/24) | 100.0% (24/24) | 87.5% (21/24) | 54.2% (13/24) | N/A (Never abstains; FA=0%) | 5,444.7 |
| **Grounded Schema** | In-Domain (University, n=32/40) | 100.0% (32/32) | 100.0% (32/32) | 40.6% (13/32)* | 25.0% (8/32) | N/A (Never abstains; R=0%, FA=0%) | 6,909.0 |
| **Grounded Schema** | Cross-Domain (Spider, n=24) | 100.0% (24/24) | 100.0% (24/24) | **100.0% (24/24)** | **66.7% (16/24)** | N/A (Never abstains; FA=0%) | 8,490.2 |
| **Grounded** | In-Domain (University, n=32/40) | 100.0% (32/32) | 100.0% (32/32) | 40.6% (13/32)* | 25.0% (8/32) | **0.667** (P=100%, R=50%, FA=0%, Rel=100%) | 11,848.1 |
| **Grounded** | Cross-Domain (Spider, n=24) | 100.0% (24/24) | 100.0% (24/24) | **100.0% (24/24)** | **66.7% (16/24)** | N/A (0 ambiguous; FA=0%) | 6,869.1 |

*\*Supplementary diagnostic:* 13 of 19 strict in-domain EX mismatches stem from Gold SQL projecting extra ID/context columns not requested in the English question (`projection_mismatch`); ignoring unrequested extra Gold columns raises in-domain **Relaxed EX to 90.6% (29/32)** across all three configs.

### Key Empirical Findings
1. **Schema Grounding Pays Off Cross-Domain:** On the three unseen Spider databases (`concert_singer`, `pets_1`, `car_1`), adding full DDL, PK/FK join graphs, 3 sample rows, and low-cardinality values (`grounded_schema`) improved EX from **87.5% (21/24) → 100.0% (24/24)** (+3 items, exceeding our 2-item small-sample noise threshold) and Component EM from **54.2% → 66.7%**, specifically resolving complex Hard/Extra-Hard multi-table joins and subqueries (`spider_car_1_006`, `spider_car_1_008`, `spider_pets_1_008`).
2. **EX > EM Confirms Spider's Metric Trade-off:** Every Spider config exhibited **8 semantic equivalence cases (`EX > EM`)** and every in-domain config exhibited **5**, where valid SQL paraphrases (e.g., `JOIN` vs. `IN` subquery, `NOT IN` vs. `EXCEPT`) produced exact Gold result tuples despite differing AST clause structures.
3. **Safe Ambiguity Abstention Without Regressing Answerable SQL:** Enabling ambiguity rules in `grounded` mode preserved **100.0% Spider EX** and **0.0% false abstention** across all 56 answerable queries, while catching **4/8 (50.0% recall)** ambiguous queries with **100.0% precision** and **100.0% dual-reviewer Clarification Relevance (4/4)**.
4. **Latency & Contamination Context:** Local AST validation and read-only SQLite execution averaged **8.2–9.1 ms**; total end-to-end latency (**5.4–11.8 s**) reflects Gemini free-tier (~15 RPM) HTTP 429 retry backoff. Consistent with Section 4.1, Spider's 100% grounded EX may partially reflect LLM pretraining exposure, whereas the custom `university.db` (100% schema compliance, 90.6% Relaxed EX) serves as our contamination-free control.

---

## 7. Conclusion

By grounding our project in the rigorous methodology of Yu et al. (2018), our system bridges the gap between academic cross-domain semantic parsing and production-ready safety. While Spider demonstrated the necessity of evaluating on unseen schemas, our additions—dynamic schema reflection, read-only AST sandboxing, and interactive ambiguity handling—extend the Spider paradigm toward reliable, real-world deployment.
