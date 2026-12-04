"""
Contract B, Frozen Signature, Full Pipeline & Allowlist Tests (Member 5).

Verifies:
- Frozen TextToSQLPipeline.run(question, db_id, mode="grounded", clarification_reply=None) signature
- Exact Contract B response keys, types, and latency breakdown shape on BOTH stub & full pipeline
- Section 6.5 status/flag matrix across all 6 statuses on BOTH stub & full pipeline
- error_category == None on "ok" & "ambiguous", and == status on failure statuses
- Non-empty explanation on "ok" (including template fallback & explainer exception fallback)
- explanation_latency_ms == 0.0 whenever status != "ok"
- Strict allowlist rejection of unknown db_id and path traversal (pipeline & executor)
- Multi-turn clarification_reply propagation (including previous_clarification_question)
- LLMGenerator cache latency replay & cache_hits counter (v3.1 Safeguard #4)
- Read-only enforcement & row cap in src/executor.py
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd
import pytest

from src.executor import execute_query, is_allowed_db_path, resolve_allowed_db_path
from src.llm_generator import LLMGenerator
from src.pipeline import STATUS_FLAGS, TextToSQLPipeline, _ensure_explanation

PROJECT_DIR = Path(__file__).resolve().parent.parent
FIXTURES_PATH = PROJECT_DIR / "tests" / "fixtures" / "mock_responses.json"

EXPECTED_CONTRACT_B_KEYS = {
    "question",
    "db_id",
    "db_path",
    "mode",
    "status",
    "generated_sql",
    "clarification_question",
    "syntax_valid",
    "is_read_only_safe",
    "schema_valid",
    "execution_success",
    "error_category",
    "results_df",
    "explanation",
    "latency_breakdown_ms",
    "error_message",
}

EXPECTED_LATENCY_KEYS = {
    "sql_gen_latency_ms",
    "validation_exec_latency_ms",
    "explanation_latency_ms",
    "total_latency_ms",
}


class _FakeLLMGenerator:
    """Deterministic fake LLM for testing the FULL pipeline (real schema/validator/executor)."""

    def __init__(
        self,
        responses: Dict[str, Dict[str, Any]],
        explain_mode: str = "normal",
    ) -> None:
        self.responses = responses
        self.explain_mode = explain_mode
        self.cache_hits = 0
        self.last_call: Dict[str, Any] = {}

    def generate_sql(
        self,
        question: str,
        db_id: str,
        db_path: str | Path,
        mode: str = "grounded",
        clarification_reply: Optional[str] = None,
        previous_clarification_question: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.last_call = {
            "question": question,
            "db_id": db_id,
            "mode": mode,
            "clarification_reply": clarification_reply,
            "previous_clarification_question": previous_clarification_question,
        }
        if clarification_reply and f"{question}__clarified" in self.responses:
            return dict(self.responses[f"{question}__clarified"])
        return dict(self.responses[question])

    def explain_results(
        self,
        question: str,
        generated_sql: str,
        results: Any,
    ) -> Tuple[str, float]:
        if self.explain_mode == "raise":
            raise RuntimeError("Simulated explainer outage")
        if self.explain_mode == "blank":
            return "   ", 12.5
        return f"Returned {len(results)} row(s) for your query.", 25.0


@pytest.fixture(scope="module")
def stub_pipeline() -> TextToSQLPipeline:
    return TextToSQLPipeline(use_stub=True)


@pytest.fixture(scope="module")
def raw_fixtures() -> dict:
    return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))


def _assert_contract_b_invariants(resp: dict, expected_status: str) -> None:
    assert set(resp.keys()) == EXPECTED_CONTRACT_B_KEYS
    assert resp["status"] == expected_status

    expected_flags = STATUS_FLAGS[expected_status]
    actual_flags = (
        resp["syntax_valid"],
        resp["is_read_only_safe"],
        resp["schema_valid"],
        resp["execution_success"],
    )
    assert actual_flags == expected_flags
    assert all(isinstance(v, bool) for v in actual_flags)

    lat = resp["latency_breakdown_ms"]
    assert isinstance(lat, dict)
    assert set(lat.keys()) == EXPECTED_LATENCY_KEYS
    for k, val in lat.items():
        assert isinstance(val, float), f"{k} must be float"
        assert val >= 0.0

    if expected_status == "ok":
        assert resp["error_category"] is None
        assert resp["error_message"] is None
        assert resp["clarification_question"] is None
        assert isinstance(resp["generated_sql"], str) and resp["generated_sql"].strip()
        assert isinstance(resp["results_df"], pd.DataFrame)
        assert isinstance(resp["explanation"], str) and resp["explanation"].strip()
    elif expected_status == "ambiguous":
        assert resp["error_category"] is None
        assert resp["error_message"] is None
        assert resp["generated_sql"] is None
        assert (
            isinstance(resp["clarification_question"], str)
            and resp["clarification_question"].strip()
        )
        assert resp["results_df"] is None
        assert resp["explanation"] is None
        assert lat["explanation_latency_ms"] == 0.0
    else:
        assert resp["error_category"] == expected_status
        assert isinstance(resp["error_message"], str) and resp["error_message"].strip()
        assert resp["clarification_question"] is None
        assert resp["results_df"] is None
        assert resp["explanation"] is None
        assert lat["explanation_latency_ms"] == 0.0


# ---------------------------------------------------------------------------
# 1. Frozen Signature & Stub Contract Tests
# ---------------------------------------------------------------------------


def test_frozen_pipeline_run_signature() -> None:
    sig = inspect.signature(TextToSQLPipeline.run)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == [
        "self",
        "question",
        "db_id",
        "mode",
        "clarification_reply",
    ]
    assert sig.parameters["mode"].default == "grounded"
    assert sig.parameters["clarification_reply"].default is None


@pytest.mark.parametrize(
    "status_key",
    [
        "ok",
        "ambiguous",
        "syntax_error",
        "security_violation",
        "schema_hallucination_error",
        "execution_error",
    ],
)
def test_stub_all_six_statuses_match_contract_b(
    stub_pipeline: TextToSQLPipeline,
    raw_fixtures: dict,
    status_key: str,
) -> None:
    fixture_item = raw_fixtures[status_key]
    resp = stub_pipeline.run(
        question=fixture_item["question"],
        db_id=fixture_item["db_id"],
        mode=fixture_item["mode"],
    )
    _assert_contract_b_invariants(resp, expected_status=status_key)
    assert resp["question"] == fixture_item["question"]
    assert resp["db_id"] == fixture_item["db_id"]
    assert resp["mode"] == fixture_item["mode"]


@pytest.mark.parametrize("db_id", ["university", "concert_singer", "pets_1", "car_1"])
def test_allowlisted_db_ids_accepted(stub_pipeline: TextToSQLPipeline, db_id: str) -> None:
    resp = stub_pipeline.run(question="Count all records.", db_id=db_id, mode="grounded")
    _assert_contract_b_invariants(resp, expected_status="ok")
    assert resp["db_id"] == db_id
    assert db_id in resp["db_path"]


@pytest.mark.parametrize(
    "bad_db_id",
    [
        "unknown_db",
        "flight_2",
        "world_1",
        "../university",
        "data/university.db",
        "",
    ],
)
def test_unknown_or_traversal_db_id_rejected(
    stub_pipeline: TextToSQLPipeline,
    bad_db_id: str,
) -> None:
    with pytest.raises(ValueError):
        stub_pipeline.run(question="List students.", db_id=bad_db_id, mode="grounded")


def test_invalid_mode_rejected(stub_pipeline: TextToSQLPipeline) -> None:
    with pytest.raises(ValueError):
        stub_pipeline.run(question="List students.", db_id="university", mode="unsupported_mode")


@pytest.mark.parametrize("mode", ["baseline", "grounded_schema"])
def test_non_abstaining_modes_never_return_ambiguous(
    stub_pipeline: TextToSQLPipeline,
    raw_fixtures: dict,
    mode: str,
) -> None:
    ambiguous_q = raw_fixtures["ambiguous"]["question"]
    resp = stub_pipeline.run(question=ambiguous_q, db_id="university", mode=mode)
    assert resp["status"] != "ambiguous"
    _assert_contract_b_invariants(resp, expected_status="ok")


def test_stub_multi_turn_clarification_reply_resolves_ambiguous(
    stub_pipeline: TextToSQLPipeline,
    raw_fixtures: dict,
) -> None:
    ambiguous_q = raw_fixtures["ambiguous"]["question"]
    first = stub_pipeline.run(question=ambiguous_q, db_id="university", mode="grounded")
    _assert_contract_b_invariants(first, expected_status="ambiguous")

    second = stub_pipeline.run(
        question=ambiguous_q,
        db_id="university",
        mode="grounded",
        clarification_reply="Top 5 students by highest average grade.",
    )
    _assert_contract_b_invariants(second, expected_status="ok")


def test_explanation_fallback_guarantees_non_empty_on_ok(
    stub_pipeline: TextToSQLPipeline,
    raw_fixtures: dict,
) -> None:
    assert _ensure_explanation(None, pd.DataFrame([{"a": 1}])).strip() != ""
    assert _ensure_explanation("   ", pd.DataFrame()).strip() != ""

    raw_ok = dict(raw_fixtures["ok"])
    raw_ok["explanation"] = ""
    built = stub_pipeline._build_contract_b_response(
        raw=raw_ok,
        question=raw_ok["question"],
        db_id="university",
        db_path="data/university.db",
        mode="grounded",
    )
    _assert_contract_b_invariants(built, expected_status="ok")
    assert len(built["explanation"].strip()) > 0


# ---------------------------------------------------------------------------
# 2. Full End-to-End Pipeline Tests (real schema_loader -> validator -> executor)
# ---------------------------------------------------------------------------


def test_full_pipeline_all_six_statuses_end_to_end() -> None:
    fake_llm = _FakeLLMGenerator(
        responses={
            "ok_q": {
                "status": "ok",
                "generated_sql": (
                    "SELECT s.department, AVG(g.grade) AS avg_grade "
                    "FROM students s "
                    "JOIN enrollments e ON s.student_id = e.student_id "
                    "JOIN grades g ON e.enrollment_id = g.enrollment_id "
                    "GROUP BY s.department HAVING AVG(g.grade) > 85;"
                ),
                "clarification_question": None,
                "sql_gen_latency_ms": 110.5,
            },
            "amb_q": {
                "status": "ambiguous",
                "generated_sql": None,
                "clarification_question": "Define 'best' (average grade or credits)?",
                "sql_gen_latency_ms": 95.0,
            },
            "amb_q__clarified": {
                "status": "ok",
                "generated_sql": "SELECT student_id, name FROM students ORDER BY age DESC LIMIT 3;",
                "clarification_question": None,
                "sql_gen_latency_ms": 105.0,
            },
            "syn_q": {
                "status": "ok",
                "generated_sql": "SELECT name FROM students WHERE (department = 'Physics'",
                "clarification_question": None,
                "sql_gen_latency_ms": 80.0,
            },
            "sec_q": {
                "status": "ok",
                "generated_sql": "SELECT 1; DROP TABLE students;",
                "clarification_question": None,
                "sql_gen_latency_ms": 75.0,
            },
            "catalog_q": {
                "status": "ok",
                "generated_sql": "SELECT * FROM sqlite_master;",
                "clarification_question": None,
                "sql_gen_latency_ms": 70.0,
            },
            "schema_q": {
                "status": "ok",
                "generated_sql": "SELECT name, gpa FROM students;",
                "clarification_question": None,
                "sql_gen_latency_ms": 85.0,
            },
            "exec_q": {
                "status": "ok",
                "generated_sql": "SELECT STDDEV(grade) FROM grades;",
                "clarification_question": None,
                "sql_gen_latency_ms": 90.0,
            },
        }
    )

    pipe = TextToSQLPipeline(use_stub=False, llm_generator=fake_llm)

    # 1. ok
    r_ok = pipe.run("ok_q", "university", mode="grounded")
    _assert_contract_b_invariants(r_ok, "ok")
    assert len(r_ok["results_df"]) >= 1
    assert r_ok["latency_breakdown_ms"]["validation_exec_latency_ms"] >= 0.0
    assert r_ok["latency_breakdown_ms"]["explanation_latency_ms"] > 0.0

    # 2. ambiguous + multi-turn clarification_reply
    r_amb = pipe.run("amb_q", "university", mode="grounded")
    _assert_contract_b_invariants(r_amb, "ambiguous")
    assert r_amb["latency_breakdown_ms"]["validation_exec_latency_ms"] == 0.0

    r_clar = pipe.run(
        "amb_q",
        "university",
        mode="grounded",
        clarification_reply="Top 3 oldest students.",
    )
    _assert_contract_b_invariants(r_clar, "ok")
    assert len(r_clar["results_df"]) == 3
    assert (
        fake_llm.last_call["previous_clarification_question"]
        == "Define 'best' (average grade or credits)?"
    )

    # 3. syntax_error
    r_syn = pipe.run("syn_q", "university", mode="baseline")
    _assert_contract_b_invariants(r_syn, "syntax_error")

    # 4. security_violation (multi-stmt & sqlite_master)
    r_sec = pipe.run("sec_q", "university", mode="grounded_schema")
    _assert_contract_b_invariants(r_sec, "security_violation")

    r_cat = pipe.run("catalog_q", "university", mode="grounded")
    _assert_contract_b_invariants(r_cat, "security_violation")

    # 5. schema_hallucination_error
    r_sch = pipe.run("schema_q", "university", mode="baseline")
    _assert_contract_b_invariants(r_sch, "schema_hallucination_error")

    # 6. execution_error
    r_exe = pipe.run("exec_q", "university", mode="grounded_schema")
    _assert_contract_b_invariants(r_exe, "execution_error")


@pytest.mark.parametrize(
    "db_id,sql",
    [
        ("concert_singer", "SELECT Name, Country FROM singer WHERE Age > 30;"),
        ("pets_1", "SELECT Fname, LName FROM Student WHERE Age >= 22;"),
        ("car_1", "SELECT ContId, Continent FROM continents;"),
    ],
)
def test_full_pipeline_cross_domain_spider_dbs(db_id: str, sql: str) -> None:
    fake_llm = _FakeLLMGenerator(
        responses={
            "q": {
                "status": "ok",
                "generated_sql": sql,
                "clarification_question": None,
                "sql_gen_latency_ms": 120.0,
            }
        }
    )
    pipe = TextToSQLPipeline(use_stub=False, llm_generator=fake_llm)
    resp = pipe.run("q", db_id, mode="grounded_schema")
    _assert_contract_b_invariants(resp, "ok")
    assert resp["db_id"] == db_id
    assert len(resp["results_df"]) >= 1


@pytest.mark.parametrize("explain_mode", ["raise", "blank"])
def test_full_pipeline_explainer_fallback_never_returns_empty(explain_mode: str) -> None:
    fake_llm = _FakeLLMGenerator(
        responses={
            "q": {
                "status": "ok",
                "generated_sql": "SELECT COUNT(*) AS cnt FROM students;",
                "clarification_question": None,
                "sql_gen_latency_ms": 50.0,
            }
        },
        explain_mode=explain_mode,
    )
    pipe = TextToSQLPipeline(use_stub=False, llm_generator=fake_llm)
    resp = pipe.run("q", "university", mode="grounded")
    _assert_contract_b_invariants(resp, "ok")
    assert isinstance(resp["explanation"], str) and len(resp["explanation"].strip()) > 0


def test_llm_generator_cache_replays_original_latency_and_counts_hits(tmp_path: Path) -> None:
    cache_file = tmp_path / "test_cache.json"
    gen = LLMGenerator("config/experiment_config.yaml")
    gen.cache_path = cache_file
    gen._disk_cache = {}
    gen.cache_hits = 0

    # Pre-seed a cache entry with a distinctive original API latency (347.89 ms)
    import hashlib

    q = "Count all students."
    mode = "grounded"
    db_id = "university"
    key = hashlib.sha256(
        f"{gen.model_id}|{gen.temperature}|{mode}|{db_id}|{q}|None|None".encode("utf-8")
    ).hexdigest()
    gen._disk_cache[key] = {
        "status": "ok",
        "generated_sql": "SELECT COUNT(*) FROM students;",
        "clarification_question": None,
        "sql_gen_latency_ms": 347.89,
    }

    res = gen.generate_sql(q, db_id, resolve_allowed_db_path(db_id), mode=mode)
    assert res["status"] == "ok"
    assert res["sql_gen_latency_ms"] == 347.89
    assert res["cache_hit"] is True
    assert gen.cache_hits == 1


# ---------------------------------------------------------------------------
# 3. Executor Allowlist, Read-Only & Row Cap Tests
# ---------------------------------------------------------------------------


def test_executor_allowlist_readonly_and_row_cap() -> None:
    univ_path = resolve_allowed_db_path("university")
    assert is_allowed_db_path(univ_path)
    assert not is_allowed_db_path(
        PROJECT_DIR / "data" / "spider_dbs" / "flight_2" / "flight_2.sqlite"
    )
    assert not is_allowed_db_path("../university.db")

    with pytest.raises(ValueError):
        execute_query("SELECT 1;", PROJECT_DIR / "data" / "nonexistent_secret.db")

    res = execute_query("SELECT student_id, name FROM students ORDER BY student_id;", univ_path)
    assert res["execution_success"] is True
    assert res["error_category"] is None
    assert isinstance(res["results_df"], pd.DataFrame)
    assert len(res["results_df"]) == 35
    assert res["truncated"] is False

    capped = execute_query("SELECT student_id, name FROM students;", univ_path, max_rows=5)
    assert capped["execution_success"] is True
    assert len(capped["results_df"]) == 5
    assert capped["truncated"] is True

    write_res = execute_query("DELETE FROM students WHERE student_id = 1;", univ_path)
    assert write_res["execution_success"] is False
    assert write_res["error_category"] == "execution_error"
    assert write_res["results_df"] is None
