"""Stage 5 evaluation and error analysis (Member 4).

Layers, in file order:
    Loader     read the config, question sets and database schemas
    Runner     call pipeline.run(), checkpoint and resume
    Scorer     judge each saved response
    Aggregator group verdicts and compute metrics
    Analyzer   assign a main cause to each failure
    Reporter   write the files under reports/

Running and scoring are separate: --score-only rescores saved responses
without calling the model again.

    python -m src.evaluate --split dev
    python -m src.evaluate --split final
    python -m src.evaluate --split final --score-only
"""
import argparse
import csv
import hashlib
import importlib
import inspect
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

MODES = ["baseline", "grounded_schema", "grounded"]
STATUSES = {"ok", "ambiguous", "syntax_error", "security_violation",
            "schema_hallucination_error", "execution_error"}
SUITE_A_FIELDS = {
    "syntax_validity": "syntax_valid",
    "schema_compliance": "schema_valid",
    "execution_success": "execution_success",
    "exact_match": "exact_match",
    "em": "em",
    "ex": "ex",
}
LATENCY_FIELDS = ["sql_gen_latency_ms", "validation_exec_latency_ms",
                  "explanation_latency_ms", "total_latency_ms"]
HARDNESS_ORDER = ["easy", "medium", "hard", "extra hard"]
CATEGORIES = ["syntax", "security", "schema_hallucination", "execution_error",
              "join_path", "aggregation_grouping", "subquery_setop",
              "filtering_sorting", "projection_mismatch", "other_semantic",
              "ambiguity_failure",
              "false_abstention"]
NULL = "__NULL__"
DECIMALS = 6
IN_DOMAIN = "university"
MAX_CONSECUTIVE_CRASHES = 10


class EvaluationError(Exception):
    """A problem with inputs or setup that must be fixed before continuing."""


# ===========================================================================
# Loader
# ===========================================================================

def load_config(path):
    path = Path(path)
    if not path.is_file():
        raise EvaluationError(f"Config file not found: {path}")
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    # The model ID sits under llm.model_id in the team config.
    config["model_id"] = config.get("model_id") or (config.get("llm") or {}).get("model_id")
    missing = [k for k in ("model_id", "seed", "datasets") if not config.get(k)]
    if missing:
        raise EvaluationError(f"Config {path} is missing: {', '.join(missing)}")
    config.setdefault("modes", list(MODES))
    config["row_cap"] = (config.get("row_cap")
                         or (config.get("execution") or {}).get("max_rows") or 1000)
    unknown = set(config["modes"]) - set(MODES)
    if unknown:
        raise EvaluationError(f"Unknown modes in config: {sorted(unknown)}")
    return config


def load_dataset(path):
    """Read a question set and check it against Contract A."""
    path = Path(path)
    if not path.is_file():
        raise EvaluationError(f"Dataset not found: {path}")
    items = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(items, list) or not items:
        raise EvaluationError(f"{path} must contain a non-empty JSON list")
    problems = []
    seen = set()
    for index, item in enumerate(items):
        name = f"{path.name}[{index}]"
        required = ("id", "db_id", "question", "is_ambiguous")   # db_path is optional
        missing = [k for k in required if k not in item]
        if missing:
            problems.append(f"{name}: missing {', '.join(missing)}")
            continue
        if item["id"] in seen:
            problems.append(f"{name}: duplicate id {item['id']}")
        seen.add(item["id"])
        if not isinstance(item["is_ambiguous"], bool):
            problems.append(f"{name}: is_ambiguous must be true or false")
        elif item["is_ambiguous"]:
            if item.get("gold_sql") is not None:
                problems.append(f"{name}: ambiguous item must have gold_sql=null")
            if not item.get("expected_clarification_points"):
                problems.append(f"{name}: ambiguous item needs clarification points")
        else:
            if not item.get("gold_sql"):
                problems.append(f"{name}: answerable item needs gold_sql")
            hardness = str(item.get("hardness") or "").lower().replace("_", " ")
            if hardness not in HARDNESS_ORDER:
                problems.append(f"{name}: unknown hardness {item.get('hardness')!r}")
            else:
                item["hardness"] = hardness
    if problems:
        raise EvaluationError("Dataset problems:\n  " + "\n  ".join(problems))
    return items


def attach_db_paths(items, config, root):
    """Give every item an absolute db_path.

    The team's question sets have no db_path (Contract A omits it), so it is
    looked up from `databases` in the config. A db_path on the item wins.
    """
    databases = config.get("databases") or {}
    for item in items:
        path = item.get("db_path") or databases.get(item["db_id"])
        if not path:
            raise EvaluationError(
                f"{item['id']}: db_id '{item['db_id']}' is not listed under "
                "'databases' in the config")
        item["db_path"] = str((Path(root) / path).resolve())
    return items


def check_dataset_hashes(config, root):
    """Compare dataset files with config['dataset_hashes']. Return mismatches.

    A file matches if its bytes, or the same text with LF or CRLF line endings,
    hash to the recorded value: git can change line endings without changing
    the content.
    """
    mismatches = []
    for name, expected in (config.get("dataset_hashes") or {}).items():
        relative = (config.get("datasets") or {}).get(name)
        path = Path(root) / relative if relative else None
        if path is None or not path.is_file():
            mismatches.append(f"{name}: file not found")
            continue
        raw = path.read_bytes()
        lf = raw.replace(b"\r\n", b"\n")
        variants = (raw, lf, lf.replace(b"\n", b"\r\n"))
        if expected not in {hashlib.sha256(v).hexdigest() for v in variants}:
            mismatches.append(f"{name}: file differs from the recorded hash")
    return mismatches


def _connect_read_only(db_path):
    path = Path(db_path)
    if not path.is_file():
        raise EvaluationError(f"Database not found: {path}")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    return connection


def read_schema(db_path):
    """Return {table: set of columns}, all lowercase."""
    connection = _connect_read_only(db_path)
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")]
        schema = {}
        for table in tables:
            quoted = table.replace('"', '""')
            rows = connection.execute(f'PRAGMA table_info("{quoted}")')
            schema[table.lower()] = {row[1].lower() for row in rows}
        return schema
    finally:
        connection.close()


def execute_gold(db_path, sql, timeout_s=10.0):
    """Run a correct (gold) query read-only and return its rows."""
    connection = _connect_read_only(db_path)
    deadline = time.monotonic() + timeout_s
    connection.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
    try:
        cursor = connection.execute(sql)
        columns = [d[0] for d in cursor.description or []]
        rows = [list(row) for row in cursor.fetchall()]
        return pd.DataFrame(rows, columns=columns, dtype=object)
    finally:
        connection.close()


def prepare_items(items, row_cap):
    """Pre-check: attach schemas and gold results. Return (gold, warnings)."""
    gold, warnings, problems, schemas = {}, [], [], {}
    for item in items:
        path = item["db_path"]
        if path not in schemas:
            schemas[path] = read_schema(path)
        item["schema"] = schemas[path]
        if item["is_ambiguous"]:
            continue
        key = (item["db_id"], item["id"])
        try:
            gold[key] = execute_gold(path, item["gold_sql"])
        except sqlite3.Error as error:
            problems.append(f"{item['id']}: gold SQL failed: {error}")
            continue
        if _canonical(item["gold_sql"], item["schema"]) is None:
            problems.append(f"{item['id']}: gold SQL cannot be parsed")
        if len(gold[key]) == 0:
            warnings.append(f"{item['id']}: gold SQL returns no rows")
        if len(gold[key]) > row_cap:
            problems.append(f"{item['id']}: gold result exceeds the {row_cap} row cap")
    if problems:
        raise EvaluationError("Pre-check failed:\n  " + "\n  ".join(problems))
    return gold, warnings


