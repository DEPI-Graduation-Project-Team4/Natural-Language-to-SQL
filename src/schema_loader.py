"""
Schema loader for extracting table definitions and sample data from SQLite.
Supports baseline (names only) and grounded (DDL, FKs, sample rows) modes.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict


def extract_schema_metadata(db_path: str | Path, mode: str = "grounded") -> Dict[str, Any]:
    """Extracts schema, columns, foreign keys, and sample rows from an SQLite database."""
    mode = mode.lower()
    path_obj = Path(db_path).resolve()

    # open SQLite database in read-only mode
    try:
        conn = sqlite3.connect(f"file:{path_obj.as_posix()}?mode=ro", uri=True)
    except Exception:
        conn = sqlite3.connect(str(path_obj))
        conn.execute("PRAGMA query_only = ON;")

    cursor = conn.cursor()

    metadata: Dict[str, Any] = {
        "db_path": str(db_path),
        "mode": mode,
        "tables": [],
        "columns": {},
        "foreign_keys": [],
        "sample_rows": {},
        "low_cardinality_values": {},
        "raw_ddl": {},
    }

    try:
        # get all user tables
        cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
        tables = cursor.fetchall()

        for table_name, create_sql in tables:
            t_clean = table_name.lower()
            metadata["tables"].append(t_clean)
            if create_sql:
                metadata["raw_ddl"][t_clean] = create_sql.strip()

            # get column names (lowercased)
            cursor.execute(f'PRAGMA table_info("{table_name}");')
            cols = [col[1].lower() for col in cursor.fetchall()]
            metadata["columns"][t_clean] = cols

            # Baseline mode only needs table and column names
            if mode == "baseline":
                continue

            # get foreign key relations
            cursor.execute(f'PRAGMA foreign_key_list("{table_name}");')
            for fk in cursor.fetchall():
                if fk[2] and fk[3] and fk[4]:
                    metadata["foreign_keys"].append({
                        "from_table": t_clean,
                        "from_column": str(fk[3]).lower(),
                        "to_table": str(fk[2]).lower(),
                        "to_column": str(fk[4]).lower(),
                    })

            # fetch 3 sample rows
            cursor.execute(f'SELECT * FROM "{table_name}" LIMIT 3;')
            raw_rows = cursor.fetchall()
            metadata["sample_rows"][t_clean] = [
                {cols[i]: val for i, val in enumerate(row)}
                for row in raw_rows
            ]

            # fetch distinct values for categorical columns (if count is small, e.g. <= 10)
            metadata["low_cardinality_values"][t_clean] = {}
            for col in cols:
                try:
                    cursor.execute(f'SELECT COUNT(DISTINCT "{col}") FROM "{table_name}" WHERE "{col}" IS NOT NULL;')
                    distinct_count = cursor.fetchone()[0]
                    if 1 <= distinct_count <= 10:
                        cursor.execute(f'SELECT DISTINCT "{col}" FROM "{table_name}" WHERE "{col}" IS NOT NULL LIMIT 10;')
                        metadata["low_cardinality_values"][t_clean][col] = [r[0] for r in cursor.fetchall()]
                except Exception:
                    pass

    finally:
        conn.close()

    return metadata


def format_schema_for_prompt(metadata: Dict[str, Any], mode: str = "grounded") -> str:
    """Formats schema metadata into text to be injected into the prompt."""
    mode = mode.lower()
    tables = metadata.get("tables", [])

    if mode == "baseline":
        lines = ["[Database Schema]"]
        for t in tables:
            cols = ", ".join(metadata["columns"].get(t, []))
            lines.append(f"Table {t}: ({cols})")
        return "\n".join(lines)

    # grounded modes include full DDL, FK links, and sample data
    lines = ["[Database DDL]"]
    for t in tables:
        ddl = metadata.get("raw_ddl", {}).get(t)
        if ddl:
            lines.append(ddl.rstrip(";") + ";")

    fks = metadata.get("foreign_keys", [])
    if fks:
        lines.append("\n[Foreign Keys]")
        for fk in fks:
            lines.append(f"{fk['from_table']}.{fk['from_column']} -> {fk['to_table']}.{fk['to_column']}")

    low_card = metadata.get("low_cardinality_values", {})
    card_items = [f"{t}.{c}: {vals}" for t, cols in low_card.items() for c, vals in cols.items()]
    if card_items:
        lines.append("\n[Categorical Values]")
        lines.extend(card_items)

    samples = metadata.get("sample_rows", {})
    if samples:
        lines.append("\n[Sample Rows]")
        for t in tables:
            rows = samples.get(t, [])
            if rows:
                lines.append(f"Table {t}:")
                for r in rows:
                    lines.append(f"  {r}")

    return "\n".join(lines)
