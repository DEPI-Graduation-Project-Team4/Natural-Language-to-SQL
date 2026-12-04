"""
Defense-in-depth read-only SQLite executor (Member 3 — Stage 4).

Enforces:
- Strict db_path allowlist from config/experiment_config.yaml (no path traversal)
- Read-only SQLite URI mode (file:<abs_path>?mode=ro, uri=True)
- PRAGMA query_only = ON
- Execution timeout watchdog via set_progress_handler (default 3.0s)
- Row cap via fetchmany (default 1,000 rows)

Note: Does not call the LLM explainer and does not time validation_exec_latency_ms
(src/pipeline.py times validator + executor together).
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd
import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config" / "experiment_config.yaml"
PROGRESS_HANDLER_STEP_INTERVAL = 1000


def load_experiment_config(config_path: str | Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Loads config/experiment_config.yaml."""
    path = Path(config_path)
    if not path.is_absolute():
        path = (PROJECT_DIR / path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Experiment config not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML config structure in {path}")
    return data


def get_allowed_db_map(config_path: str | Path = DEFAULT_CONFIG_PATH) -> Dict[str, Path]:
    """Returns {db_id: resolved_absolute_path} for all allowlisted databases."""
    cfg = load_experiment_config(config_path)
    databases = cfg.get("databases")
    if not isinstance(databases, dict) or not databases:
        raise ValueError("No allowlisted databases configured in experiment_config.yaml")

    allowed: Dict[str, Path] = {}
    for db_id, rel_path in databases.items():
        p = Path(rel_path)
        if not p.is_absolute():
            p = (PROJECT_DIR / p).resolve()
        else:
            p = p.resolve()
        allowed[str(db_id)] = p
    return allowed


def resolve_allowed_db_path(
    db_id: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> Path:
    """Resolves db_id strictly against the experiment_config.yaml allowlist."""
    if not isinstance(db_id, str) or not db_id.strip():
        raise ValueError("db_id must be a non-empty string.")
    if "/" in db_id or "\\" in db_id or ".." in db_id:
        raise ValueError(f"Disallowed db_id (path traversal rejected): {db_id!r}")

    allowed = get_allowed_db_map(config_path)
    if db_id not in allowed:
        raise ValueError(
            f"Unknown or disallowed db_id {db_id!r}. Allowed: {sorted(allowed.keys())}"
        )
    return allowed[db_id]


def is_allowed_db_path(
    db_path: str | Path,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> bool:
    """Checks whether db_path resolves strictly to an allowlisted database file."""
    try:
        candidate = Path(db_path)
        if not candidate.is_absolute():
            candidate = (PROJECT_DIR / candidate).resolve()
        else:
            candidate = candidate.resolve()
    except Exception:
        return False

    allowed_paths = set(get_allowed_db_map(config_path).values())
    return candidate in allowed_paths


def execute_query(
    sql: str,
    db_path: str | Path,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    timeout_seconds: Optional[float] = None,
    max_rows: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Executes a validated read-only SQL query against an allowlisted SQLite database.

    Raises:
        ValueError: If db_path is not in the experiment_config.yaml allowlist.

    Returns:
        Dict with keys:
            - execution_success (bool)
            - results_df (pd.DataFrame | None)
            - error_category ("execution_error" | None)
            - error_message (str | None)
            - row_count (int)
            - truncated (bool)
    """
    if not is_allowed_db_path(db_path, config_path=config_path):
        raise ValueError(
            f"Disallowed database path {str(db_path)!r}: must match experiment_config.yaml allowlist."
        )

    cfg = load_experiment_config(config_path)
    exec_cfg = cfg.get("execution", {})
    eff_timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(exec_cfg.get("sqlite_timeout_seconds", 3.0))
    )
    eff_max_rows = (
        int(max_rows)
        if max_rows is not None
        else int(exec_cfg.get("max_rows", 1000))
    )

    resolved = Path(db_path)
    if not resolved.is_absolute():
        resolved = (PROJECT_DIR / resolved).resolve()
    else:
        resolved = resolved.resolve()

    if not resolved.exists():
        return {
            "execution_success": False,
            "results_df": None,
            "error_category": "execution_error",
            "error_message": f"Database file does not exist: {resolved}",
            "row_count": 0,
            "truncated": False,
        }

    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    timed_out = False

    try:
        conn = sqlite3.connect(uri, uri=True, timeout=eff_timeout)
        conn.execute("PRAGMA query_only = ON;")

        start_time = time.perf_counter()

        def _watchdog() -> int:
            nonlocal timed_out
            if (time.perf_counter() - start_time) > eff_timeout:
                timed_out = True
                return 1
            return 0

        conn.set_progress_handler(_watchdog, PROGRESS_HANDLER_STEP_INTERVAL)

        cursor = conn.cursor()
        cursor.execute(sql)

        col_names = [desc[0] for desc in cursor.description] if cursor.description else []
        # Fetch max_rows + 1 to detect whether truncation occurred
        rows = cursor.fetchmany(eff_max_rows + 1)
        truncated = len(rows) > eff_max_rows
        if truncated:
            rows = rows[:eff_max_rows]

        df = pd.DataFrame(rows, columns=col_names)
        return {
            "execution_success": True,
            "results_df": df,
            "error_category": None,
            "error_message": None,
            "row_count": len(df),
            "truncated": truncated,
        }
    except sqlite3.OperationalError as exc:
        if timed_out or "interrupted" in str(exc).lower():
            msg = f"SQLite execution timeout: query exceeded {eff_timeout:.1f}s limit."
        else:
            msg = f"SQLite execution error: {exc}"
        return {
            "execution_success": False,
            "results_df": None,
            "error_category": "execution_error",
            "error_message": msg,
            "row_count": 0,
            "truncated": False,
        }
    except Exception as exc:
        return {
            "execution_success": False,
            "results_df": None,
            "error_category": "execution_error",
            "error_message": f"SQLite execution error: {exc}",
            "row_count": 0,
            "truncated": False,
        }
    finally:
        if conn is not None:
            try:
                conn.set_progress_handler(None, 0)
            except Exception:
                pass
            conn.close()
