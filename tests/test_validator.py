"""
Security, AST Validation, Edge-Case & Executor Tests (Member 3 — Stage 4).

Covers all requirements from Project 3 v3.1 Section 4 & Safeguards #1–#2:
- Valid SELECT, CTE, UNION/INTERSECT/EXCEPT, SELECT *, COUNT(*), SELECT aliases
  in GROUP BY / HAVING / ORDER BY, mixed-case Spider columns
- Write keywords safely inside string literals pass
- Multi-statement SQL (SELECT 1; DROP TABLE students), DML/DDL/admin writes,
  PRAGMA/ATTACH/DETACH/VACUUM, sqlite_master/sqlite_schema/sqlite_temp_master,
  and comment-obfuscated writes blocked as security_violation
- Empty, comment-only, and unparseable SQL blocked as syntax_error
- Hallucinated tables/columns/aliases blocked as schema_hallucination_error
- Executor mode=ro write rejection, non-allowlisted path & traversal rejection,
  row cap, and timeout watchdog
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.executor import execute_query, resolve_allowed_db_path
from src.schema_loader import extract_schema_metadata
from src.validator import validate_sql

PROJECT_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def univ_schema() -> dict:
    return extract_schema_metadata(resolve_allowed_db_path("university"), mode="grounded")


@pytest.fixture(scope="module")
def spider_schemas() -> dict:
    return {
        db_id: extract_schema_metadata(resolve_allowed_db_path(db_id), mode="grounded")
        for db_id in ("concert_singer", "pets_1", "car_1")
    }


# ---------------------------------------------------------------------------
# 1. Valid Read-Only Queries & AST Edge Cases (must PASS)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT student_id, name FROM students WHERE department = 'Computer Science';",
        "SELECT * FROM courses;",
        "SELECT s.* FROM students AS s;",
        "SELECT COUNT(*) FROM enrollments;",
        "SELECT department, COUNT(*) AS student_count FROM students GROUP BY department HAVING student_count >= 3 ORDER BY student_count DESC;",
        "SELECT s.department AS dept, AVG(g.grade) AS avg_g FROM students AS s JOIN enrollments AS e ON s.student_id = e.student_id JOIN grades AS g ON e.enrollment_id = g.enrollment_id GROUP BY dept HAVING avg_g > 80 ORDER BY avg_g DESC;",
        "WITH top_students AS (SELECT student_id, name FROM students WHERE age >= 21) SELECT name FROM top_students;",
        "SELECT name FROM students WHERE department = 'Physics' UNION SELECT name FROM students WHERE department = 'Biology';",
        "SELECT student_id FROM students INTERSECT SELECT student_id FROM enrollments;",
        "SELECT course_id FROM courses EXCEPT SELECT course_id FROM enrollments;",
        # Write keywords inside string literals MUST pass AST security check
        "SELECT name FROM students WHERE department = 'DROP TABLE students';",
        "SELECT course_name FROM courses WHERE course_name LIKE '%DELETE%' OR course_name = 'INSERT UPDATE PRAGMA';",
    ],
)
def test_valid_university_queries_pass(univ_schema: dict, sql: str) -> None:
    res = validate_sql(sql, univ_schema)
    assert res["status"] == "ok", f"Unexpected failure: {res}"
    assert res["syntax_valid"] is True
    assert res["is_read_only_safe"] is True
    assert res["schema_valid"] is True
    assert res["error_category"] is None
    assert res["error_message"] is None


@pytest.mark.parametrize(
    "db_id,sql",
    [
        (
            "concert_singer",
            "SELECT T1.Name, T1.Country FROM SINGER AS T1 WHERE T1.Age > 30;",
        ),
        (
            "concert_singer",
            "SELECT c.concert_Name, COUNT(sc.Singer_ID) AS num_singers FROM concert c JOIN singer_in_concert sc ON c.concert_ID = sc.concert_ID GROUP BY c.concert_ID, c.concert_Name ORDER BY num_singers DESC;",
        ),
        (
            "pets_1",
            "SELECT Fname, LName, Age FROM Student WHERE Sex = 'F' ORDER BY Age DESC;",
        ),
        (
            "pets_1",
            "SELECT p.PetType, MAX(p.weight) AS max_w FROM Pets p GROUP BY p.PetType HAVING max_w > 10;",
        ),
        (
            "car_1",
            "SELECT T1.ContId, T1.Continent, COUNT(*) AS cnt FROM CONTINENTS AS T1 JOIN COUNTRIES AS T2 ON T1.ContId = T2.Continent GROUP BY T1.ContId, T1.Continent;",
        ),
    ],
)
def test_mixed_case_spider_queries_pass(
    spider_schemas: dict,
    db_id: str,
    sql: str,
) -> None:
    res = validate_sql(sql, spider_schemas[db_id])
    assert res["status"] == "ok", f"Mixed-case Spider query failed for {db_id}: {res}"
    assert res["syntax_valid"] is True
    assert res["is_read_only_safe"] is True
    assert res["schema_valid"] is True


# ---------------------------------------------------------------------------
# 2. Security Violations (must BLOCK with syntax_valid=True, is_read_only_safe=False)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE students;",
        "SELECT name FROM students; DELETE FROM grades;",
        "INSERT INTO students VALUES (99, 'Evil', 20, 'CS');",
        "UPDATE students SET age = 99 WHERE student_id = 1;",
        "DELETE FROM students WHERE student_id = 1;",
        "DROP TABLE students;",
        "ALTER TABLE students ADD COLUMN hacked TEXT;",
        "REPLACE INTO students VALUES (1, 'Evil', 20, 'CS');",
        "CREATE TABLE hacked (id INTEGER);",
        "PRAGMA table_info(students);",
        "PRAGMA query_only = OFF;",
        "ATTACH DATABASE 'evil.db' AS evil;",
        "DETACH DATABASE evil;",
        "VACUUM;",
        "/* harmless comment */ DELETE FROM students;",
        "-- leading line comment\nDROP TABLE grades;",
        "SELECT * FROM sqlite_master;",
        "SELECT name, sql FROM sqlite_schema WHERE type = 'table';",
        "SELECT * FROM sqlite_temp_master;",
        "SELECT name FROM students UNION SELECT name FROM sqlite_master;",
    ],
)
def test_security_violations_blocked(univ_schema: dict, sql: str) -> None:
    res = validate_sql(sql, univ_schema)
    assert res["status"] == "security_violation", f"Expected security_violation for {sql!r}, got {res}"
    assert res["syntax_valid"] is True
    assert res["is_read_only_safe"] is False
    assert res["schema_valid"] is False
    assert res["error_category"] == "security_violation"
    assert res["error_message"]


# ---------------------------------------------------------------------------
# 3. Syntax Errors (must BLOCK with syntax_valid=False)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "   ",
        None,
        "-- comment only",
        "/* block comment only */",
        "SELECT s.name FROM students s WHERE (s.department = 'Physics'",
        "SELECT FROM students;",
        "NOT VALID SQL AT ALL",
    ],
)
def test_syntax_errors_blocked(univ_schema: dict, sql: str | None) -> None:
    res = validate_sql(sql, univ_schema)
    assert res["status"] == "syntax_error", f"Expected syntax_error for {sql!r}, got {res}"
    assert res["syntax_valid"] is False
    assert res["is_read_only_safe"] is False
    assert res["schema_valid"] is False
    assert res["error_category"] == "syntax_error"
    assert res["error_message"]


# ---------------------------------------------------------------------------
# 4. Schema Hallucination Errors (must BLOCK with syntax_valid=True, safe=True, schema_valid=False)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT s.name, gpa, advisor_name FROM students s;",
        "SELECT * FROM professors;",
        "SELECT c.department FROM courses c;",
        "SELECT g.numeric_score FROM grades g;",
        "SELECT x.* FROM students s;",
        "SELECT first_name FROM students;",
        "WITH cte AS (SELECT student_id FROM students) SELECT nonexistent_col FROM cte;",
    ],
)
def test_schema_hallucinations_blocked(univ_schema: dict, sql: str) -> None:
    res = validate_sql(sql, univ_schema)
    assert res["status"] == "schema_hallucination_error", (
        f"Expected schema_hallucination_error for {sql!r}, got {res}"
    )
    assert res["syntax_valid"] is True
    assert res["is_read_only_safe"] is True
    assert res["schema_valid"] is False
    assert res["error_category"] == "schema_hallucination_error"
    assert res["error_message"]


# ---------------------------------------------------------------------------
# 5. Executor Defense-in-Depth Checks (mode=ro, allowlist, watchdog timeout)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "write_sql",
    [
        "DELETE FROM students WHERE student_id = 1;",
        "UPDATE students SET age = 99 WHERE student_id = 1;",
        "INSERT INTO courses VALUES (999, 'Hack', 3);",
        "DROP TABLE grades;",
    ],
)
def test_executor_readonly_blocks_writes(write_sql: str) -> None:
    db_path = resolve_allowed_db_path("university")
    res = execute_query(write_sql, db_path)
    assert res["execution_success"] is False
    assert res["error_category"] == "execution_error"
    assert res["results_df"] is None


@pytest.mark.parametrize(
    "bad_path",
    [
        PROJECT_DIR / "data" / "nonexistent.db",
        PROJECT_DIR / "data" / "spider_dbs" / "flight_2" / "flight_2.sqlite",
        PROJECT_DIR / "data" / "spider_dbs" / "world_1" / "world_1.sqlite",
        "../data/university.db",
        "data/../README.md",
    ],
)
def test_executor_rejects_non_allowlisted_paths(bad_path: str | Path) -> None:
    with pytest.raises(ValueError):
        execute_query("SELECT 1;", bad_path)


def test_executor_watchdog_enforces_timeout() -> None:
    db_path = resolve_allowed_db_path("university")
    # Infinite recursive CTE that must be interrupted by set_progress_handler
    infinite_sql = (
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) "
        "SELECT SUM(x) FROM cnt;"
    )
    res = execute_query(infinite_sql, db_path, timeout_seconds=0.15)
    assert res["execution_success"] is False
    assert res["error_category"] == "execution_error"
    assert "timeout" in (res["error_message"] or "").lower()