# ===========================================================================
# Runner
# ===========================================================================

def _plain(value):
    """Turn a result cell into a JSON-safe value."""
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _restore(value):
    if isinstance(value, dict) and "__bytes__" in value:
        return bytes.fromhex(value["__bytes__"])
    return value


def _encode_response(response):
    encoded = dict(response)
    frame = encoded.get("results_df")
    if frame is not None:
        encoded["results_df"] = {
            "columns": [str(c) for c in frame.columns],
            "data": [[_plain(v) for v in row]
                     for row in frame.itertuples(index=False, name=None)],
        }
    return encoded


def _decode_response(response):
    decoded = dict(response)
    frame = decoded.get("results_df")
    if frame is not None:
        rows = [[_restore(v) for v in row] for row in frame["data"]]
        decoded["results_df"] = pd.DataFrame(
            rows, columns=frame["columns"], dtype=object)
    return decoded


def _write_text(path, text, encoding="utf-8"):
    """Write through a temporary file so an interruption cannot corrupt it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding=encoding, newline="")
    os.replace(temporary, path)


def _write_json(path, data):
    _write_text(path, json.dumps(data, indent=2, ensure_ascii=False, default=str))


def read_checkpoint(path):
    path = Path(path)
    if not path.is_file():
        return {"config_hash": None, "records": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise EvaluationError(f"Checkpoint {path} is damaged: {error}") from error


def _record_key(item, mode):
    return f"{item['db_id']}|{item['id']}|{mode}"


def _decode_record(record):
    decoded = dict(record)
    if decoded.get("response") is not None:
        decoded["response"] = _decode_response(decoded["response"])
    return decoded


def run_evaluation(pipeline, items, modes, checkpoint_path, config_hash,
                   progress=None):
    """Run every item in every mode, saving progress.

    Return records with 'id', 'mode', 'response' and, after a crash, 'run_error'.
    Finished records are reused; crashed ones are retried. A changed config hash
    sets the old checkpoint aside and starts again.
    """
    checkpoint_path = Path(checkpoint_path)
    state = read_checkpoint(checkpoint_path)
    if state["config_hash"] not in (None, config_hash):
        backup = checkpoint_path.with_name(
            f"{checkpoint_path.name}.{state['config_hash'][:12]}.{time.time_ns()}.old")
        os.replace(checkpoint_path, backup)
        state = {"config_hash": None, "records": {}}
    state["config_hash"] = config_hash

    results = []
    total, done, crashes_in_a_row = len(items) * len(modes), 0, 0
    for item in items:
        for mode in modes:
            done += 1
            key = _record_key(item, mode)
            saved = state["records"].get(key)
            if saved is None or saved.get("run_error"):
                saved = _call_pipeline(pipeline, item, mode)
                state["records"][key] = saved
                _write_json(checkpoint_path, state)
                if progress:
                    status = saved.get("run_error") or saved["response"]["status"]
                    progress(f"[{done}/{total}] {item['id']} {mode}: {status}")
                crashes_in_a_row = crashes_in_a_row + 1 if saved.get("run_error") else 0
                if crashes_in_a_row >= MAX_CONSECUTIVE_CRASHES:
                    raise EvaluationError(
                        f"{crashes_in_a_row} runs in a row crashed, which points to a "
                        f"systematic problem (missing API key, outage, quota). Last "
                        f"error: {saved['run_error']}. Progress is saved; fix the "
                        "cause and run the same command again.")
            results.append(_decode_record(saved))
    return results


def _call_pipeline(pipeline, item, mode):
    record = {"id": item["id"], "db_id": item["db_id"], "mode": mode,
              "response": None}
    hits_before = getattr(pipeline, "cache_hits", None)
    try:
        response = pipeline.run(item["question"], item["db_id"], mode=mode)
        hits_after = getattr(pipeline, "cache_hits", None)
        if isinstance(hits_before, int) and isinstance(hits_after, int):
            record["cache_hit"] = hits_after > hits_before
        if not isinstance(response, dict) or response.get("status") not in STATUSES:
            raise ValueError("response does not follow Contract B")
        encoded = _encode_response(response)
        json.dumps(encoded, default=str)
        record["response"] = encoded
    except Exception as error:  # one failed question must not stop the sweep
        record["run_error"] = f"{type(error).__name__}: {error}"
    return record


# ===========================================================================
# Scorer: SQL canonical form
# ===========================================================================

def _identifier(name):
    return exp.Identifier(this=name,
                          quoted=not re.fullmatch(r"[a-z_][a-z0-9_]*", name))


def _fix_double_quoted_strings(tree, schema):
    """SQLite reads "text" as a string when no column has that name."""
    known = set()
    for columns in (schema or {}).values():
        known |= columns
    known |= {a.alias.lower() for a in tree.find_all(exp.Alias)}
    comparisons = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
                   exp.Like, exp.In, exp.Between)
    for column in list(tree.find_all(exp.Column)):
        name = column.this
        if column.table or not isinstance(name, exp.Identifier) or not name.quoted:
            continue
        if schema:
            is_string = name.this.lower() not in known
        else:
            is_string = (isinstance(column.parent, comparisons)
                         and column.arg_key != "this")
        if is_string:
            column.replace(exp.Literal.string(name.this))


class _Source:
    def __init__(self, canonical, columns, rename=None):
        self.canonical = canonical
        self.columns = columns          # None when unknown
        self.rename = rename or {}      # original output name -> canonical name

    def has(self, name):
        return self.columns is not None and name in self.columns


def _unique(base, taken):
    name, number = base, 1
    while name in taken:
        number += 1
        name = f"{base}__{number}"
    return name


class _Canonicalizer:
    """Rewrite aliases so that equivalent queries get the same tree.

    Table aliases become base table names, column aliases are removed (or
    numbered where an outer query refers to them), and columns are qualified.
    """

    def __init__(self, schema):
        self.schema = schema or {}

    def query(self, node, env, taken, ctes, keep_names):
        if isinstance(node, exp.Subquery):
            return self.query(node.this, env, taken, ctes, keep_names)
        ctes = dict(ctes)
        with_ = node.args.get("with_") or node.args.get("with")
        for cte in (with_.expressions if with_ else []):
            original = cte.alias.lower()
            alias = cte.args.get("alias")
            names = [c.name.lower() for c in (alias.args.get("columns") or [])]
            if names:
                first = cte.this
                while isinstance(first, exp.SetOperation):
                    first = first.this
                for projection, name in zip(list(first.expressions), names):
                    projection.replace(exp.alias_(projection.unalias().copy(), name))
            canonical = f"_cte{len(ctes) + 1}"
            outputs = self.query(cte.this, env, taken, ctes, True)
            ctes[original] = (canonical, outputs)
            cte.set("alias", exp.TableAlias(this=_identifier(canonical)))
        if isinstance(node, exp.SetOperation):
            outputs = self.query(node.this, env, taken, ctes, keep_names)
            self.query(node.expression, env, taken, ctes, keep_names)
            self._set_operation_order(node, outputs)
            return outputs
        return self._select(node, env, taken, ctes, keep_names)

    @staticmethod
    def _set_operation_order(node, outputs):
        order = node.args.get("order")
        for ordered in (order.expressions if order else []):
            term = ordered.this
            match = None
            if isinstance(term, exp.Literal) and not term.is_string and term.this.isdigit():
                index = int(term.this) - 1
                if 0 <= index < len(outputs):
                    match = outputs[index]
            elif isinstance(term, exp.Column):
                match = next((o for o in outputs if o[0] == term.name.lower()), None)
            if match:
                ordered.set("this", match[2].copy())

    def _select(self, node, env, taken, ctes, keep_names):
        scope, taken = {}, set(taken)
        from_ = node.args.get("from_") or node.args.get("from")
        sources = ([from_.this] if from_ else []) + [
            join.this for join in node.args.get("joins") or []]
        for source in sources:
            if isinstance(source, exp.Table):
                name = source.name.lower()
                reference = (source.alias or name).lower()
                if name in ctes and not source.args.get("db"):
                    base, outputs = ctes[name]
                    columns = {o[0] for o in outputs if o[0]}
                    rename = {o[0]: o[1] for o in outputs if o[0]}
                else:
                    base, columns, rename = name, self.schema.get(name), {}
                canonical = _unique(base, taken)
                source.set("this", _identifier(base))
                source.set("alias", None if canonical == base else
                           exp.TableAlias(this=_identifier(canonical)))
            elif isinstance(source, exp.Subquery):
                outputs = self.query(source.this, env, taken, ctes, True)
                canonical = _unique("_sub", taken)
                reference = (source.alias or canonical).lower()
                columns = {o[0] for o in outputs if o[0]}
                rename = {o[0]: o[1] for o in outputs if o[0]}
                source.set("alias", exp.TableAlias(this=_identifier(canonical)))
            else:
                continue
            taken.add(canonical)
            scope[reference] = _Source(canonical, columns, rename)

        chain = [scope] + env
        context = (chain, taken, ctes)
        projections, aliases = [], {}
        for projection in list(node.expressions):
            if isinstance(projection, exp.Alias):
                original = projection.alias.lower()
                projection.set("this", self._resolve(projection.this, context, {}))
                aliases[original] = projection.this
                projections.append((original, projection.this, projection))
            else:
                original = (projection.name.lower()
                            if isinstance(projection, exp.Column) else None)
                resolved = self._resolve(projection, context, {})
                if resolved is not projection:
                    projection.replace(resolved)
                projections.append((original, resolved, resolved))

        for join in node.args.get("joins") or []:
            if join.args.get("on"):
                join.set("on", self._resolve(join.args["on"], context, {}))
            if (join.args.get("kind") or "").upper() in ("INNER", "OUTER"):
                join.set("kind", None)

        group = node.args.get("group")
        order = node.args.get("order")
        # SQLite reads a bare ORDER BY name as a result alias before a column.
        for ordered in (order.expressions if order else []):
            term = ordered.this
            if (isinstance(term, exp.Column) and not term.table
                    and term.name.lower() in aliases):
                ordered.set("this", aliases[term.name.lower()].copy())
        positional = list(group.expressions) if group else []
        positional += [o.this for o in order.expressions] if order else []
        for term in positional:
            if isinstance(term, exp.Literal) and not term.is_string and term.this.isdigit():
                index = int(term.this) - 1
                if 0 <= index < len(projections):
                    term.replace(projections[index][1].copy())
        for key in ("where", "group", "having", "order", "qualify"):
            clause = node.args.get(key)
            if clause:
                self._resolve(clause, context, aliases)

        outputs = []
        for number, (original, expression, projection) in enumerate(projections, 1):
            if isinstance(projection, exp.Alias):
                if keep_names:
                    canonical = f"_c{number}"
                    projection.set("alias", _identifier(canonical))
                else:
                    canonical = original
                    projection.replace(expression)
            else:
                canonical = original
            outputs.append((original, canonical, expression))
        return outputs

    def _resolve(self, node, context, aliases):
        chain, taken, ctes = context
        if isinstance(node, (exp.Select, exp.SetOperation)):
            self.query(node, chain, taken, ctes, False)
            return node
        if isinstance(node, exp.Column):
            return self._resolve_column(node, chain, aliases)
        for child in list(node.iter_expressions()):
            resolved = self._resolve(child, context, aliases)
            if resolved is not child:
                child.replace(resolved)
        return node

    @staticmethod
    def _resolve_column(column, chain, aliases):
        qualifier = column.table.lower()
        name = column.name.lower()
        if qualifier:
            for scope in chain:
                if qualifier in scope:
                    source = scope[qualifier]
                    column.set("table", _identifier(source.canonical))
                    if name in source.rename:
                        column.set("this", _identifier(source.rename[name]))
                    break
            return column
        if isinstance(column.this, exp.Star) or not chain:
            return column
        local = chain[0]
        if name in aliases and not any(s.has(name) for s in local.values()):
            return aliases[name].copy()
        found = None
        for scope in chain:
            matches = [s for s in scope.values() if s.has(name)]
            if not matches and len(scope) == 1:
                only = next(iter(scope.values()))
                if only.columns is None:
                    matches = [only]
            if matches:
                found = matches[0] if len(matches) == 1 else None
                break
        if found:
            column.set("table", _identifier(found.canonical))
            if name in found.rename:
                column.set("this", _identifier(found.rename[name]))
        return column


def _canonical(sql, schema=None):
    """Parse one query into its canonical tree, or None if it is not one."""
    if not sql or not isinstance(sql, str):
        return None
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
        if len(statements) != 1:
            return None
        tree = statements[0]
        if not isinstance(tree, (exp.Select, exp.SetOperation, exp.Subquery)):
            return None
        _fix_double_quoted_strings(tree, schema)
        for identifier in list(tree.find_all(exp.Identifier)):
            fixed = _identifier(identifier.this.lower())
            identifier.set("this", fixed.this)
            identifier.set("quoted", fixed.args["quoted"])
        for ordered in tree.find_all(exp.Ordered):
            if not ordered.args.get("desc"):
                ordered.set("desc", None)
        _Canonicalizer(schema).query(tree, [], set(), {}, False)
        return tree
    except (SqlglotError, RecursionError):
        return None


# ===========================================================================
# Scorer: matching
# ===========================================================================

def _flatten(node, kind):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, kind):
        return _flatten(node.this, kind) + _flatten(node.expression, kind)
    return [node]


def _key(value):
    """Order-independent text key for part of a query tree."""
    if isinstance(value, list):
        return "[" + ",".join(_key(v) for v in value) + "]"
    if not isinstance(value, exp.Expression):
        return str(value)
    if isinstance(value, exp.Paren):
        return _key(value.this)
    if isinstance(value, (exp.Select, exp.SetOperation)):
        return _components_key(_components(value))
    if isinstance(value, exp.Subquery) and not value.alias:
        extra = [f"{k}={_key(v)}" for k, v in sorted(value.args.items())
                 if k != "this" and v]
        return _key(value.this) + "".join(extra)
    if isinstance(value, (exp.And, exp.Or)):
        kind = type(value)
        parts = sorted(_key(v) for v in _flatten(value, kind))
        return f"{kind.__name__}({','.join(parts)})"
    if isinstance(value, (exp.EQ, exp.NEQ)):
        parts = sorted([_key(value.this), _key(value.expression)])
        return f"{type(value).__name__}({','.join(parts)})"
    if isinstance(value, (exp.GT, exp.GTE)):
        name = "LT" if isinstance(value, exp.GT) else "LTE"
        return f"{name}({_key(value.expression)},{_key(value.this)})"
    if isinstance(value, (exp.LT, exp.LTE)):
        return f"{type(value).__name__}({_key(value.this)},{_key(value.expression)})"
    if isinstance(value, exp.In) and value.expressions:
        parts = sorted(_key(v) for v in value.expressions)
        return f"In({_key(value.this)},{','.join(parts)})"
    if isinstance(value, exp.Identifier):
        return value.this
    if isinstance(value, exp.Literal):
        return repr(value.this) if value.is_string else str(value.this)
    parts = [f"{k}={_key(v)}" for k, v in sorted(value.args.items())
             if v is not None and v is not False and v != []]
    return f"{type(value).__name__}({','.join(parts)})"


def _components(tree):
    """Split a canonical query into the Spider clauses used for EM."""
    if isinstance(tree, exp.Subquery):
        tree = tree.this
    parts = dict.fromkeys(["with", "select", "from", "where", "group_by",
                           "having", "order_by", "limit", "set_operation"], "")
    with_ = tree.args.get("with_") or tree.args.get("with")
    if with_:
        parts["with"] = _key([c for c in with_.expressions])
    order = tree.args.get("order")
    if order:
        parts["order_by"] = _key(list(order.expressions))
    limit, offset = tree.args.get("limit"), tree.args.get("offset")
    if limit or offset:
        parts["limit"] = _key(limit) + "|" + _key(offset)
    if isinstance(tree, exp.SetOperation):
        branches = [_key(tree.this), _key(tree.expression)]
        if isinstance(tree, (exp.Union, exp.Intersect)):
            branches.sort()
        parts["set_operation"] = (f"{type(tree).__name__}:"
                                  f"{bool(tree.args.get('distinct'))}:{branches}")
        return parts
    parts["select"] = (f"{bool(tree.args.get('distinct'))}:"
                       f"{sorted(_key(e) for e in tree.expressions)}")
    parts["from"] = _from_key(tree)
    for clause, name in (("where", "where"), ("having", "having")):
        if tree.args.get(clause):
            parts[name] = _key(tree.args[clause].this)
    group = tree.args.get("group")
    if group:
        parts["group_by"] = str(sorted(_key(e) for e in group.expressions))
    return parts


def _from_key(tree):
    from_ = tree.args.get("from_") or tree.args.get("from")
    if not from_:
        return ""
    joins = tree.args.get("joins") or []
    tables = [_key(from_.this)] + [_key(j.this) for j in joins]
    conditions = []
    for join in joins:
        if join.args.get("on"):
            conditions += [_key(c) for c in _flatten(join.args["on"], exp.And)]
        conditions += [f"using:{_key(u)}" for u in join.args.get("using") or []]
    if any(j.args.get("side") or j.args.get("method") for j in joins):
        # Outer and natural joins depend on table order.
        sides = [f"{j.args.get('side')}:{j.args.get('method')}" for j in joins]
        return f"ordered:{tables}:{sides}:{sorted(conditions)}"
    return f"inner:{sorted(tables)}:{sorted(conditions)}"


def _components_key(parts):
    return ";".join(f"{k}={v}" for k, v in parts.items() if v)


def normalized_exact_match(predicted_sql, gold_sql, schema=None):
    """True if the SQL text matches, ignoring case, spacing and alias names."""
    predicted = _canonical(predicted_sql, schema)
    gold = _canonical(gold_sql, schema)
    if predicted is None or gold is None:
        return False
    return (predicted.sql(dialect="sqlite", comments=False)
            == gold.sql(dialect="sqlite", comments=False))


def component_match(predicted_sql, gold_sql, schema=None):
    """True if every clause matches as a set, with aliases resolved (EM)."""
    predicted = _canonical(predicted_sql, schema)
    gold = _canonical(gold_sql, schema)
    if predicted is None or gold is None:
        return False
    return _components(predicted) == _components(gold)


def _is_ordered(gold_sql):
    try:
        tree = sqlglot.parse_one(gold_sql, read="sqlite")
    except SqlglotError as error:
        raise EvaluationError(f"Gold SQL cannot be parsed: {gold_sql}") from error
    while isinstance(tree, exp.Subquery) and not tree.args.get("order"):
        tree = tree.this
    return bool(tree.args.get("order"))


def _cell(value):
    value = _plain(value)
    if value is None:
        return NULL
    if isinstance(value, dict):
        return _restore(value)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float) and math.isfinite(value):
        return round(value, DECIMALS)
    return value


def execution_match(predicted_df, gold_df, gold_sql, ordered=None):
    """True if the result rows match the correct result (EX).

    Column names are ignored but column order counts. Rows form a multiset
    unless the gold query has a top-level ORDER BY (or `ordered` is forced).
    """
    if predicted_df is None or gold_df is None:
        return False
    if predicted_df.shape != gold_df.shape:
        return False
    predicted, gold = (
        [tuple(_cell(v) for v in row)
         for row in frame.itertuples(index=False, name=None)]
        for frame in (predicted_df, gold_df))
    if _is_ordered(gold_sql) if ordered is None else ordered:
        return predicted == gold
    return Counter(predicted) == Counter(gold)


def score_item(item, response, gold_df):
    """Return one verdict dict: outcome, the Suite A flags, and item fields."""
    status = response["status"]
    ambiguous = item["is_ambiguous"]
    if ambiguous:
        outcome = "true_positive" if status == "ambiguous" else "false_negative"
    else:
        outcome = "false_abstention" if status == "ambiguous" else "answerable"
    verdict = {
        "id": item["id"], "db_id": item["db_id"], "mode": response.get("mode"),
        "domain": "in_domain" if item["db_id"] == IN_DOMAIN else "spider",
        "hardness": item.get("hardness"), "is_ambiguous": ambiguous,
        "outcome": outcome, "status": status,
        "latency_breakdown_ms": response.get("latency_breakdown_ms") or {},
        "cache_hit": bool(response.get("cache_hit", False)),
    }
    for field in SUITE_A_FIELDS.values():
        verdict[field] = False
    verdict["order_only"] = False   # same rows as the gold result, different order
    if outcome != "answerable":
        return verdict
    if gold_df is None:
        raise EvaluationError(f"{item['id']}: no gold result to compare with")
    verdict["syntax_valid"] = bool(response.get("syntax_valid"))
    verdict["schema_valid"] = bool(response.get("schema_valid"))
    verdict["execution_success"] = bool(response.get("execution_success"))
    if verdict["schema_valid"]:
        sql, schema = response.get("generated_sql"), item.get("schema")
        verdict["exact_match"] = normalized_exact_match(sql, item["gold_sql"], schema)
        verdict["em"] = component_match(sql, item["gold_sql"], schema)
    if status == "ok" and verdict["execution_success"]:
        verdict["ex"] = execution_match(
            response.get("results_df"), gold_df, item["gold_sql"])
        if not verdict["ex"]:
            verdict["order_only"] = execution_match(
                response.get("results_df"), gold_df, item["gold_sql"], ordered=False)
    return verdict


def clarification_relevance(first, second, tiebreak=None):
    """Combine two 0/1 reviewer scores. Raise ValueError on an unbroken tie."""
    for score in (first, second) + (() if tiebreak is None else (tiebreak,)):
        if score not in (0, 1):
            raise ValueError(f"Reviewer scores must be 0 or 1, got {score!r}")
    if first == second:
        return first
    if tiebreak is None:
        raise ValueError("Reviewers disagree and no tie-break score was given")
    return tiebreak


# ===========================================================================
# Aggregator
# ===========================================================================

def suite_a(verdicts):
    """Return {metric: (count, n)} over answerable items.

    A wrong abstention stays in n and fails every Suite A metric.
    """
    answerable = [v for v in verdicts if not v["is_ambiguous"]]
    return {metric: (sum(1 for v in answerable if v[field]), len(answerable))
            for metric, field in SUITE_A_FIELDS.items()}


def _ratio(count, n):
    return count / n if n else None


def suite_b(verdicts, mode):
    """Return ambiguity counts and rates, or the 'never abstains' row."""
    outcomes = Counter(v["outcome"] for v in verdicts)
    tp, fn = outcomes["true_positive"], outcomes["false_negative"]
    fp = outcomes["false_abstention"]
    n_ambiguous = tp + fn
    n_answerable = fp + outcomes["answerable"]
    base = {"tp": tp, "fp": fp, "fn": fn,
            "n_ambiguous": n_ambiguous, "n_answerable": n_answerable}
    if mode != "grounded":
        return dict(base, label="never abstains", precision=None, recall=0.0,
                    f1=None, false_abstention_rate=0.0)
    return dict(base, label="measured",
                precision=_ratio(tp, tp + fp),
                recall=_ratio(tp, n_ambiguous),
                f1=_ratio(2 * tp, 2 * tp + fp + fn) if n_ambiguous else None,
                false_abstention_rate=_ratio(fp, n_answerable))


def group_verdicts(verdicts, keys):
    """Return {tuple of key values: list of verdicts}."""
    groups = {}
    for verdict in verdicts:
        groups.setdefault(tuple(verdict.get(k) for k in keys), []).append(verdict)
    return groups


def latency_summary(records, key, exclude_cached=False):
    """Return {'n', 'mean', 'p95'} for one latency field.

    Cached answers replay their original API time, so they are kept unless
    exclude_cached is set.
    """
    values = sorted(
        float(r["latency_breakdown_ms"][key]) for r in records
        if not (exclude_cached and r.get("cache_hit"))
        and (r.get("latency_breakdown_ms") or {}).get(key) is not None)
    if not values:
        return {"n": 0, "mean": None, "p95": None}
    rank = (95 * len(values) + 99) // 100          # nearest-rank percentile
    return {"n": len(values), "mean": sum(values) / len(values),
            "p95": values[rank - 1]}


def stage_latency(verdicts, field):
    """Latency over only the questions that reached the stage."""
    if field == "explanation_latency_ms":
        verdicts = [v for v in verdicts if v["status"] == "ok"]
    elif field == "validation_exec_latency_ms":
        verdicts = [v for v in verdicts if v["status"] != "ambiguous"]
    return latency_summary(verdicts, field)


# ===========================================================================
# Analyzer
# ===========================================================================

def _nested_queries(tree):
    return sorted(_key(q) for q in tree.find_all(exp.Select, exp.SetOperation)
                  if q is not tree)


def _aggregates(tree):
    return sorted(_key(a) for a in tree.find_all(exp.AggFunc))


def categorize_failure(item, response, verdict):
    """Return the main failure category, or None for a correct answer.

    One category per failure: the earliest stage that went wrong. For queries
    that run but give wrong results: set operation or subquery, then join,
    grouping or a different aggregate, filtering or sorting, then wrong output
    columns (projection), then anything else.
    """
    outcome = verdict["outcome"]
    if outcome == "true_positive":
        return None
    if outcome == "false_negative":
        return "ambiguity_failure"
    if outcome == "false_abstention":
        return "false_abstention"
    status = response["status"]
    by_status = {"syntax_error": "syntax", "security_violation": "security",
                 "schema_hallucination_error": "schema_hallucination",
                 "execution_error": "execution_error"}
    if status in by_status:
        return by_status[status]
    if verdict["ex"]:
        return None
    schema = item.get("schema")
    predicted = _canonical(response.get("generated_sql"), schema)
    gold = _canonical(item["gold_sql"], schema)
    if predicted is None or gold is None:
        return "other_semantic"
    ours, theirs = _components(predicted), _components(gold)
    if (ours["set_operation"] != theirs["set_operation"]
            or _nested_queries(predicted) != _nested_queries(gold)):
        return "subquery_setop"
    if ours["from"] != theirs["from"]:
        return "join_path"
    if ours["group_by"] != theirs["group_by"] or ours["having"] != theirs["having"]:
        return "aggregation_grouping"
    ours_agg, gold_agg = Counter(_aggregates(predicted)), Counter(_aggregates(gold))
    if ours_agg - gold_agg and gold_agg - ours_agg:
        return "aggregation_grouping"        # a different aggregate was used
    if any(ours[k] != theirs[k] for k in ("where", "order_by", "limit")):
        return "filtering_sorting"
    if ours["select"] != theirs["select"]:
        return "projection_mismatch"         # missing, extra or wrong output columns
    return "other_semantic"


# ===========================================================================
# Reporter
# ===========================================================================

def format_rate(count, n):
    """Return text such as '24/32 (75.0%)'."""
    if not n:
        return f"{count}/{n} (n/a)"
    return f"{count}/{n} ({100 * count / n:.1f}%)"


def build_run_metadata(config_hash, model_id, seed, git_commit):
    """Return the contents of reports/run_metadata.json."""
    return {"config_hash": config_hash, "model_id": model_id, "seed": seed,
            "git_commit": git_commit,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _number(value, digits=3):
    return "n/a" if value is None else f"{value:.{digits}f}"


def _summary_row(verdicts, mode):
    row = {"n_total": len(verdicts)}
    a = suite_a(verdicts)
    row["n_answerable"] = a["ex"][1]
    for metric, (count, n) in a.items():
        row[metric] = format_rate(count, n)
    row["ex_but_not_em"] = sum(1 for v in verdicts if v["ex"] and not v["em"])
    b = suite_b(verdicts, mode)
    row["n_ambiguous"] = b["n_ambiguous"]
    row["ambiguity_label"] = b["label"]
    if b["label"] == "measured":
        row["ambiguity_precision"] = format_rate(b["tp"], b["tp"] + b["fp"])
        row["ambiguity_recall"] = format_rate(b["tp"], b["n_ambiguous"])
        row["ambiguity_f1"] = _number(b["f1"])
        row["false_abstention"] = format_rate(b["fp"], b["n_answerable"])
    else:
        row["ambiguity_precision"] = "n/a"
        row["ambiguity_recall"] = format_rate(0, b["n_ambiguous"])
        row["ambiguity_f1"] = "n/a"
        row["false_abstention"] = format_rate(0, b["n_answerable"])
    for field in LATENCY_FIELDS:
        summary = stage_latency(verdicts, field)
        name = field.replace("_latency_ms", "")
        row[f"{name}_latency_n"] = summary["n"]
        row[f"{name}_mean_ms"] = _number(summary["mean"], 1)
        row[f"{name}_p95_ms"] = _number(summary["p95"], 1)
    return row


def _write_csv(path, rows, columns=None):
    columns = columns or list(rows[0])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def _ordered_groups(verdicts, keys, modes):
    def rank(group):
        values = []
        for key, value in zip(keys, group[0]):
            if key == "mode":
                values.append((modes.index(value), ""))
            elif key == "hardness":
                values.append((HARDNESS_ORDER.index(value), ""))
            else:
                values.append((0, str(value)))
        return values
    return sorted(group_verdicts(verdicts, keys).items(), key=rank)


def accuracy_rows(verdicts, modes):
    rows = []
    for (domain, mode), group in _ordered_groups(verdicts, ["domain", "mode"], modes):
        rows.append({"domain": domain, "mode": mode, **_summary_row(group, mode)})
    return rows


def breakdown_rows(verdicts, modes):
    rows = []
    answerable = [v for v in verdicts if not v["is_ambiguous"]]
    views = [("hardness", ["domain", "hardness", "mode"], answerable),
             ("db_id", ["domain", "db_id", "mode"], verdicts),
             ("db_id_x_hardness", ["domain", "db_id", "hardness", "mode"], answerable)]
    for name, keys, population in views:
        for values, group in _ordered_groups(population, keys, modes):
            labels = dict(zip(keys, values))
            rows.append({"group_type": name, "domain": labels["domain"],
                         "db_id": labels.get("db_id", "all"),
                         "hardness": labels.get("hardness", "all"),
                         "mode": labels["mode"],
                         **_summary_row(group, labels["mode"])})
    return rows


def example_rows(items, scored, modes):
    examples = []
    for item in items:
        entry = {"id": item["id"], "db_id": item["db_id"],
                 "question": item["question"], "gold_sql": item.get("gold_sql"),
                 "hardness": item.get("hardness"),
                 "is_ambiguous": item["is_ambiguous"], "results": {}}
        for mode in modes:
            response, verdict = scored[_record_key(item, mode)]
            entry["results"][mode] = {
                "status": response["status"],
                "generated_sql": response.get("generated_sql"),
                "clarification_question": response.get("clarification_question"),
                "error_message": response.get("error_message"),
                "verdict": {"outcome": verdict["outcome"],
                            **{m: verdict[f] for m, f in SUITE_A_FIELDS.items()}},
                "failure_category": verdict["failure_category"],
                "latency_breakdown_ms": verdict["latency_breakdown_ms"],
                "cache_hit": verdict["cache_hit"],
            }
        examples.append(entry)
    return examples


REVIEW_COLUMNS = ["db_id", "id", "mode", "question", "expected_clarification_points",
                  "clarification_question", "reviewer_1", "reviewer_2", "tiebreak"]


def update_review_sheet(path, items, scored):
    """Create or refresh the reviewer sheet, keeping scores already entered."""
    path = Path(path)
    existing = {}
    if path.is_file():
        with path.open(newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                existing[(row["db_id"], row["id"], row["mode"],
                          row["clarification_question"])] = row
    rows = []
    for item in items:
        pair = scored.get(_record_key(item, "grounded"))
        if not pair or pair[1]["outcome"] != "true_positive":
            continue
        question = pair[0].get("clarification_question") or ""
        old = existing.get((item["db_id"], item["id"], "grounded", question), {})
        rows.append({
            "db_id": item["db_id"], "id": item["id"], "mode": "grounded",
            "question": item["question"],
            "expected_clarification_points":
                " | ".join(item["expected_clarification_points"]),
            "clarification_question": question,
            **{k: old.get(k, "") for k in ("reviewer_1", "reviewer_2", "tiebreak")},
        })
    _write_csv(path, rows, REVIEW_COLUMNS)
    return rows


def score_reviews(rows):
    """Return counts of relevant, scored and still pending clarifications."""
    relevant = scored = pending = 0
    for row in rows:
        values = [(row.get(k) or "").strip()
                  for k in ("reviewer_1", "reviewer_2", "tiebreak")]
        if not values[0] or not values[1] or (values[0] != values[1] and not values[2]):
            pending += 1
            continue
        try:
            numbers = [int(v) if v else None for v in values]
            relevant += clarification_relevance(*numbers)
        except ValueError as error:
            raise EvaluationError(f"Review sheet, item {row['id']}: {error}") from error
        scored += 1
    return {"relevant": relevant, "scored": scored, "pending": pending}


def _table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "---|" * len(headers)]
    for row in rows:
        lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines)


def _compare(verdicts, before, after):
    """Describe the EX change between two modes, flagging likely noise."""
    first = {(v["db_id"], v["id"]): v["ex"] for v in verdicts
             if v["mode"] == before and not v["is_ambiguous"]}
    second = {(v["db_id"], v["id"]): v["ex"] for v in verdicts
              if v["mode"] == after and not v["is_ambiguous"]}
    keys = sorted(set(first) & set(second))
    if not keys:
        return "Not available: one of the two configurations was not run."
    gained = [k[1] for k in keys if second[k] and not first[k]]
    lost = [k[1] for k in keys if first[k] and not second[k]]
    net = len(gained) - len(lost)
    note = ("This is within noise (a difference of 2 items or fewer)."
            if abs(net) <= 2 else
            "This is larger than 2 items; confirm it by reading the cases.")
    return (f"EX went from {format_rate(sum(first[k] for k in keys), len(keys))} "
            f"to {format_rate(sum(second[k] for k in keys), len(keys))} "
            f"(net {net:+d}). {note}\n\n"
            f"- Newly correct: {', '.join(gained) or 'none'}\n"
            f"- Newly wrong: {', '.join(lost) or 'none'}")


def error_analysis_text(items, scored, modes, metadata, reviews, warnings):
    verdicts = [pair[1] for pair in scored.values()]
    headline = [[r["domain"], r["mode"], r["syntax_validity"], r["schema_compliance"],
                 r["execution_success"], r["exact_match"], r["em"], r["ex"]]
                for r in accuracy_rows(verdicts, modes)]
    sections = ["# Error Analysis"]
    if metadata["split"] != "final":
        sections.append(f"> **{metadata['split'].upper()} RUN. "
                        "These are not final results.**")

    ambiguous = sum(1 for i in items if i["is_ambiguous"])
    sections.append(
        "## 1. Setup\n\n"
        f"- Model: `{metadata['model_id']}`, seed {metadata['seed']}\n"
        f"- Run: {metadata['timestamp']}, commit `{metadata['git_commit']}`, "
        f"config hash `{metadata['config_hash'][:12]}`\n"
        f"- Questions: {len(items)} ({len(items) - ambiguous} answerable, "
        f"{ambiguous} ambiguous)\n"
        f"- Configurations: {', '.join(modes)}")
    if warnings:
        sections.append("**Warnings**\n\n" + "\n".join(f"- {w}" for w in warnings))

    sections.append("## 2. Headline results\n\n" + _table(
        ["Domain", "Config", "Syntax", "Schema", "Execution", "Exact", "EM", "EX"],
        headline))

    for title, before, after, domain in (
            ("## 3. Effect of schema details", "baseline", "grounded_schema", None),
            ("## 4. Effect of ambiguity handling", "grounded_schema", "grounded", None)):
        parts = [title]
        for name in ("in_domain", "spider"):
            subset = [v for v in verdicts if v["domain"] == name]
            if subset:
                parts.append(f"**{name}**\n\n{_compare(subset, before, after)}")
        if after == "grounded":
            rows = []
            for name in ("in_domain", "spider"):
                group = [v for v in verdicts
                         if v["domain"] == name and v["mode"] == "grounded"]
                if group:
                    r = _summary_row(group, "grounded")
                    rows.append([name, r["ambiguity_precision"], r["ambiguity_recall"],
                                 r["ambiguity_f1"], r["false_abstention"]])
            if rows:
                parts.append(_table(["Domain", "Precision", "Recall", "F1",
                                     "False abstention"], rows))
            parts.append(
                "The other configurations are the 'never abstains' reference "
                "(recall 0, false abstention 0).\n\n"
                f"Clarification relevance: "
                f"{format_rate(reviews['relevant'], reviews['scored'])}; "
                f"{reviews['pending']} still waiting for reviewers.")
        elif "grounded_schema" not in modes:
            parts.append("`grounded_schema` was not run, so schema grounding and "
                         "ambiguity rules are confounded.")
        sections.append("\n\n".join(parts))

    gap = []
    for mode in modes:
        rates = []
        for name in ("in_domain", "spider"):
            count, n = suite_a([v for v in verdicts if v["mode"] == mode
                                and v["domain"] == name])["ex"]
            rates.append(format_rate(count, n))
        gap.append([mode] + rates)
    sections.append(
        "## 5. University vs. Spider (EX)\n\n"
        + _table(["Config", "In-domain", "Spider"], gap)
        + "\n\nSpider is public and the model may have seen it. 'Unseen' means "
          "unseen by our prompts, not necessarily by the model. The university "
          "set is the contamination-free control.")

    counts = Counter((v["failure_category"], v["mode"]) for v in verdicts
                     if v["failure_category"])
    table = [[c] + [counts[(c, m)] for m in modes] for c in CATEGORIES
             if any(counts[(c, m)] for m in modes)]
    parts = ["## 6. Failure types",
             _table(["Category"] + modes, table) if table else "No failures."]
    lookup = {_record_key(i, m): (i, m) for i in items for m in modes}
    for category in CATEGORIES:
        cases = [(lookup[k], pair) for k, pair in scored.items()
                 if pair[1]["failure_category"] == category]
        if not cases:
            continue
        (item, mode), (response, _) = cases[0]
        parts.append(
            f"### {category}: example `{item['id']}` ({mode})\n\n"
            f"Question: {item['question']}\n\n"
            f"```sql\n-- gold\n{item.get('gold_sql') or '(ambiguous: no gold SQL)'}\n"
            f"-- generated\n{response.get('generated_sql') or '(no SQL)'}\n```")
    sections.append("\n\n".join(parts))

    cases = [f"- `{v['id']}` ({v['mode']})" for v in verdicts
             if v["ex"] and not v["em"]]
    sections.append(
        "## 7. Results match but clauses differ (EX > EM)\n\n"
        + ("\n".join(cases) if cases else "None.")
        + ("\n\nCheck each by hand: it is either an equivalent query or a result "
           "that matched by chance." if cases else "")
        + "\n\n### Same rows, different order\n\n"
        + ("\n".join(f"- `{v['id']}` ({v['mode']})" for v in verdicts
                     if v["order_only"]) or "None.")
        + "\n\nThese count as wrong because the gold query has an ORDER BY. If "
          "the sort keys tie, the order is arbitrary: check each by hand.")

    cache = sum(1 for v in verdicts if v["cache_hit"])
    sections.append(
        "## 8. Limitations\n\n"
        "- Small samples: with about 8 items per tier or Spider database, a "
        "difference of 1-2 items is noise.\n"
        "- Temperature 0 does not guarantee identical output across API versions.\n"
        "- Possible Spider contamination of the model.\n"
        "- A matching result on a benchmark does not guarantee correctness on "
        "other data.\n"
        f"- {cache} of {len(verdicts)} answers came from the LLM cache. The cache "
        "replays the original API time, so latency is unchanged, but those "
        "answers were not freshly generated in this run. Cache use is only "
        "detected when the pipeline exposes a `cache_hits` counter.\n"
        "- Spider is used under CC BY-SA 4.0 (Yu et al., 2018).\n\n"
        "## Analyst notes\n\n"
        "_Write your interpretation here and keep a copy: this file is "
        "regenerated on every run._")
    return "\n\n".join(sections) + "\n"


def write_reports(out_dir, items, records, gold, modes, metadata, warnings=()):
    """Score saved records and write every report file."""
    out_dir = Path(out_dir)
    failed = [r for r in records if r.get("run_error")]
    if failed:
        lines = "\n  ".join(f"{r['id']} {r['mode']}: {r['run_error']}"
                            for r in failed[:10])
        raise EvaluationError(
            f"{len(failed)} runs crashed, so no reports were written. "
            f"Run the same command again to retry only those.\n  {lines}")
    by_key = {f"{r['db_id']}|{r['id']}|{r['mode']}": r["response"] for r in records}
    cached = {f"{r['db_id']}|{r['id']}|{r['mode']}": bool(r.get("cache_hit"))
              for r in records}
    scored = {}
    for item in items:
        for mode in modes:
            key = _record_key(item, mode)
            response = by_key[key]
            verdict = score_item(item, response, gold.get((item["db_id"], item["id"])))
            verdict["mode"] = mode
            verdict["cache_hit"] = cached[key]
            verdict["failure_category"] = categorize_failure(item, response, verdict)
            scored[key] = (response, verdict)
    warnings = list(warnings)
    odd = sum(1 for r, v in scored.values()
              if v["mode"] != "grounded" and r["status"] == "ambiguous")
    if odd:
        warnings.append(f"{odd} responses from a non-grounded config abstained, "
                        "which the design does not allow. Tell M2 and M5.")
    verdicts = [pair[1] for pair in scored.values()]
    review_rows = update_review_sheet(
        out_dir / "clarification_review.csv", items, scored)
    reviews = score_reviews(review_rows)
    metadata = dict(metadata, clarification_reviews=reviews, warnings=warnings,
                    cache_hits=sum(1 for v in verdicts if v["cache_hit"]))
    _write_csv(out_dir / "accuracy_comparison_table.csv",
               accuracy_rows(verdicts, modes))
    _write_csv(out_dir / "hardness_and_schema_breakdown.csv",
               breakdown_rows(verdicts, modes))
    _write_json(out_dir / "generated_sql_examples.json",
                example_rows(items, scored, modes))
    _write_text(out_dir / "error_analysis.md", error_analysis_text(
        items, scored, modes, metadata, reviews, warnings))
    _write_json(out_dir / "run_metadata.json", metadata)
    return verdicts


# ===========================================================================
# Command line
# ===========================================================================

def load_pipeline_class(spec):
    module_name, _, class_name = spec.partition(":")
    try:
        module = importlib.import_module(module_name)
        return getattr(module, class_name or "TextToSQLPipeline")
    except (ImportError, AttributeError) as error:
        raise EvaluationError(
            f"Cannot load the pipeline '{spec}': {error}. "
            "src/pipeline.py comes from Member 5.") from error


def compute_hash(paths):
    """Fingerprint of the files that can change the pipeline's answers."""
    digest = hashlib.sha256()
    for path in sorted({Path(p).resolve() for p in paths}, key=lambda p: p.name + str(p)):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def git_commit():
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                                text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _dataset_warnings(name, items):
    expected = {"test_set": (32, 8), "spider_subset": (24, 0), "dev_set": (12, 3)}
    if name not in expected:
        return []
    ambiguous = sum(1 for i in items if i["is_ambiguous"])
    actual = (len(items) - ambiguous, ambiguous)
    if actual == expected[name]:
        return []
    return [f"{name} has {actual[0]} answerable and {actual[1]} ambiguous items; "
            f"the plan expects {expected[name][0]} and {expected[name][1]}."]


