# Natural Language to SQL — Schema-Agnostic, AST-Validated, Read-Only System

A 5-member **DEPI-ML Project 3** system that translates natural language questions into validated, read-only SQLite queries, handles ambiguous requests through multi-turn clarification, and explains query results concisely. Evaluated **in-domain** on a custom synthetic university database (`university.db`) and **cross-domain** on three unseen **Spider** databases (`concert_singer`, `pets_1`, `car_1`) following Yu et al. (2018).

---

## 1. Architecture & Controlled 3-Config Ablation

```text
Natural Language Question (+ optional clarification_reply)
        │
        ▼
[1] Allowlist Resolution (config/experiment_config.yaml)
        │   Strict db_id -> db_path mapping (rejects unknown DBs & traversal)
        ▼
[2] Schema Loader (src/schema_loader.py)
        │   Read-only PRAGMA introspection (tables, columns, DDL, FKs, 3 sample rows, low-cardinality values)
        ▼
[3] Prompt & LLM Generator (src/prompts.py, src/llm_generator.py)
        │   Single-factor ablation (8 static university few-shot pairs under [Demonstration Schema: university]):
        │     • baseline         : table/column names + few-shot + read-only rule (never abstains)
        │     • grounded_schema  : baseline + full DDL, PK/FK graph, sample rows, distinct values (never abstains)
        │     • grounded         : grounded_schema + ambiguity rules & structured clarification output
        │   Exponential backoff on HTTP 429 + deterministic cache (replays original API latency)
        ▼
[4] Defense-in-Depth Validation & Execution (src/validator.py, src/executor.py)
        │   • sqlglot SQLite AST parse -> syntax_error
        │   • Single-statement SELECT/CTE/set-op whitelist + sqlite_master/schema block -> security_violation
        │   • sqlglot.optimizer.qualify (lowercased, exp.Star() & SELECT alias aware) -> schema_hallucination_error
        │   • Read-only URI (?mode=ro) + PRAGMA query_only=ON + 3.0s watchdog + 1,000-row cap -> execution_error
        ▼
[5] Concise Result Explanation & Contract B Response (src/pipeline.py)
            LLM explanation with deterministic template fallback (non-empty guaranteed on status="ok")
```

---

## 2. Quickstart & Commands

### Environment Setup
```powershell
pip install -r requirements.txt
Copy-Item .env.example .env
# Add your GEMINI_API_KEY=... inside .env
```

### Seed Database & Verify Gold SQL (`--check-gold`)
```powershell
python src/setup_db.py               # Deterministic seed of data/university.db
python src/setup_db.py --check-gold  # Raw sqlite3 verification of all 4 dataset splits
```

### Run Full Test Suite (246 tests)
```powershell
python -m pytest -v
```
Covers Contract B & full pipeline (`tests/test_contract.py`), AST security & executor guards (`tests/test_validator.py`), all 7 Stage 4 query categories & 76 Gold SQLs (`tests/test_query_types.py`), metric unit tests (`tests/test_metrics.py`), and oracle integration (`tests/test_real_pipeline_integration.py`).

### Launch Interactive Streamlit App
```powershell
python -m streamlit run app.py
```
Features a 4-DB switcher (`university`, `concert_singer`, `pets_1`, `car_1`), Schema & Sample-Row Inspector, 3-way ablation config selector, Offline Stub vs. Live LLM toggle, multi-turn clarification box, validation badges, results table, explanation, and split latency chart.

### Run Evaluation & Reports
```powershell
python -m src.evaluate --split dev                   # 15 dev items (prompt tuning only)
python -m src.evaluate --split final                 # Frozen 40 test + 24 Spider items
python -m src.evaluate --split final --score-only    # Rescore locally (0 API calls)
```

### Master Demo Notebook
Open and run `notebooks/project_demo.ipynb` for a complete Stages 1–5 walkthrough, security demonstrations, evaluation charts, Spider research synthesis, and limitations.

---

## 3. Headline Final Evaluation Results (`gemini-3.1-flash-lite`, seed=42)

| Domain | Config | Syntax / Schema / Exec | Component EM | Strict EX | Relaxed EX* | Ambiguity (Suite B) | Mean Latency (Val+Exec) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **In-Domain** (`university`, n=32/40) | `baseline` | 100% / 100% / 100% | 25.0% (8/32) | 40.6% (13/32) | 90.6% (29/32) | Never abstains (R=0%, FA=0%) | 9,349 ms (8.3 ms) |
| **In-Domain** (`university`, n=32/40) | `grounded_schema` | 100% / 100% / 100% | 25.0% (8/32) | 40.6% (13/32) | 90.6% (29/32) | Never abstains (R=0%, FA=0%) | 6,909 ms (8.2 ms) |
| **In-Domain** (`university`, n=32/40) | `grounded` | 100% / 100% / 100% | 25.0% (8/32) | 40.6% (13/32) | 90.6% (29/32) | **P=100% (4/4), R=50% (4/8), F1=0.667, FA=0%, Rel=100% (4/4)** | 11,848 ms (9.1 ms) |
| **Spider** (3 DBs, n=24) | `baseline` | 100% / 100% / 100% | 54.2% (13/24) | 87.5% (21/24) | — | Never abstains (FA=0%) | 5,445 ms (8.5 ms) |
| **Spider** (3 DBs, n=24) | `grounded_schema` | 100% / 100% / 100% | **66.7% (16/24)** | **100.0% (24/24)** | — | Never abstains (FA=0%) | 8,490 ms (8.5 ms) |
| **Spider** (3 DBs, n=24) | `grounded` | 100% / 100% / 100% | **66.7% (16/24)** | **100.0% (24/24)** | — | 0 ambiguous (FA=0%) | 6,869 ms (8.4 ms) |

