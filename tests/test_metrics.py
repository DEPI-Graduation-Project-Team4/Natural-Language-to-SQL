"""Tests for Member 4's evaluation code, written before the code (TDD).

Every expected value here was worked out by hand. Classes named
TestProposal... encode rules the team has not agreed yet.
"""
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from src import evaluate as ev

MODES = ["baseline", "grounded_schema", "grounded"]


def df(rows, columns=None):
    return pd.DataFrame(rows, columns=columns)


def item(item_id="q1", gold="SELECT first_name FROM students", ambiguous=False,
         hardness="easy", db_id="university"):
    return {
        "id": item_id,
        "db_id": db_id,
        "db_path": f"data/{db_id}.db",
        "question": f"question {item_id}",
        "gold_sql": None if ambiguous else gold,
        "hardness": None if ambiguous else hardness,
        "sql_components": [],
        "is_ambiguous": ambiguous,
        "ambiguity_category": "underspecified_metric" if ambiguous else None,
        "expected_clarification_points": ["Which metric?"] if ambiguous else [],
    }


# Contract B flags per status: syntax, read-only, schema, execution (plan 6.5)
FLAGS = {
    "ambiguous": (False, False, False, False),
    "syntax_error": (False, False, False, False),
    "security_violation": (True, False, False, False),
    "schema_hallucination_error": (True, True, False, False),
    "execution_error": (True, True, True, False),
    "ok": (True, True, True, True),
}


def response(status="ok", sql="SELECT first_name FROM students", result=None,
             mode="grounded"):
    syntax, safe, schema, executed = FLAGS[status]
    ok = status == "ok"
    ambiguous = status == "ambiguous"
    if ok and result is None:
        result = df([["Ann"]])
    return {
        "question": "q",
        "db_id": "university",
        "db_path": "data/university.db",
        "mode": mode,
        "status": status,
        "generated_sql": None if ambiguous else sql,
        "clarification_question": "Which metric?" if ambiguous else None,
        "syntax_valid": syntax,
        "is_read_only_safe": safe,
        "schema_valid": schema,
        "execution_success": executed,
        "error_category": None if ok or ambiguous else status,
        "results_df": result if ok else None,
        "explanation": "text" if ok else None,
        "latency_breakdown_ms": {
            "sql_gen_latency_ms": 10.0, "validation_exec_latency_ms": 2.0,
            "explanation_latency_ms": 3.0, "total_latency_ms": 15.0,
        },
        "error_message": None if ok or ambiguous else "boom",
    }


class TestExactMatch(unittest.TestCase):
    def test_ignores_case_whitespace_and_semicolon(self):
        self.assertTrue(ev.normalized_exact_match(
            "select  First_Name\nfrom STUDENTS;", "SELECT first_name FROM students"))

    def test_ignores_table_alias_names(self):
        self.assertTrue(ev.normalized_exact_match(
            "SELECT s.first_name FROM students AS s",
            "SELECT x.first_name FROM students x"))

    def test_string_literals_stay_case_sensitive(self):
        self.assertFalse(ev.normalized_exact_match(
            "SELECT first_name FROM students WHERE major = 'cs'",
            "SELECT first_name FROM students WHERE major = 'CS'"))

    def test_different_column_fails(self):
        self.assertFalse(ev.normalized_exact_match(
            "SELECT last_name FROM students", "SELECT first_name FROM students"))


