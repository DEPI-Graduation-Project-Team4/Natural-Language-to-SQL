"""
Text-to-SQL Pipeline (Member 5 — Full End-to-End Orchestrator + Day-1 Stub Mode).

Frozen Input Signature (Section 6.3):
    TextToSQLPipeline.run(
        question: str,
        db_id: str,
        mode: str = "grounded",
        clarification_reply: str | None = None,
    ) -> dict

Full pipeline chain (use_stub=False):
    db_id allowlist -> schema_loader -> llm_generator -> validator -> executor -> explain_results()

Enforces:
- Strict db_id -> db_path resolution from config/experiment_config.yaml allowlist
- Strict mode validation in {"baseline", "grounded_schema", "grounded"}
- Contract B output dictionary & Section 6.5 status/flag semantics
- Validator + executor timed together as validation_exec_latency_ms
- Short-circuit on ambiguous / syntax_error / security_violation /
  schema_hallucination_error / execution_error (explanation_latency_ms = 0.0)
- Non-empty explanation guarantee on status == "ok" (with template fallback)
- Multi-turn clarification_reply support
"""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from src.executor import execute_query, load_experiment_config, resolve_allowed_db_path
from src.llm_generator import LLMGenerator
from src.schema_loader import extract_schema_metadata
from src.validator import validate_sql

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config" / "experiment_config.yaml"
DEFAULT_FIXTURES_PATH = PROJECT_DIR / "tests" / "fixtures" / "mock_responses.json"

VALID_MODES = {"baseline", "grounded_schema", "grounded"}
VALID_STATUSES = {
    "ok",
    "ambiguous",
    "syntax_error",
    "security_violation",
    "schema_hallucination_error",
    "execution_error",
}

STATUS_FLAGS = {
    "ambiguous": (False, False, False, False),
    "syntax_error": (False, False, False, False),
    "security_violation": (True, False, False, False),
    "schema_hallucination_error": (True, True, False, False),
    "execution_error": (True, True, True, False),
    "ok": (True, True, True, True),
}


def _fallback_explanation(results_df: Optional[pd.DataFrame]) -> str:
    """Deterministic template fallback guaranteeing non-empty explanation on ok."""
    row_count = len(results_df) if results_df is not None else 0
    return f"The query succeeded and returned {row_count} record(s)."


def _ensure_explanation(
    explanation: Optional[str],
    results_df: Optional[pd.DataFrame],
) -> str:
    """Returns a non-empty concise explanation, falling back to template if blank."""
    if isinstance(explanation, str) and explanation.strip():
        return explanation.strip()
    return _fallback_explanation(results_df)


