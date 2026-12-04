"""
Database seeding and independent raw-sqlite3 Gold SQL verification (--check-gold).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

PROJECT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_DIR / "data" / "university.db"
SCHEMA_PATH = PROJECT_DIR / "data" / "schema.sql"
CONFIG_PATH = PROJECT_DIR / "config" / "experiment_config.yaml"

REQUIRED_CONTRACT_A_KEYS = {
    "id",
    "db_id",
    "question",
    "gold_sql",
    "hardness",
    "sql_components",
    "is_ambiguous",
    "ambiguity_category",
    "expected_clarification_points",
}
VALID_HARDNESS = {"easy", "medium", "hard", "extra_hard"}
VALID_AMBIGUITY_CATEGORIES = {
    "underspecified_metric",
    "missing_column_or_table",
    "ambiguous_entity_reference",
    "temporal_or_scope_ambiguity",
}

DEFAULT_DB_MAP = {
    "university": "data/university.db",
    "concert_singer": "data/spider_dbs/concert_singer/concert_singer.sqlite",
    "pets_1": "data/spider_dbs/pets_1/pets_1.sqlite",
    "car_1": "data/spider_dbs/car_1/car_1.sqlite",
}

DATASET_FILES = [
    "data/few_shot_pool.json",
    "data/dev_set.json",
    "data/test_set.json",
    "data/spider_subset.json",
]


def seed_database(db_path: Path = DB_PATH, schema_path: Path = SCHEMA_PATH) -> None:
    """Recreates and deterministically seeds data/university.db."""
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")

    with open(schema_path, "r", encoding="utf-8") as file:
        conn.executescript(file.read())

    # Students data (35 rows; includes duplicate last names and zero-enrollment students)
    students = [
        (1, "Maya Hassan", 19, "Computer Science"),
        (2, "Omar Nasser", 21, "Engineering"),
        (3, "Lina Saleh", 20, "Biology"),
        (4, "Karim Farouk", 22, "Business"),
        (5, "Nour Hassan", 18, "Mathematics"),
        (6, "Youssef Adel", 23, "Physics"),
        (7, "Salma Ibrahim", 20, "English"),
        (8, "Adam Mahmoud", 19, "Computer Science"),
        (9, "Farah Nasser", 21, "Chemistry"),
        (10, "Ziad Mostafa", 24, "Engineering"),
        (11, "Jana Khalil", 18, "Biology"),
        (12, "Amir Saad", 22, "Economics"),
        (13, "Hana Fawzy", 20, "Mathematics"),
        (14, "Tarek Amin", 23, "History"),
        (15, "Mariam Hassan", 19, "Computer Science"),
        (16, "Ali Mansour", 21, "Physics"),
        (17, "Dina Samir", 20, "Business"),
        (18, "Seif Galal", 22, "Chemistry"),
        (19, "Rana Younis", 18, "English"),
        (20, "Fady Kamal", 24, "Engineering"),
        (21, "Leila Nasser", 19, "Biology"),
        (22, "Hassan Taha", 21, "Economics"),
        (23, "Mina George", 20, "Mathematics"),
        (24, "Yara Reda", 23, "History"),
        (25, "Bassem Lotfy", 22, "Computer Science"),
        (26, "Nada Ibrahim", 18, "Physics"),
        (27, "Ehab Shaker", 24, "Business"),
        (28, "Reem Ashraf", 20, "Chemistry"),
        (29, "Khaled Sameh", 21, "English"),
        (30, "Aya Medhat", 19, "Engineering"),
        (31, "Peter Nabil", 20, "Biology"),
        (32, "Mona Ezzat", 22, "Economics"),
        (33, "Sherif Wael", 18, "Mathematics"),
        (34, "Dalia Rami", 23, "History"),
        (35, "Hadi Emad", 21, "Computer Science"),
    ]

    # Courses data (35 rows)
    courses = [
        (1, "Introduction to Programming", 3),
        (2, "Data Structures", 4),
        (3, "General Biology", 3),
        (4, "Principles of Economics", 3),
        (5, "Calculus I", 4),
        (6, "Classical Mechanics", 4),
        (7, "Academic Writing", 2),
        (8, "Organic Chemistry", 4),
        (9, "Marketing Fundamentals", 3),
        (10, "World History", 3),
        (11, "Database Systems", 3),
        (12, "Electrical Circuits", 4),
        (13, "Genetics", 3),
        (14, "Business Statistics", 3),
        (15, "Linear Algebra", 3),
        (16, "Modern Physics", 4),
        (17, "Literature and Society", 3),
        (18, "Environmental Chemistry", 3),
        (19, "Financial Accounting", 3),
        (20, "Modern Middle East", 3),
        (21, "Web Development", 3),
        (22, "Microeconomics", 3),
        (23, "Probability", 3),
        (24, "Cell Biology", 3),
        (25, "Digital Logic", 4),
        (26, "Professional Communication", 2),
        (27, "Entrepreneurship", 3),
        (28, "Statistics for Science", 3),
        (29, "Ethics in Technology", 2),
        (30, "Research Methods", 3),
        (31, "Calculus II", 4),
        (32, "Thermodynamics", 4),
        (33, "Introduction to Psychology", 3),
        (34, "Public Speaking", 2),
        (35, "Project Management", 3),
    ]

    # Enrollments -> (student_id, course_id) -> 40 rows
    pairs = [
        (1, 1), (1, 2), (2, 1), (2, 11), (3, 3), (3, 13),
        (4, 4), (4, 19), (5, 5), (5, 15), (6, 6), (6, 16),
        (7, 7), (7, 17), (8, 1), (8, 21), (9, 8), (9, 18),
        (10, 12), (10, 25), (11, 3), (11, 24), (12, 22), (12, 14),
        (13, 5), (13, 23), (14, 10), (14, 20), (15, 2), (15, 29),
        (16, 6), (16, 32), (17, 9), (17, 27), (18, 8), (18, 28),
        (19, 7), (19, 26), (20, 12), (20, 35),
    ]

    enrollments = [
        (i, student, course, f"2026-{(i % 8) + 1:02d}-15")
        for i, (student, course) in enumerate(pairs, 1)
    ]

    # Grades (40 rows, including NULL grades)
    values = [88.5, 76.0, 91.5, 83.0, None, 72.5, 95.0, 68.0, 87.0, 79.5]
    grades = [(i, i, values[(i - 1) % len(values)]) for i in range(1, 41)]

    conn.executemany("INSERT INTO students VALUES (?, ?, ?, ?)", students)
    conn.executemany("INSERT INTO courses VALUES (?, ?, ?)", courses)
    conn.executemany("INSERT INTO enrollments VALUES (?, ?, ?, ?)", enrollments)
    conn.executemany("INSERT INTO grades VALUES (?, ?, ?)", grades)

    conn.commit()
    conn.close()
    print("Database created successfully!")


def _load_db_map() -> Dict[str, Path]:
    """Loads db_id -> absolute db_path mapping from config/experiment_config.yaml."""
    raw_map = dict(DEFAULT_DB_MAP)
    if CONFIG_PATH.exists():
        try:
            import yaml

            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            if isinstance(cfg.get("databases"), dict):
                raw_map = cfg["databases"]
        except Exception:
            pass
    return {db_id: (PROJECT_DIR / rel_path).resolve() for db_id, rel_path in raw_map.items()}


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _get_schema_via_pragma(conn: sqlite3.Connection) -> Dict[str, Set[str]]:
    """Extracts lowercased {table_name: {col_name, ...}} using raw sqlite3 PRAGMA table_info."""
    schema: Dict[str, Set[str]] = {}
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
        ).fetchall()
    ]
    for table in tables:
        cols = {
            row[1].lower()
            for row in conn.execute(f'PRAGMA table_info("{table}");').fetchall()
        }
        schema[table.lower()] = cols
    return schema


def _normalize_sql_template(sql: str) -> str:
    """Normalizes SQL text for cross-split duplicate detection."""
    s = sql.strip().rstrip(";").lower()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\bas\s+[a-z_][a-z0-9_]*", "", s)
    return s


def _verify_schema_identifiers(sql: str, schema: Dict[str, Set[str]]) -> List[str]:
    """Checks that referenced tables and columns exist in the DB schema (PRAGMA table_info)."""
    issues: List[str] = []
    try:
        import sqlglot
        from sqlglot import exp

        ast = sqlglot.parse_one(sql, read="sqlite")
        # Collect CTE names and SELECT aliases
        cte_names = {cte.alias_or_name.lower() for cte in ast.find_all(exp.CTE)}
        select_aliases = {
            alias.alias.lower()
            for alias in ast.find_all(exp.Alias)
            if alias.alias
        }
        # Map table aliases -> real table names
        alias_to_table: Dict[str, str] = {}
        referenced_tables: Set[str] = set()
        for tbl in ast.find_all(exp.Table):
            tname = tbl.name.lower()
            if not tname or tname in cte_names:
                continue
            if tname not in schema:
                issues.append(f"Unknown table '{tbl.name}'")
                continue
            referenced_tables.add(tname)
            alias_to_table[tname] = tname
            if tbl.alias:
                alias_to_table[tbl.alias.lower()] = tname

        all_referenced_cols: Set[str] = set()
        for t in referenced_tables:
            all_referenced_cols.update(schema[t])

        for col in ast.find_all(exp.Column):
            cname = col.name.lower()
            if not cname or cname == "*":
                continue
            if col.table:
                t_ref = col.table.lower()
                if t_ref in cte_names:
                    continue
                real_table = alias_to_table.get(t_ref)
                if real_table is None:
                    issues.append(f"Unknown table/alias '{col.table}' for column '{col.name}'")
                elif cname not in schema[real_table]:
                    issues.append(f"Unknown column '{col.table}.{col.name}' (table '{real_table}')")
            else:
                if cname not in all_referenced_cols and cname not in select_aliases:
                    issues.append(f"Unknown unqualified column '{col.name}'")
    except ImportError:
        # Fallback if sqlglot is unavailable: raw sqlite3 execution still verifies identifiers
        pass
    except Exception as exc:
        issues.append(f"SQL parse error: {exc}")
    return issues


def check_gold() -> bool:
    """Independently validates all Gold SQL benchmarks with raw sqlite3."""
    db_map = _load_db_map()
    errors: List[str] = []

    conns: Dict[str, sqlite3.Connection] = {}
    schemas: Dict[str, Dict[str, Set[str]]] = {}

    try:
        for db_id, db_path in db_map.items():
            if not db_path.exists():
                errors.append(f"Configured database missing: {db_id} -> {db_path}")
                continue
            conn = _open_readonly(db_path)
            conns[db_id] = conn
            schemas[db_id] = _get_schema_via_pragma(conn)

        seen_outputs_by_db: Dict[str, Dict[Tuple[Tuple[Any, ...], ...], str]] = {}
        seen_sql_templates: Dict[Tuple[str, str], str] = {}
        seen_ids: Set[str] = set()

        for rel_file in DATASET_FILES:
            fpath = PROJECT_DIR / rel_file
            if not fpath.exists():
                errors.append(f"Missing dataset file: {rel_file}")
                continue

            items = json.loads(fpath.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                errors.append(f"{rel_file}: root JSON must be a list")
                continue

            answerable_ok = 0
            ambiguous_ok = 0

            for idx, item in enumerate(items):
                item_id = str(item.get("id", f"{rel_file}[{idx}]"))
                label = f"{rel_file}:{item_id}"

                if item_id in seen_ids:
                    errors.append(f"{label}: duplicate item id")
                seen_ids.add(item_id)

                # Contract A key checks
                if "db_path" in item:
                    errors.append(f"{label}: 'db_path' must be omitted from Contract A")
                missing_keys = REQUIRED_CONTRACT_A_KEYS - set(item.keys())
                if missing_keys:
                    errors.append(f"{label}: missing Contract A keys {sorted(missing_keys)}")
                    continue

                db_id = item["db_id"]
                if db_id not in conns:
                    errors.append(f"{label}: db_id '{db_id}' is not in experiment_config.yaml allowlist")
                    continue

                is_amb = item["is_ambiguous"]
                if is_amb:
                    if item["gold_sql"] is not None:
                        errors.append(f"{label}: ambiguous item must have gold_sql=null")
                    if item["hardness"] is not None:
                        errors.append(f"{label}: ambiguous item must have hardness=null")
                    if item["ambiguity_category"] not in VALID_AMBIGUITY_CATEGORIES:
                        errors.append(f"{label}: invalid ambiguity_category '{item['ambiguity_category']}'")
                    if not item["expected_clarification_points"]:
                        errors.append(f"{label}: ambiguous item must have non-empty expected_clarification_points")
                    ambiguous_ok += 1
                    continue

                # Answerable checks
                if item["hardness"] not in VALID_HARDNESS:
                    errors.append(f"{label}: invalid hardness '{item['hardness']}'")

                gold_sql = item["gold_sql"]
                if not isinstance(gold_sql, str) or not gold_sql.strip():
                    errors.append(f"{label}: answerable item missing gold_sql")
                    continue

                # Schema identifier check against PRAGMA table_info
                for issue in _verify_schema_identifiers(gold_sql, schemas[db_id]):
                    errors.append(f"{label}: {issue}")

                # Execute via raw sqlite3
                try:
                    rows = conns[db_id].execute(gold_sql).fetchall()
                except Exception as exc:
                    errors.append(f"{label}: SQLite execution error: {exc}")
                    continue

                if len(rows) < 1:
                    errors.append(f"{label}: Gold SQL returned 0 rows")
                    continue

                # Distinct outputs per db_id
                out_key = tuple(tuple(r) for r in rows)
                db_outputs = seen_outputs_by_db.setdefault(db_id, {})
                if out_key in db_outputs:
                    errors.append(
                        f"{label}: Gold SQL output duplicates {db_outputs[out_key]} ({len(rows)} rows)"
                    )
                else:
                    db_outputs[out_key] = label

                # Cross-split duplicate SQL template check
                tmpl_key = (db_id, _normalize_sql_template(gold_sql))
                if tmpl_key in seen_sql_templates:
                    errors.append(
                        f"{label}: normalized Gold SQL duplicates {seen_sql_templates[tmpl_key]}"
                    )
                else:
                    seen_sql_templates[tmpl_key] = label

                answerable_ok += 1

            print(
                f"[OK] {rel_file}: {len(items)} items "
                f"({answerable_ok} answerable verified, {ambiguous_ok} ambiguous verified)"
            )
    finally:
        for conn in conns.values():
            conn.close()

    if errors:
        print(f"\n--check-gold FAILED with {len(errors)} error(s):")
        for err in errors:
            print(f"  - {err}")
        return False

    print("\n--check-gold PASSED: all datasets valid, non-empty, schema-verified, and distinct.")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed data/university.db or verify all Gold SQL datasets (--check-gold)."
    )
    parser.add_argument(
        "--check-gold",
        action="store_true",
        help="Run raw sqlite3 verification across all benchmark JSON datasets.",
    )
    args = parser.parse_args()

    if args.check_gold:
        return 0 if check_gold() else 1

    seed_database()
    return 0


if __name__ == "__main__":
    sys.exit(main())