class TestComponentMatch(unittest.TestCase):
    def test_select_and_where_order_do_not_matter(self):
        self.assertTrue(ev.component_match(
            "SELECT last_name, first_name FROM students "
            "WHERE enrollment_year = 2022 AND major = 'CS'",
            "SELECT first_name, last_name FROM students "
            "WHERE major = 'CS' AND enrollment_year = 2022"))

    def test_alias_resolves_to_base_table(self):
        self.assertTrue(ev.component_match(
            "SELECT a.course_name FROM courses a "
            "JOIN enrollments b ON a.course_id = b.course_id",
            "SELECT courses.course_name FROM courses "
            "JOIN enrollments ON courses.course_id = enrollments.course_id"))

    def test_missing_group_by_fails(self):
        self.assertFalse(ev.component_match(
            "SELECT COUNT(*) FROM courses",
            "SELECT COUNT(*) FROM courses GROUP BY department"))

    def test_sort_direction_matters(self):
        self.assertFalse(ev.component_match(
            "SELECT course_name FROM courses ORDER BY credits ASC",
            "SELECT course_name FROM courses ORDER BY credits DESC"))

    def test_different_set_operator_fails(self):
        self.assertFalse(ev.component_match(
            "SELECT student_id FROM students UNION SELECT student_id FROM enrollments",
            "SELECT student_id FROM students EXCEPT SELECT student_id FROM enrollments"))


class TestExecutionMatch(unittest.TestCase):
    UNORDERED = "SELECT first_name FROM students"
    ORDERED = "SELECT first_name FROM students ORDER BY first_name"

    def check(self, predicted, gold, sql=UNORDERED):
        return ev.execution_match(predicted, gold, sql)

    def test_column_names_ignored(self):
        self.assertTrue(self.check(df([[1]], ["a"]), df([[1]], ["b"])))

    def test_float_within_tolerance(self):
        self.assertTrue(self.check(df([[85.0000001]]), df([[85.0]])))

    def test_float_outside_tolerance(self):
        self.assertFalse(self.check(df([[85.001]]), df([[85.0]])))

    def test_integer_equals_same_float(self):
        self.assertTrue(self.check(df([[3]]), df([[3.0]])))

    def test_none_equals_nan(self):
        self.assertTrue(self.check(
            df([[None]]).astype(object), df([[float("nan")]])))

    def test_null_is_not_zero(self):
        self.assertFalse(self.check(df([[None]]), df([[0]])))

    def test_row_order_ignored_without_order_by(self):
        self.assertTrue(self.check(df([["b"], ["a"]]), df([["a"], ["b"]])))

    def test_row_order_matters_with_order_by(self):
        self.assertFalse(self.check(
            df([["b"], ["a"]]), df([["a"], ["b"]]), self.ORDERED))

    def test_order_by_inside_subquery_does_not_force_order(self):
        sql = ("SELECT first_name FROM students WHERE student_id IN "
               "(SELECT student_id FROM enrollments ORDER BY year LIMIT 2)")
        self.assertTrue(self.check(df([["b"], ["a"]]), df([["a"], ["b"]]), sql))

    def test_duplicates_are_counted(self):
        self.assertFalse(self.check(
            df([["a"], ["a"], ["b"]]), df([["a"], ["b"], ["b"]])))

    def test_missing_row_fails(self):
        self.assertFalse(self.check(df([["a"]]), df([["a"], ["a"]])))

    def test_no_result_fails(self):
        self.assertFalse(self.check(None, df([["a"]])))


class TestScoreItem(unittest.TestCase):
    def test_correct_answer(self):
        v = ev.score_item(item(), response(), df([["Ann"]]))
        self.assertEqual(v["outcome"], "answerable")
        for key in ("syntax_valid", "schema_valid", "execution_success",
                    "exact_match", "em", "ex"):
            self.assertTrue(v[key], key)

    def test_results_can_match_when_clauses_differ(self):
        r = response(sql="SELECT first_name FROM students WHERE 1 = 1")
        v = ev.score_item(item(), r, df([["Ann"]]))
        self.assertTrue(v["ex"])
        self.assertFalse(v["em"])

    def test_failed_sql_scores_nothing_downstream(self):
        r = response("schema_hallucination_error", sql="SELECT nope FROM students")
        v = ev.score_item(item(), r, df([["Ann"]]))
        self.assertTrue(v["syntax_valid"])
        for key in ("schema_valid", "execution_success", "em", "ex"):
            self.assertFalse(v[key], key)

    def test_ambiguous_detected(self):
        v = ev.score_item(item(ambiguous=True), response("ambiguous"), None)
        self.assertEqual(v["outcome"], "true_positive")

    def test_ambiguous_answered_with_sql_is_missed(self):
        v = ev.score_item(item(ambiguous=True), response(), None)
        self.assertEqual(v["outcome"], "false_negative")

    def test_ambiguous_answered_with_broken_sql_is_still_missed(self):
        v = ev.score_item(item(ambiguous=True), response("syntax_error"), None)
        self.assertEqual(v["outcome"], "false_negative")


