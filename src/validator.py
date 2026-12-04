"""
AST-Based SQL Security & Schema Validator (Member 3 — Stage 4).

Uses sqlglot (SQLite dialect) to perform three sequential validation checks
matching Contract B and Section 6.5 status/flag semantics:
  1. Syntax parsing                      -> syntax_error
  2. Single-statement read-only whitelist
     & SQLite catalog block              -> security_violation
  3. Schema verification via
     sqlglot.optimizer.qualify (lowercased
     identifiers, exp.Star() whitelist,
     CTE & SELECT-alias registration)    -> schema_hallucination_error
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify

# Allowed read-only top-level AST statement types (WITH...SELECT parses as Select/SetOp)
ALLOWED_ROOT_TYPES: Tuple[type, ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

# Explicitly disallowed AST statement types (write/DDL/admin)
BLOCKED_STATEMENT_TYPES: Tuple[type, ...] = tuple(
    t
    for t in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Alter", None),
        getattr(exp, "Create", None),
        getattr(exp, "Pragma", None),
        getattr(exp, "Attach", None),
        getattr(exp, "Detach", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Merge", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Grant", None),
        getattr(exp, "Revoke", None),
    )
    if t is not None
)

# SQLite write/admin keywords that sqlglot may parse as exp.Command
BLOCKED_COMMAND_KEYWORDS: Set[str] = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "REPLACE",
    "CREATE",
    "PRAGMA",
    "ATTACH",
    "DETACH",
    "VACUUM",
    "REINDEX",
    "ANALYZE",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "RELEASE",
}

# SQLite system catalog tables blocked for read-only security
BLOCKED_CATALOG_TABLES: Set[str] = {
    "sqlite_master",
    "sqlite_schema",
    "sqlite_temp_master",
    "sqlite_temp_schema",
}


def _normalize_schema(schema_metadata: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """
    Normalizes schema metadata into {table_lower: {col_lower: ""}} for sqlglot.

    Supports both:
    - src/schema_loader.py metadata dict: {"tables": [...], "columns": {tbl: [cols]}}
    - Direct schema mapping: {tbl: [cols]} or {tbl: {col: type}}
    """
    raw_cols: Dict[str, Any]
    if "columns" in schema_metadata and isinstance(schema_metadata["columns"], dict):
        raw_cols = schema_metadata["columns"]
    else:
        raw_cols = schema_metadata

    normalized: Dict[str, Dict[str, str]] = {}
    for table_name, cols in raw_cols.items():
        t_lower = str(table_name).lower()
        if isinstance(cols, dict):
            normalized[t_lower] = {str(c).lower(): str(t) for c, t in cols.items()}
        elif isinstance(cols, (list, tuple, set)):
            normalized[t_lower] = {str(c).lower(): "" for c in cols}
        else:
            normalized[t_lower] = {}
    return normalized


def _lowercase_ast_identifiers(node: exp.Expression) -> exp.Expression:
    """Returns a copy of the AST with all table, column, CTE, and alias identifiers lowercased."""
    cloned = node.copy()

    for ident in cloned.find_all(exp.Identifier):
        if isinstance(ident.this, str):
            ident.set("this", ident.this.lower())

    return cloned


def _collect_select_aliases(ast: exp.Expression) -> Set[str]:
    """Collects all lowercased SELECT projection aliases (for GROUP BY/HAVING/ORDER BY)."""
    aliases: Set[str] = set()
    for select in ast.find_all(exp.Select):
        for proj in select.expressions:
            if isinstance(proj, exp.Alias) and proj.alias:
                aliases.add(proj.alias.lower())
    return aliases


def _collect_cte_names(ast: exp.Expression) -> Set[str]:
    """Collects all lowercased CTE names declared in WITH clauses."""
    return {
        cte.alias_or_name.lower()
        for cte in ast.find_all(exp.CTE)
        if cte.alias_or_name
    }


def _is_blocked_command(stmt: exp.Expression) -> bool:
    if isinstance(stmt, exp.Command):
        cmd_name = str(stmt.this or "").strip().upper()
        return cmd_name in BLOCKED_COMMAND_KEYWORDS
    return False


def _is_recognized_statement(stmt: exp.Expression) -> bool:
    return (
        isinstance(stmt, ALLOWED_ROOT_TYPES)
        or isinstance(stmt, BLOCKED_STATEMENT_TYPES)
        or _is_blocked_command(stmt)
    )


def _check_security_and_catalogs(statements: List[exp.Expression]) -> Optional[str]:
    """Checks single-statement rule, read-only root whitelist, and blocked SQLite catalogs."""
    if len(statements) > 1:
        return (
            f"Multi-statement SQL is disallowed ({len(statements)} statements detected); "
            "only a single read-only SELECT statement is permitted."
        )

    stmt = statements[0]

    # Top-level must be SELECT / WITH...SELECT / UNION / INTERSECT / EXCEPT
    if not isinstance(stmt, ALLOWED_ROOT_TYPES):
        stmt_type = (
            str(stmt.this).upper()
            if isinstance(stmt, exp.Command) and stmt.this
            else type(stmt).__name__.upper()
        )
        return (
            f"Disallowed statement type '{stmt_type}': "
            "only read-only SELECT, CTE (WITH ... SELECT), or set operations are permitted."
        )

    # Walk full AST to catch nested disallowed operations
    for node in stmt.walk():
        if isinstance(node, BLOCKED_STATEMENT_TYPES) or _is_blocked_command(node):
            node_type = (
                str(node.this).upper()
                if isinstance(node, exp.Command) and node.this
                else type(node).__name__.upper()
            )
            return f"Disallowed nested SQL operation '{node_type}' detected."

    # Block SQLite internal system catalog tables
    for tbl in stmt.find_all(exp.Table):
        t_name = (tbl.name or "").lower()
        t_db = (tbl.db or "").lower()
        if t_name in BLOCKED_CATALOG_TABLES or t_db in BLOCKED_CATALOG_TABLES:
            return (
                f"Access to SQLite system catalog '{tbl.name or tbl.db}' is forbidden."
            )

    return None


def _manual_schema_fallback_check(
    ast_lower: exp.Expression,
    schema_dict: Dict[str, Dict[str, str]],
) -> Optional[str]:
    """
    Verifies every table and column reference when qualify() raises on an alias edge case
    (e.g., SELECT alias used in HAVING/GROUP BY/ORDER BY in SQLite).
    """
    cte_names = _collect_cte_names(ast_lower)
    select_aliases = _collect_select_aliases(ast_lower)

    # Collect derived subquery aliases and their output column aliases
    derived_aliases: Set[str] = set()
    for subq in ast_lower.find_all(exp.Subquery):
        if subq.alias:
            derived_aliases.add(subq.alias.lower())

    alias_to_table: Dict[str, str] = {}
    referenced_tables: Set[str] = set()

    for tbl in ast_lower.find_all(exp.Table):
        tname = (tbl.name or "").lower()
        if not tname or tname in cte_names:
            continue
        if tname not in schema_dict:
            return f"Unknown table referenced: '{tname}'."
        referenced_tables.add(tname)
        alias_to_table[tname] = tname
        if tbl.alias:
            alias_to_table[tbl.alias.lower()] = tname

    all_referenced_cols: Set[str] = set()
    for t in referenced_tables:
        all_referenced_cols.update(schema_dict[t].keys())

    for col in ast_lower.find_all(exp.Column):
        # Whitelist exp.Star() (SELECT *, table.*, COUNT(*))
        if isinstance(col.this, exp.Star):
            if col.table:
                t_ref = col.table.lower()
                if (
                    t_ref not in alias_to_table
                    and t_ref not in cte_names
                    and t_ref not in derived_aliases
                ):
                    return f"Unknown table/alias '{col.table}' in '{col.table}.*'."
            continue

        cname = (col.name or "").lower()
        if not cname:
            continue

        if col.table:
            t_ref = col.table.lower()
            if t_ref in cte_names or t_ref in derived_aliases:
                continue
            real_table = alias_to_table.get(t_ref)
            if real_table is None:
                return f"Unknown table or alias '{col.table}' for column '{cname}'."
            if cname not in schema_dict[real_table]:
                return (
                    f"Unknown column '{cname}' referenced in table '{real_table}' "
                    f"(alias '{col.table}')."
                )
        else:
            if cname not in all_referenced_cols and cname not in select_aliases:
                return f"Unknown column '{cname}' not found in referenced tables."

    return None


def _check_schema(
    stmt: exp.Expression,
    schema_metadata: Dict[str, Any],
) -> Optional[str]:
    """
    Validates that all AST tables and columns resolve against the target schema
    using sqlglot.optimizer.qualify with lowercase identifiers, exp.Star() whitelisting,
    and CTE / SELECT-alias handling.
    """
    schema_dict = _normalize_schema(schema_metadata)
    ast_lower = _lowercase_ast_identifiers(stmt)
    cte_names = _collect_cte_names(ast_lower)

    # 1. Explicit base-table existence check (qualify does not fail on SELECT * FROM unknown_table)
    for tbl in ast_lower.find_all(exp.Table):
        tname = (tbl.name or "").lower()
        if not tname or tname in cte_names:
            continue
        if tname not in schema_dict:
            return f"Unknown table referenced: '{tname}'."

    # 2. Check table-qualified Star (e.g. unknown_alias.*)
    alias_to_table: Dict[str, str] = {}
    for tbl in ast_lower.find_all(exp.Table):
        tname = (tbl.name or "").lower()
        if tname in schema_dict:
            alias_to_table[tname] = tname
            if tbl.alias:
                alias_to_table[tbl.alias.lower()] = tname
    derived_aliases = {
        sq.alias.lower() for sq in ast_lower.find_all(exp.Subquery) if sq.alias
    }
    for col in ast_lower.find_all(exp.Column):
        if isinstance(col.this, exp.Star) and col.table:
            t_ref = col.table.lower()
            if (
                t_ref not in alias_to_table
                and t_ref not in cte_names
                and t_ref not in derived_aliases
            ):
                return f"Unknown table or alias '{col.table}' in '{col.table}.*'."

    # 3. Qualify columns & tables via sqlglot.optimizer.qualify
    try:
        qualified = qualify(
            ast_lower.copy(),
            schema=schema_dict,
            dialect="sqlite",
            validate_qualify_columns=True,
            identify=False,
        )
    except OptimizeError as exc:
        # Handle SQLite-legal SELECT alias usage in HAVING/GROUP BY/ORDER BY
        fallback_err = _manual_schema_fallback_check(ast_lower, schema_dict)
        if fallback_err is None:
            return None
        return f"Schema validation error: {fallback_err} ({exc})"
    except Exception as exc:
        fallback_err = _manual_schema_fallback_check(ast_lower, schema_dict)
        if fallback_err is None:
            return None
        return f"Schema validation error: {fallback_err} ({exc})"

    # 4. Double-check every qualified column against base schema (skipping CTEs/subqueries/Stars)
    q_cte_names = _collect_cte_names(qualified)
    q_derived = {
        sq.alias.lower() for sq in qualified.find_all(exp.Subquery) if sq.alias
    }
    q_alias_to_table: Dict[str, str] = {}
    for tbl in qualified.find_all(exp.Table):
        tname = (tbl.name or "").lower()
        if tname in schema_dict:
            q_alias_to_table[tname] = tname
            if tbl.alias:
                q_alias_to_table[tbl.alias.lower()] = tname

    q_select_aliases = _collect_select_aliases(qualified)
    for col in qualified.find_all(exp.Column):
        if isinstance(col.this, exp.Star):
            continue
        cname = (col.name or "").lower()
        if not cname:
            continue
        if col.table:
            t_ref = col.table.lower()
            if t_ref in q_cte_names or t_ref in q_derived:
                continue
            real_table = q_alias_to_table.get(t_ref)
            if real_table is not None and cname not in schema_dict[real_table]:
                return f"Unknown column '{cname}' referenced in table '{real_table}'."
        elif cname not in q_select_aliases:
            return f"Unresolved column '{cname}'."

    return None


def validate_sql(
    sql: Optional[str],
    schema_metadata: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Validates a SQL string against syntax, read-only security, and target DB schema.

    Args:
        sql: Candidate SQL query string.
        schema_metadata: Schema dictionary from src/schema_loader.extract_schema_metadata()
                         or a {table: [columns]} mapping.

    Returns:
        Dict with keys:
            - status: "ok" | "syntax_error" | "security_violation" | "schema_hallucination_error"
            - syntax_valid: bool
            - is_read_only_safe: bool
            - schema_valid: bool
            - error_category: str | None
            - error_message: str | None
            - normalized_sql: str | None
    """
    if not isinstance(sql, str) or not sql.strip():
        return {
            "status": "syntax_error",
            "syntax_valid": False,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "syntax_error",
            "error_message": "SQL query is empty or missing.",
            "normalized_sql": None,
        }

    # Stage 1: Parse under SQLite dialect
    try:
        parsed = sqlglot.parse(sql, read="sqlite")
    except ParseError as exc:
        return {
            "status": "syntax_error",
            "syntax_valid": False,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "syntax_error",
            "error_message": f"SQLite parse error: {exc}",
            "normalized_sql": None,
        }
    except Exception as exc:
        return {
            "status": "syntax_error",
            "syntax_valid": False,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "syntax_error",
            "error_message": f"SQLite parse error: {exc}",
            "normalized_sql": None,
        }

    statements = [s for s in parsed if s is not None]
    if not statements:
        return {
            "status": "syntax_error",
            "syntax_valid": False,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "syntax_error",
            "error_message": "SQL query contains no executable statements.",
            "normalized_sql": None,
        }

    # Reject unrecognized non-statement expressions (e.g., bare gibberish text)
    if not any(_is_recognized_statement(s) for s in statements):
        return {
            "status": "syntax_error",
            "syntax_valid": False,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "syntax_error",
            "error_message": f"SQLite parse error: unrecognized statement '{statements[0].sql('sqlite')}'.",
            "normalized_sql": None,
        }

    # Catch degenerate SQLite clauses that sqlglot parses leniently (empty SELECT / GROUP BY / ORDER BY / LIMIT)
    for s in statements:
        for sel in s.find_all(exp.Select):
            if not sel.expressions:
                return {
                    "status": "syntax_error",
                    "syntax_valid": False,
                    "is_read_only_safe": False,
                    "schema_valid": False,
                    "error_category": "syntax_error",
                    "error_message": "SQLite parse error: SELECT clause is missing expressions.",
                    "normalized_sql": None,
                }
        for grp in s.find_all(exp.Group):
            if not grp.expressions:
                return {
                    "status": "syntax_error",
                    "syntax_valid": False,
                    "is_read_only_safe": False,
                    "schema_valid": False,
                    "error_category": "syntax_error",
                    "error_message": "SQLite parse error: GROUP BY clause is missing expressions.",
                    "normalized_sql": None,
                }
        for order in s.find_all(exp.Order):
            if not order.expressions:
                return {
                    "status": "syntax_error",
                    "syntax_valid": False,
                    "is_read_only_safe": False,
                    "schema_valid": False,
                    "error_category": "syntax_error",
                    "error_message": "SQLite parse error: ORDER BY clause is missing expressions.",
                    "normalized_sql": None,
                }
        for lim in s.find_all(exp.Limit):
            if lim.expression is None:
                return {
                    "status": "syntax_error",
                    "syntax_valid": False,
                    "is_read_only_safe": False,
                    "schema_valid": False,
                    "error_category": "syntax_error",
                    "error_message": "SQLite parse error: LIMIT clause is missing expression.",
                    "normalized_sql": None,
                }

    # Stage 2: Security & read-only whitelist
    security_err = _check_security_and_catalogs(statements)
    if security_err is not None:
        return {
            "status": "security_violation",
            "syntax_valid": True,
            "is_read_only_safe": False,
            "schema_valid": False,
            "error_category": "security_violation",
            "error_message": security_err,
            "normalized_sql": None,
        }

    # Stage 3: Schema compliance via sqlglot.optimizer.qualify
    stmt = statements[0]
    schema_err = _check_schema(stmt, schema_metadata)
    if schema_err is not None:
        return {
            "status": "schema_hallucination_error",
            "syntax_valid": True,
            "is_read_only_safe": True,
            "schema_valid": False,
            "error_category": "schema_hallucination_error",
            "error_message": schema_err,
            "normalized_sql": None,
        }

    return {
        "status": "ok",
        "syntax_valid": True,
        "is_read_only_safe": True,
        "schema_valid": True,
        "error_category": None,
        "error_message": None,
        "normalized_sql": sql.strip().rstrip(";") + ";",
    }