class TextToSQLPipeline:
    """
    End-to-end Text-to-SQL pipeline.

    - use_stub=False (default): runs the real schema_loader -> llm_generator ->
      validator -> executor -> explain_results() chain.
    - use_stub=True: returns deterministic Contract B fixture responses from
      tests/fixtures/mock_responses.json (for offline contract & UI testing).
    """

    def __init__(
        self,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        use_stub: bool = False,
        fixtures_path: str | Path = DEFAULT_FIXTURES_PATH,
        llm_generator: Optional[Any] = None,
    ) -> None:
        self.config_path = Path(config_path)
        if not self.config_path.is_absolute():
            self.config_path = (PROJECT_DIR / self.config_path).resolve()
        self.config = load_experiment_config(self.config_path)
        self.use_stub = use_stub

        self.fixtures_path = Path(fixtures_path)
        if not self.fixtures_path.is_absolute():
            self.fixtures_path = (PROJECT_DIR / self.fixtures_path).resolve()

        self._fixtures: Dict[str, Dict[str, Any]] = {}
        self._last_clarifications: Dict[Tuple[str, str, str], str] = {}

        if self.use_stub:
            self._fixtures = self._load_fixtures()
            self.llm_generator = llm_generator
        else:
            self.llm_generator = (
                llm_generator
                if llm_generator is not None
                else LLMGenerator(config_path=self.config_path)
            )

    @property
    def cache_hits(self) -> int:
        """Returns cumulative LLM cache hits (for reports/run_metadata.json)."""
        return int(getattr(self.llm_generator, "cache_hits", 0))

    def _load_fixtures(self) -> Dict[str, Dict[str, Any]]:
        if not self.fixtures_path.exists():
            raise FileNotFoundError(f"Mock fixtures file not found: {self.fixtures_path}")
        with open(self.fixtures_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Fixtures JSON must map status names to Contract B objects.")
        return data

    def _resolve_db_paths(self, db_id: str) -> Tuple[str, Path]:
        """Validates db_id strictly against allowlist; returns (configured_rel_path, abs_path)."""
        abs_path = resolve_allowed_db_path(db_id, config_path=self.config_path)
        rel_path = str(self.config["databases"][db_id])
        return rel_path, abs_path

    def _select_stub_fixture(
        self,
        question: str,
        mode: str,
        clarification_reply: Optional[str],
    ) -> str:
        """Selects which fixture status to return in stub mode."""
        q_norm = question.strip().lower()

        if clarification_reply is not None and clarification_reply.strip():
            return "ok"

        for status_key, payload in self._fixtures.items():
            fixture_q = str(payload.get("question", "")).strip().lower()
            if q_norm == fixture_q:
                if status_key == "ambiguous" and mode in ("baseline", "grounded_schema"):
                    return "ok"
                return status_key

        for status_key in VALID_STATUSES:
            if q_norm.startswith(f"[{status_key}]"):
                if status_key == "ambiguous" and mode in ("baseline", "grounded_schema"):
                    return "ok"
                return status_key

        return "ok"

    def _build_contract_b_response(
        self,
        raw: Dict[str, Any],
        question: str,
        db_id: str,
        db_path: str,
        mode: str,
    ) -> Dict[str, Any]:
        """Normalizes stage outputs into a strictly compliant Contract B response."""
        status = raw["status"]
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid Contract B status: {status!r}")

        syntax_valid, is_read_only_safe, schema_valid, execution_success = STATUS_FLAGS[status]

        if status == "ok":
            raw_rows = raw.get("results_df")
            if isinstance(raw_rows, pd.DataFrame):
                results_df: Optional[pd.DataFrame] = raw_rows.copy()
            elif isinstance(raw_rows, list):
                results_df = pd.DataFrame(raw_rows)
            else:
                results_df = pd.DataFrame()
            explanation: Optional[str] = _ensure_explanation(raw.get("explanation"), results_df)
            error_category: Optional[str] = None
            error_message: Optional[str] = None
            clarification_question: Optional[str] = None
            generated_sql: Optional[str] = raw.get("generated_sql")
        elif status == "ambiguous":
            results_df = None
            explanation = None
            error_category = None
            error_message = None
            clarification_question = (
                raw.get("clarification_question") or "Could you please clarify your question?"
            )
            generated_sql = None
        else:
            results_df = None
            explanation = None
            error_category = status
            error_message = raw.get("error_message") or f"Pipeline stopped with {status}."
            clarification_question = None
            generated_sql = raw.get("generated_sql")

        lat = raw.get("latency_breakdown_ms", {})
        sql_gen_ms = float(lat.get("sql_gen_latency_ms", 0.0))
        val_exec_ms = float(lat.get("validation_exec_latency_ms", 0.0))
        expl_ms = float(lat.get("explanation_latency_ms", 0.0)) if status == "ok" else 0.0
        total_ms = round(sql_gen_ms + val_exec_ms + expl_ms, 2)

        return {
            "question": question,
            "db_id": db_id,
            "db_path": db_path,
            "mode": mode,
            "status": status,
            "generated_sql": generated_sql,
            "clarification_question": clarification_question,
            "syntax_valid": syntax_valid,
            "is_read_only_safe": is_read_only_safe,
            "schema_valid": schema_valid,
            "execution_success": execution_success,
            "error_category": error_category,
            "results_df": results_df,
            "explanation": explanation,
            "latency_breakdown_ms": {
                "sql_gen_latency_ms": sql_gen_ms,
                "validation_exec_latency_ms": val_exec_ms,
                "explanation_latency_ms": expl_ms,
                "total_latency_ms": total_ms,
            },
            "error_message": error_message,
        }

    def _run_full(
        self,
        question: str,
        db_id: str,
        db_path_rel: str,
        db_path_abs: Path,
        mode: str,
        clarification_reply: Optional[str],
    ) -> Dict[str, Any]:
        """Executes schema_loader -> llm_generator -> validator -> executor -> explain_results."""
        # 1. Schema extraction (always populates tables/columns for validator; mode controls prompt detail)
        schema_meta = extract_schema_metadata(db_path_abs, mode=mode)

        # 2. LLM SQL generation / ambiguity detection
        clarify_key = (db_id, mode, question.strip())
        prev_clarification = self._last_clarifications.get(clarify_key) if clarification_reply else None

        gen_res = self.llm_generator.generate_sql(
            question=question,
            db_id=db_id,
            db_path=db_path_abs,
            mode=mode,
            clarification_reply=clarification_reply,
            previous_clarification_question=prev_clarification,
        )
        sql_gen_ms = float(gen_res.get("sql_gen_latency_ms", 0.0))
        gen_status = str(gen_res.get("status", "ok")).strip().lower()
        generated_sql = gen_res.get("generated_sql")

        # Short-circuit on ambiguity (grounded mode only)
        if gen_status == "ambiguous" and mode == "grounded":
            clar_q = gen_res.get("clarification_question") or "Could you please clarify your question?"
            self._last_clarifications[clarify_key] = clar_q
            return self._build_contract_b_response(
                raw={
                    "status": "ambiguous",
                    "generated_sql": None,
                    "clarification_question": clar_q,
                    "latency_breakdown_ms": {
                        "sql_gen_latency_ms": sql_gen_ms,
                        "validation_exec_latency_ms": 0.0,
                        "explanation_latency_ms": 0.0,
                    },
                },
                question=question,
                db_id=db_id,
                db_path=db_path_rel,
                mode=mode,
            )

        # 3 & 4. Validator + Executor timed together as validation_exec_latency_ms (Safeguard #4)
        t_ve = time.perf_counter()
        val_res = validate_sql(generated_sql, schema_meta)

        if val_res["status"] != "ok":
            val_exec_ms = round((time.perf_counter() - t_ve) * 1000, 2)
            return self._build_contract_b_response(
                raw={
                    "status": val_res["status"],
                    "generated_sql": generated_sql,
                    "error_message": val_res["error_message"],
                    "latency_breakdown_ms": {
                        "sql_gen_latency_ms": sql_gen_ms,
                        "validation_exec_latency_ms": val_exec_ms,
                        "explanation_latency_ms": 0.0,
                    },
                },
                question=question,
                db_id=db_id,
                db_path=db_path_rel,
                mode=mode,
            )

        sql_to_run = val_res["normalized_sql"] or generated_sql
        exec_res = execute_query(sql_to_run, db_path_abs, config_path=self.config_path)
        val_exec_ms = round((time.perf_counter() - t_ve) * 1000, 2)

        if not exec_res["execution_success"]:
            return self._build_contract_b_response(
                raw={
                    "status": "execution_error",
                    "generated_sql": sql_to_run,
                    "error_message": exec_res["error_message"],
                    "latency_breakdown_ms": {
                        "sql_gen_latency_ms": sql_gen_ms,
                        "validation_exec_latency_ms": val_exec_ms,
                        "explanation_latency_ms": 0.0,
                    },
                },
                question=question,
                db_id=db_id,
                db_path=db_path_rel,
                mode=mode,
            )

        results_df = exec_res["results_df"]

        # 5. Concise result explanation (only on status == "ok", with template fallback)
        t_expl = time.perf_counter()
        try:
            explanation, expl_ms = self.llm_generator.explain_results(
                question, sql_to_run, results_df
            )
            expl_ms = float(expl_ms)
        except Exception:
            explanation = _fallback_explanation(results_df)
            expl_ms = round((time.perf_counter() - t_expl) * 1000, 2)

        explanation = _ensure_explanation(explanation, results_df)

        return self._build_contract_b_response(
            raw={
                "status": "ok",
                "generated_sql": sql_to_run,
                "results_df": results_df,
                "explanation": explanation,
                "latency_breakdown_ms": {
                    "sql_gen_latency_ms": sql_gen_ms,
                    "validation_exec_latency_ms": val_exec_ms,
                    "explanation_latency_ms": expl_ms,
                },
            },
            question=question,
            db_id=db_id,
            db_path=db_path_rel,
            mode=mode,
        )

    def run(
        self,
        question: str,
        db_id: str,
        mode: str = "grounded",
        clarification_reply: str | None = None,
    ) -> dict:
        """
        Runs the Text-to-SQL pipeline for a single user question.

        Args:
            question: Natural language query string.
            db_id: Allowlisted database identifier from config/experiment_config.yaml.
            mode: One of {"baseline", "grounded_schema", "grounded"}.
            clarification_reply: Optional user follow-up answer after status == "ambiguous".

        Returns:
            Contract B response dictionary.
        """
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must be a non-empty string.")
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode {mode!r}. Expected one of {sorted(VALID_MODES)}.")

        # Strict allowlist resolution (rejects unknown db_id or traversal)
        db_path_rel, db_path_abs = self._resolve_db_paths(db_id)

        if self.use_stub:
            status_key = self._select_stub_fixture(
                question=question,
                mode=mode,
                clarification_reply=clarification_reply,
            )
            raw_fixture = copy.deepcopy(self._fixtures[status_key])
            return self._build_contract_b_response(
                raw=raw_fixture,
                question=question,
                db_id=db_id,
                db_path=db_path_rel,
                mode=mode,
            )

        return self._run_full(
            question=question,
            db_id=db_id,
            db_path_rel=db_path_rel,
            db_path_abs=db_path_abs,
            mode=mode,
            clarification_reply=clarification_reply,
        )
