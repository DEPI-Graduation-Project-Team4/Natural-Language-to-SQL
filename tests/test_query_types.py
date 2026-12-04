"""
Stage 4 Query-Type & End-to-End Gold SQL Verification Tests (Member 3).

Tests Gold SQL across all required Stage 4 query categories:
  1. Filtering     (WHERE, LIKE, IS NULL)
  2. Aggregation   (COUNT, AVG, SUM, MIN, MAX)
  3. Joins         (JOIN, LEFT JOIN, multi-table joins)
  4. Grouping      (GROUP BY, HAVING)
  5. Sorting       (ORDER BY, LIMIT)
  6. Nested queries (SUBQUERY)
  7. Set operations (UNION, INTERSECT, EXCEPT)

Also re-verifies EVERY answerable Gold SQL across all 4 benchmark datasets
(few_shot_pool, dev_set, test_set, spider_subset) through BOTH the real
M3 validator (src/validator.py) and real M3 read-only executor (src/executor.py),
and verifies syntax vs. semantic/schema error logging per query type.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest

from src.executor import execute_query, resolve_allowed_db_path
from src.schema_loader import extract_schema_metadata
from src.validator import validate_sql

logger = logging.getLogger(__name__)
PROJECT_DIR = Path(__file__).resolve().parent.parent

DATASET_FILES = [
    "data/few_shot_pool.json",
    "data/dev_set.json",
    "data/test_set.json",
    "data/spider_subset.json",
]

QUERY_TYPE_COMPONENTS: Dict[str, set[str]] = {
    "filtering": {"WHERE", "LIKE", "IS NULL"},
    "aggregation": {"COUNT", "AVG", "SUM", "MIN", "MAX"},
    "joins": {"JOIN", "LEFT JOIN"},
    "grouping": {"GROUP BY", "HAVING"},
    "sorting": {"ORDER BY", "LIMIT"},
    "nested_queries": {"SUBQUERY"},
    "set_operations": {"UNION", "INTERSECT", "EXCEPT"},
}


def _load_all_answerable_items() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for rel_path in DATASET_FILES:
        data = json.loads((PROJECT_DIR / rel_path).read_text(encoding="utf-8"))
        for item in data:
            if not item.get("is_ambiguous"):
                items.append({**item, "_source_file": rel_path})
    return items


ALL_GOLD_ITEMS = _load_all_answerable_items()


@pytest.fixture(scope="module")
def schema_cache() -> Dict[str, dict]:
    return {
        db_id: extract_schema_metadata(resolve_allowed_db_path(db_id), mode="grounded")
        for db_id in ("university", "concert_singer", "pets_1", "car_1")
    }


@pytest.mark.parametrize(
    "item",
    ALL_GOLD_ITEMS,
    ids=[f"{it['_source_file']}:{it['id']}" for it in ALL_GOLD_ITEMS],
)
def test_gold_sql_passes_real_validator_and_executor(
    schema_cache: Dict[str, dict],
    item: Dict[str, Any],
) -> None:
    """Re-verifies every Gold SQL item through M3's real validator and read-only executor."""
    db_id = item["db_id"]
    gold_sql = item["gold_sql"]
    db_path = resolve_allowed_db_path(db_id)

    val_res = validate_sql(gold_sql, schema_cache[db_id])
    assert val_res["status"] == "ok", (
        f"Gold SQL failed validator ({item['id']} on {db_id}): {val_res}"
    )

    exec_res = execute_query(gold_sql, db_path)
    assert exec_res["execution_success"] is True, (
        f"Gold SQL failed executor ({item['id']} on {db_id}): {exec_res}"
    )
    assert isinstance(exec_res["results_df"], pd.DataFrame)
    assert len(exec_res["results_df"]) >= 1, f"Gold SQL returned 0 rows ({item['id']})"


@pytest.mark.parametrize("query_type", list(QUERY_TYPE_COMPONENTS.keys()))
def test_all_stage4_query_types_covered_and_executable(
    schema_cache: Dict[str, dict],
    query_type: str,
) -> None:
    """Confirms every Stage 4 query type has Gold SQL items that validate and execute cleanly."""
    target_components = QUERY_TYPE_COMPONENTS[query_type]
    matching = [
        it
        for it in ALL_GOLD_ITEMS
        if target_components.intersection(set(it.get("sql_components", [])))
    ]
    assert len(matching) >= 2, f"Expected >= 2 Gold SQL items for query type '{query_type}'"

    syntax_errors = 0
    semantic_errors = 0
    for it in matching:
        db_id = it["db_id"]
        val_res = validate_sql(it["gold_sql"], schema_cache[db_id])
        if val_res["status"] == "syntax_error":
            syntax_errors += 1
        elif val_res["status"] != "ok":
            semantic_errors += 1
        else:
            exec_res = execute_query(it["gold_sql"], resolve_allowed_db_path(db_id))
            if not exec_res["execution_success"]:
                semantic_errors += 1

    logger.info(
        "Stage 4 query_type=%s tested=%d syntax_errors=%d semantic_errors=%d",
        query_type,
        len(matching),
        syntax_errors,
        semantic_errors,
    )
    assert syntax_errors == 0
    assert semantic_errors == 0


@pytest.mark.parametrize(
    "query_type,bad_syntax_sql,bad_semantic_sql",
    [
        (
            "filtering",
            "SELECT name FROM students WHERE (department = 'Physics'",
            "SELECT name FROM students WHERE nonexistent_col = 'Physics';",
        ),
        (
            "aggregation",
            "SELECT AVG(grade FROM grades;",
            "SELECT AVG(numeric_score) FROM grades;",
        ),
        (
            "joins",
            "SELECT s.name FROM students s JOIN enrollments e ON s.student_id =",
            "SELECT s.name FROM students s JOIN enrollments e ON s.student_id = e.bad_id;",
        ),
        (
            "grouping",
            "SELECT department, COUNT(*) FROM students GROUP BY;",
            "SELECT c.department, COUNT(*) FROM courses c GROUP BY c.department;",
        ),
        (
            "sorting",
            "SELECT name FROM students ORDER BY age DESC LIMIT;",
            "SELECT name FROM students ORDER BY unknown_rank DESC LIMIT 5;",
        ),
        (
            "nested_queries",
            "SELECT name FROM students WHERE age > (SELECT AVG(age) FROM students;",
            "SELECT name FROM students WHERE age > (SELECT AVG(salary) FROM students);",
        ),
        (
            "set_operations",
            "SELECT name FROM students UNION SELECT FROM courses;",
            "SELECT name FROM students INTERSECT SELECT title FROM courses;",
        ),
    ],
)
def test_syntax_vs_semantic_error_distinction_per_query_type(
    schema_cache: Dict[str, dict],
    query_type: str,
    bad_syntax_sql: str,
    bad_semantic_sql: str,
) -> None:
    """Verifies validator logs distinct syntax vs. semantic/schema errors for every query type."""
    univ_schema = schema_cache["university"]

    syn_res = validate_sql(bad_syntax_sql, univ_schema)
    sem_res = validate_sql(bad_semantic_sql, univ_schema)

    logger.info(
        "Error check query_type=%s syntax_status=%s semantic_status=%s",
        query_type,
        syn_res["status"],
        sem_res["status"],
    )
    assert syn_res["status"] == "syntax_error"
    assert sem_res["status"] == "schema_hallucination_error"