def verdict(outcome="answerable", good=True, **extra):
    base = {"outcome": outcome, "is_ambiguous": outcome in
            ("true_positive", "false_negative")}
    for key in ("syntax_valid", "schema_valid", "execution_success",
                "exact_match", "em", "ex"):
        base[key] = good and outcome == "answerable"
    base.update(extra)
    return base


class TestSuiteA(unittest.TestCase):
    def test_counts_answerable_items_only(self):
        verdicts = [verdict(), verdict(), verdict(good=False),
                    verdict("true_positive")]
        self.assertEqual(ev.suite_a(verdicts)["ex"], (2, 3))
        self.assertEqual(ev.suite_a(verdicts)["syntax_validity"], (2, 3))


class TestSuiteB(unittest.TestCase):
    def test_precision_recall_f1_and_false_abstention(self):
        verdicts = ([verdict("true_positive")] * 6 + [verdict("false_negative")] * 2
                    + [verdict("false_abstention")] * 2 + [verdict()] * 30)
        b = ev.suite_b(verdicts, "grounded")
        self.assertEqual((b["tp"], b["fp"], b["fn"]), (6, 2, 2))
        self.assertAlmostEqual(b["precision"], 0.75)
        self.assertAlmostEqual(b["recall"], 0.75)
        self.assertAlmostEqual(b["f1"], 0.75)
        self.assertAlmostEqual(b["false_abstention_rate"], 2 / 32)

    def test_never_asking_gives_zero_recall_without_crashing(self):
        b = ev.suite_b([verdict("false_negative"), verdict()], "grounded")
        self.assertIsNone(b["precision"])
        self.assertEqual(b["recall"], 0.0)
        self.assertEqual(b["f1"], 0.0)

    def test_other_modes_get_reference_row(self):
        for mode in ("baseline", "grounded_schema"):
            b = ev.suite_b([verdict("false_negative"), verdict()], mode)
            self.assertEqual(b["label"], "never abstains")
            self.assertEqual(b["recall"], 0.0)
            self.assertEqual(b["false_abstention_rate"], 0.0)
            self.assertIsNone(b["precision"])
            self.assertIsNone(b["f1"])


class TestReportingHelpers(unittest.TestCase):
    def test_rate_shows_count_and_percent(self):
        self.assertEqual(ev.format_rate(24, 32), "24/32 (75.0%)")

    def test_rate_with_no_items(self):
        self.assertEqual(ev.format_rate(0, 0), "0/0 (n/a)")

    def test_grouping(self):
        verdicts = [verdict(mode="baseline", hardness="easy"),
                    verdict(mode="baseline", hardness="hard"),
                    verdict(mode="grounded", hardness="easy")]
        groups = ev.group_verdicts(verdicts, ["mode", "hardness"])
        self.assertEqual(len(groups), 3)
        self.assertEqual(len(groups[("baseline", "easy")]), 1)

    def test_run_metadata_has_required_fields(self):
        meta = ev.build_run_metadata("abc", "model-x", 42, "deadbeef")
        for key, value in (("config_hash", "abc"), ("model_id", "model-x"),
                           ("seed", 42), ("git_commit", "deadbeef")):
            self.assertEqual(meta[key], value)
        self.assertTrue(meta["timestamp"])