def parse_arguments(argv):
    parser = argparse.ArgumentParser(description="Stage 5 evaluation")
    parser.add_argument("--config", default="config/experiment_config.yaml")
    parser.add_argument("--split", choices=["dev", "final", "demo"], default="dev")
    parser.add_argument("--pipeline", default="src.pipeline:TextToSQLPipeline")
    parser.add_argument("--out", default=None,
                        help="report folder (default: reports, or reports/dev)")
    parser.add_argument("--score-only", action="store_true",
                        help="rescore saved responses without calling the pipeline")
    parser.add_argument("--stub", action="store_true",
                        help="use the pipeline's offline fixture mode (plumbing "
                             "check only; answers ignore the question)")
    return parser.parse_args(argv)


def build_pipeline(pipeline_class, config_path, stub):
    """Create the pipeline, passing the same config and stub flag when accepted."""
    accepted = inspect.signature(pipeline_class.__init__).parameters
    options = {}
    if "config_path" in accepted:
        options["config_path"] = config_path
    if stub:
        if "use_stub" not in accepted:
            raise EvaluationError("This pipeline has no offline stub mode.")
        options["use_stub"] = True
    return pipeline_class(**options)


def _read_previous_metadata(path):
    """Return an earlier run_metadata.json, or None if absent, empty or unreadable.

    A placeholder file left empty by the team must not stop a run.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    required = ("config_hash", "timestamp", "git_commit")
    return data if isinstance(data, dict) and all(k in data for k in required) else None


def evaluate_from_arguments(args):
    if args.stub and args.split == "final":
        raise EvaluationError("Stub answers cannot be used for the final run.")
    config_file = Path(args.config).resolve()
    config = load_config(config_file)
    root = config_file.parent.parent       # config files live in <project>/config/
    modes = [m for m in MODES if m in config["modes"]]
    names = ["test_set", "spider_subset"] if args.split == "final" else ["dev_set"]
    absent = [n for n in names if n not in config["datasets"]]
    if absent:
        raise EvaluationError(f"Config datasets is missing: {', '.join(absent)}")
    items, warnings = [], []
    for name in names:
        loaded = load_dataset(root / config["datasets"][name])
        if args.split not in ("demo", "stub"):
            warnings += _dataset_warnings(name, loaded)
        items += loaded
    keys = [(i["db_id"], i["id"]) for i in items]
    if len(keys) != len(set(keys)):
        raise EvaluationError("Two datasets share the same db_id and item id")
    attach_db_paths(items, config, root)
    mismatches = check_dataset_hashes(config, root)
    if mismatches and args.split == "final":
        raise EvaluationError("Datasets changed after the freeze:\n  "
                              + "\n  ".join(mismatches))
    warnings += [f"Dataset hash check: {m}" for m in mismatches]
    gold, gold_warnings = prepare_items(items, config["row_cap"])
    warnings += gold_warnings

    pipeline_class = load_pipeline_class(args.pipeline)
    source_dir = Path(inspect.getfile(pipeline_class)).parent
    hashed = [config_file]
    hashed += [root / p for p in config["datasets"].values()]
    hashed += [root / p for p in (config.get("databases") or {}).values()]
    hashed += [i["db_path"] for i in items]
    hashed += [p for p in source_dir.glob("*.py") if p.name != "evaluate.py"]
    if args.stub:
        hashed += [root / "tests" / "fixtures" / "mock_responses.json"]
    config_hash = compute_hash(p for p in hashed if Path(p).is_file())

    label = "stub" if args.stub else args.split
    default_out = root / ("reports" if label == "final" else f"reports/{label}")
    out_dir = Path(args.out) if args.out else default_out
    checkpoint = out_dir / f"checkpoint_{label}.json"
    previous_path = out_dir / "run_metadata.json"
    previous = _read_previous_metadata(previous_path)
    commit = git_commit()
    if args.split == "final" and commit == "unknown":
        warnings.append("No git commit found; commit the code before the final run.")

    if args.score_only:
        state = read_checkpoint(checkpoint)
        if state["config_hash"] != config_hash:
            raise EvaluationError(
                "The saved responses do not match the current config, data or "
                "pipeline code (or none exist). Run without --score-only.")
        records = []
        for item in items:
            for mode in modes:
                saved = state["records"].get(_record_key(item, mode))
                if saved is None:
                    raise EvaluationError(
                        f"No saved response for {item['id']} {mode}. "
                        "Run without --score-only.")
                records.append(_decode_record(saved))
    else:
        records = run_evaluation(
            build_pipeline(pipeline_class, config_file, args.stub), items, modes,
            checkpoint, config_hash, progress=print)
    cached = sum(1 for r in records if r.get("cache_hit"))
    if cached and label == "final":
        warnings.append(f"{cached} final answers came from the LLM cache (an "
                        "earlier run with the same model and prompt).")

    metadata = build_run_metadata(config_hash, config["model_id"], config["seed"],
                                  commit)
    history = previous.get("run_history", []) if previous else []
    if previous and previous["config_hash"] != config_hash:
        history = history + [{k: previous[k] for k in
                              ("config_hash", "timestamp", "git_commit")}]
        warnings.append("Config, data or code changed since an earlier run; "
                        "see run_history.")
    if args.score_only and previous and previous["config_hash"] == config_hash:
        # The responses were produced by the original run, so keep its record.
        metadata.update(timestamp=previous["timestamp"],
                        git_commit=previous["git_commit"],
                        rescored_at=metadata["timestamp"], rescoring_commit=commit)
    metadata.update(
        split=label, modes=modes, n_items=len(items), run_history=history,
        versions={"python": sys.version.split()[0], "sqlglot": sqlglot.__version__,
                  "pandas": pd.__version__})
    verdicts = write_reports(out_dir, items, records, gold, modes, metadata, warnings)

    for warning in warnings:
        print(f"WARNING: {warning}")
    print()
    for row in accuracy_rows(verdicts, modes):
        print(f"{row['domain']:<10} {row['mode']:<16} EX {row['ex']:<16} EM {row['em']}")
    print(f"\nReports written to {out_dir.resolve()}")


def main(argv=None):
    args = parse_arguments(argv)
    try:
        evaluate_from_arguments(args)
    except EvaluationError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