*\*Supplementary diagnostic:* 13 of 19 strict in-domain EX misses stem from unrequested extra ID/context columns in Gold SQL (`projection_mismatch`); ignoring unrequested extra Gold columns yields **29/32 (90.6%)** Relaxed EX across all three modes. Full tables, failure taxonomy, and `EX > EM` cases are in `reports/error_analysis.md`, `reports/accuracy_comparison_table.csv`, and `reports/hardness_and_schema_breakdown.csv`.

---

## 4. Repository Structure & 5-Member Ownership

| Path | Owner | Purpose |
| :--- | :---: | :--- |
| `data/schema.sql`, `src/setup_db.py`, `data/university.db`, `data/*.json`, `data/spider_dbs/`, `README.md`, `.env.example` | M1 | Synthetic DB, leakage-free splits, 3 Spider DBs, raw-sqlite3 `--check-gold`, documentation |
| `src/schema_loader.py`, `src/prompts.py`, `src/llm_generator.py`, `reports/research_connection_spider.md` | M2 | Read-only schema extractor, 3-config prompts with few-shot isolation, LLM client/cache/explainer, Spider paper analysis |
| `src/validator.py`, `src/executor.py`, `tests/test_validator.py`, `tests/test_query_types.py` | M3 | `sqlglot` AST security & schema validator, defense-in-depth read-only executor, security & Stage 4 query-type test suites |
| `src/evaluate.py`, `tests/test_metrics.py`, `tests/test_real_pipeline_integration.py`, `reports/*` | M4 | Suites A/B evaluation harness, metric unit tests, comparison tables, breakdown CSV, error analysis, run metadata |
| `config/experiment_config.yaml`, `src/__init__.py`, `src/pipeline.py`, `app.py`, `notebooks/project_demo.ipynb`, `requirements.txt`, `tests/test_contract.py`, `tests/fixtures/mock_responses.json` | M5 | Config & dataset hashes, end-to-end pipeline, Contract B tests, Streamlit UI, master demo notebook |

---

## 5. Responsible Use & Known Limitations

- **Data Privacy & Licensing:** `data/university.db` is 100% synthetically generated (zero real personal or student records). The three cross-domain databases (`concert_singer`, `pets_1`, `car_1`) are sourced from the **Spider** benchmark under **CC BY-SA 4.0**, with attribution to:
  > Yu, T., Zhang, R., Yang, K., Yasunaga, M., Wang, D., Li, Z., Ma, J., Li, I., Yao, Q., Roman, S., Zhang, Z., & Radev, D. (2018). *Spider: A Large-Scale Human-Labeled Dataset for Complex and Cross-Domain Semantic Parsing and Text-to-SQL Task*. EMNLP 2018.
- **Pretraining Contamination:** Spider is a public academic dataset and foundation models may have seen its schemas and queries during pretraining. Throughout this project, *"unseen"* strictly means **unseen by our prompts and few-shot pool**. The freshly authored `university.db` serves as our contamination-free control.
- **Small Sample Variance:** With 8 items per hardness tier (`test_set.json`) and 8 items per Spider database (`spider_subset.json`), 1–2 item differences fall within sampling noise. All reported percentages include exact `n`.
- **Nondeterminism, Model Quota & Free-Tier Latency:** Setting `temperature=0.0` does not guarantee identical outputs across hosted API versions. The final evaluation used `gemini-3.1-flash-lite` (recorded in `reports/run_metadata.json` and aligned in `config/experiment_config.yaml`) because `gemini-4-hydrogen` is limited to 20 requests/day on the free tier. High end-to-end latencies (5.4–11.8 s mean) reflect free-tier (~15 RPM) HTTP 429 retry backoff, whereas local AST validation + read-only execution averages **~8.5 ms**.
- **Generative SQL Can Be Plausibly Wrong:** Benchmark execution accuracy does not guarantee correctness on arbitrary production queries. Our read-only AST firewall and SQLite sandbox (`mode=ro`, `PRAGMA query_only=ON`, allowlist, 3.0s timeout, 1,000-row cap) eliminate write/destructive risk, **not** logically incorrect analytical answers — human review remains essential for high-stakes decisions.