class FakePipeline:
    """Stands in for M5's pipeline and records every call."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = set(fail_on)

    def run(self, question, db_id, mode="grounded",
            clarification_reply=None, history=None):
        self.calls.append((question, mode))
        if question in self.fail_on:
            raise RuntimeError("API down")
        return response(mode=mode)


class TestRunner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.checkpoint = Path(tmp.name) / "checkpoint"
        self.items = [item("q1"), item("q2")]

    def run_eval(self, pipeline, config_hash="h1"):
        return ev.run_evaluation(pipeline, self.items, MODES,
                                 self.checkpoint, config_hash)

    def test_runs_every_item_in_every_mode(self):
        pipeline = FakePipeline()
        self.assertEqual(len(self.run_eval(pipeline)), 6)
        self.assertEqual(len(pipeline.calls), 6)

    def test_resume_does_not_call_again(self):
        self.run_eval(FakePipeline())
        second = FakePipeline()
        records = self.run_eval(second)
        self.assertEqual(second.calls, [])
        self.assertEqual(len(records), 6)
        self.assertTrue(ev.execution_match(
            records[0]["response"]["results_df"], df([["Ann"]]),
            "SELECT first_name FROM students"))

    def test_one_crash_does_not_stop_the_run(self):
        records = self.run_eval(FakePipeline(fail_on={"question q1"}))
        self.assertEqual(len(records), 6)
        crashed = [r for r in records if r.get("run_error")]
        self.assertEqual(len(crashed), 3)

    def test_resume_retries_only_crashed_items(self):
        self.run_eval(FakePipeline(fail_on={"question q1"}))
        second = FakePipeline()
        self.run_eval(second)
        self.assertEqual({q for q, _ in second.calls}, {"question q1"})
        self.assertEqual(len(second.calls), 3)

    def test_changed_config_invalidates_checkpoint(self):
        self.run_eval(FakePipeline())
        second = FakePipeline()
        self.run_eval(second, config_hash="h2")
        self.assertEqual(len(second.calls), 6)


# ---------------------------------------------------------------------------
# Rules below are proposals. Change them once the team decides.
# ---------------------------------------------------------------------------

class TestProposalMatching(unittest.TestCase):
    def test_column_order_matters_in_results(self):
        self.assertFalse(ev.execution_match(
            df([["Lee", "Ann"]]), df([["Ann", "Lee"]]),
            "SELECT first_name, last_name FROM students"))

    def test_different_filter_value_fails_component_match(self):
        self.assertFalse(ev.component_match(
            "SELECT first_name FROM students WHERE enrollment_year = 2021",
            "SELECT first_name FROM students WHERE enrollment_year = 2022"))


class TestProposalAbstention(unittest.TestCase):
    def test_wrong_abstention_fails_suite_a(self):
        v = ev.score_item(item(), response("ambiguous"), df([["Ann"]]))
        self.assertEqual(v["outcome"], "false_abstention")
        self.assertFalse(v["syntax_valid"])
        self.assertFalse(v["ex"])
        self.assertEqual(ev.suite_a([v, verdict()])["ex"], (1, 2))


class TestProposalClarification(unittest.TestCase):
    def test_agreeing_reviewers(self):
        self.assertEqual(ev.clarification_relevance(1, 1), 1)
        self.assertEqual(ev.clarification_relevance(0, 0), 0)

    def test_third_reviewer_breaks_tie(self):
        self.assertEqual(ev.clarification_relevance(1, 0, tiebreak=0), 0)

    def test_disagreement_without_tiebreak_is_an_error(self):
        with self.assertRaises(ValueError):
            ev.clarification_relevance(1, 0)


class TestProposalLatency(unittest.TestCase):
    @staticmethod
    def record(ms, cached=False):
        return {"latency_breakdown_ms": {"total_latency_ms": ms}, "cache_hit": cached}

    # The team's cache replays each answer's original API time, so cached
    # answers stay in the latency figures unless exclusion is requested.
    def test_mean_and_nearest_rank_p95(self):
        records = [self.record(float(i)) for i in range(1, 101)]
        s = ev.latency_summary(records, "total_latency_ms")
        self.assertEqual(s["n"], 100)
        self.assertAlmostEqual(s["mean"], 50.5)
        self.assertAlmostEqual(s["p95"], 95.0)

    def test_cached_answers_kept_by_default(self):
        records = [self.record(10.0), self.record(30.0, cached=True)]
        self.assertEqual(ev.latency_summary(records, "total_latency_ms")["n"], 2)

    def test_cached_answers_can_be_excluded(self):
        records = [self.record(float(i)) for i in range(1, 101)]
        records.append(self.record(0.0, cached=True))
        s = ev.latency_summary(records, "total_latency_ms", exclude_cached=True)
        self.assertEqual(s["n"], 100)
        self.assertAlmostEqual(s["mean"], 50.5)

    def test_only_cache_hits_excluded(self):
        s = ev.latency_summary([self.record(0.0, True)], "total_latency_ms",
                               exclude_cached=True)
        self.assertEqual(s, {"n": 0, "mean": None, "p95": None})

    def test_no_records(self):
        self.assertEqual(ev.latency_summary([], "total_latency_ms"),
                         {"n": 0, "mean": None, "p95": None})


class TestProposalErrorCategories(unittest.TestCase):
    GOLD = ("SELECT c.course_name FROM courses c JOIN enrollments e "
            "ON c.course_id = e.course_id")

    def category(self, resp, gold_item=None, gold_df=None):
        gold_item = gold_item or item()
        if gold_df is None:
            gold_df = df([["Ann"]])
        v = ev.score_item(gold_item, resp, gold_df)
        return ev.categorize_failure(gold_item, resp, v)

    def test_correct_answer_has_no_category(self):
        self.assertIsNone(self.category(response()))

    def test_status_failures(self):
        for status, expected in (
                ("syntax_error", "syntax"),
                ("security_violation", "security"),
                ("schema_hallucination_error", "schema_hallucination"),
                ("execution_error", "execution_error")):
            with self.subTest(status=status):
                self.assertEqual(self.category(response(status)), expected)

    def test_abstention_failures(self):
        self.assertEqual(self.category(response("ambiguous")), "false_abstention")
        self.assertEqual(
            self.category(response(), item(ambiguous=True)), "ambiguity_failure")

    def test_wrong_join(self):
        bad = response(sql="SELECT c.course_name FROM courses c JOIN enrollments e "
                           "ON c.course_id = e.student_id", result=df([["x"]]))
        self.assertEqual(self.category(bad, item(gold=self.GOLD)), "join_path")

    def test_wrong_aggregation(self):
        bad = response(sql="SELECT SUM(credits) FROM courses", result=df([[9]]))
        gold = item(gold="SELECT AVG(credits) FROM courses")
        self.assertEqual(
            self.category(bad, gold, df([[3]])), "aggregation_grouping")

    def test_missing_aggregate_column_is_a_projection_problem(self):
        gold = item(gold="SELECT department, AVG(credits) FROM courses "
                         "GROUP BY department HAVING AVG(credits) >= 3")
        bad = response(sql="SELECT department FROM courses "
                           "GROUP BY department HAVING AVG(credits) >= 3",
                       result=df([["CS"]]))
        self.assertEqual(self.category(bad, gold, df([["CS", 3.5]])),
                         "projection_mismatch")

    def test_missing_plain_column_is_a_projection_problem(self):
        gold = item(gold="SELECT first_name, last_name FROM students")
        bad = response(sql="SELECT first_name FROM students", result=df([["Ann"]]))
        self.assertEqual(self.category(bad, gold, df([["Ann", "Lee"]])),
                         "projection_mismatch")

    def test_wrong_filter(self):
        bad = response(sql="SELECT first_name FROM students WHERE major = 'EE'",
                       result=df([["Bob"]]))
        gold = item(gold="SELECT first_name FROM students WHERE major = 'CS'")
        self.assertEqual(self.category(bad, gold), "filtering_sorting")

    def test_wrong_set_operation(self):
        bad = response(sql="SELECT student_id FROM students UNION "
                           "SELECT student_id FROM enrollments", result=df([[1]]))
        gold = item(gold="SELECT student_id FROM students EXCEPT "
                         "SELECT student_id FROM enrollments")
        self.assertEqual(self.category(bad, gold, df([[2]])), "subquery_setop")


if __name__ == "__main__":
    unittest.main()
