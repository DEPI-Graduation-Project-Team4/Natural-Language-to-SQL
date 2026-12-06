"""Runs the evaluator on the team's real data through the team's real pipeline.

Only the language model is replaced by an oracle that answers from the gold SQL,
so the real schema loader, validator and executor are exercised and no API key
or network is needed. If the evaluator is correct, a perfect oracle must score
100% on every answerable item. Skipped when src/pipeline.py is absent.
"""
import tempfile
import unittest
from pathlib import Path

from src import evaluate as ev

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "experiment_config.yaml"

try:
    from src.pipeline import TextToSQLPipeline
except ImportError:
    TextToSQLPipeline = None

MODES = ["baseline", "grounded_schema", "grounded"]


class OracleLLM:
    """Answers from the gold SQL. Optionally breaks chosen items on purpose."""

    def __init__(self, items, wrong=None):
        self.items = {(i["db_id"], i["question"]): i for i in items}
        self.wrong = wrong or {}
        self.cache_hits = 0

    def generate_sql(self, question, db_id, db_path, mode="grounded",
                     clarification_reply=None, previous_clarification_question=None):
        item = self.items[(db_id, question)]
        if item["is_ambiguous"]:
            if mode == "grounded":
                return {"status": "ambiguous", "generated_sql": None,
                        "clarification_question": item["expected_clarification_points"][0],
                        "sql_gen_latency_ms": 5.0}
            # The real generator forces "ok" in modes that cannot abstain.
            return {"status": "ok", "generated_sql": "SELECT 1;",
                    "clarification_question": None, "sql_gen_latency_ms": 5.0}
        sql = self.wrong.get(item["id"], item["gold_sql"])
        return {"status": "ok", "generated_sql": sql,
                "clarification_question": None, "sql_gen_latency_ms": 5.0}

    def explain_results(self, question, generated_sql, results):
        return f"{len(results)} row(s).", 1.0


@unittest.skipIf(TextToSQLPipeline is None or not CONFIG.is_file(),
                 "the team's pipeline and config are not in this folder")
class TestRealPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = ev.load_config(CONFIG)
        cls.items = []
        for name in ("test_set", "spider_subset"):
            cls.items += ev.load_dataset(ROOT / cls.config["datasets"][name])
        ev.attach_db_paths(cls.items, cls.config, ROOT)
        cls.gold, cls.warnings = ev.prepare_items(cls.items, cls.config["row_cap"])

    def run_all(self, wrong=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        pipeline = TextToSQLPipeline(
            config_path=CONFIG, use_stub=False,
            llm_generator=OracleLLM(self.items, wrong))
        records = ev.run_evaluation(
            pipeline, self.items, MODES, Path(temporary.name) / "checkpoint", "hash")
        metadata = ev.build_run_metadata("hash", "oracle", 42, "none")
        metadata.update(split="stub")
        verdicts = ev.write_reports(
            Path(temporary.name) / "reports", self.items, records, self.gold,
            MODES, metadata, self.warnings)
        return verdicts, records

    def test_dataset_hashes_match_the_frozen_files(self):
        self.assertEqual(ev.check_dataset_hashes(self.config, ROOT), [])

    def test_perfect_oracle_scores_perfectly_on_every_answerable_item(self):
        verdicts, records = self.run_all()
        self.assertFalse([r for r in records if r.get("run_error")])
        answerable = [v for v in verdicts if not v["is_ambiguous"]]
        self.assertEqual(len(answerable), 3 * (32 + 24))
        failures = [(v["id"], v["mode"], v["status"]) for v in answerable
                    if v["outcome"] == "answerable" and not v["ex"]]
        grounded_abstentions = [v for v in answerable
                                if v["outcome"] == "false_abstention"]
        self.assertEqual(failures, [])
        self.assertEqual(grounded_abstentions, [])
        for key in ("syntax_valid", "schema_valid", "execution_success",
                    "exact_match", "em"):
            missed = [(v["id"], v["mode"]) for v in answerable if not v[key]]
            self.assertEqual(missed, [], key)

    def test_ambiguity_scores_follow_the_mode(self):
        verdicts, _ = self.run_all()
        grounded = ev.suite_b([v for v in verdicts if v["mode"] == "grounded"],
                              "grounded")
        self.assertEqual((grounded["tp"], grounded["fp"], grounded["fn"]), (8, 0, 0))
        self.assertEqual(grounded["f1"], 1.0)
        baseline = [v for v in verdicts if v["mode"] == "baseline"]
        self.assertEqual(sum(1 for v in baseline
                             if v["outcome"] == "false_negative"), 8)

    def test_deliberate_mistakes_get_the_expected_categories(self):
        wrong = {
            "univ_test_001": "SELECT student_id, name FROM students WHERE department = 'Physics';",
            "univ_test_018": "SELECT department, SUM(age) FROM students GROUP BY department;",
            "univ_test_021": "SELECT course_id, course_name FROM courses;",
            "univ_test_026": "SELECT course_id, course_name FROM courses UNION "
                             "SELECT course_id, course_name FROM courses;",
            "univ_test_002": "SELECT course_id, title FROM courses WHERE credits = 3;",
            "univ_test_003": "SELECT name, age FROM students WHERE age <= 19",
        }
        verdicts, _ = self.run_all(wrong)
        grounded = {v["id"]: v for v in verdicts if v["mode"] == "grounded"}
        expected = {
            "univ_test_001": "filtering_sorting",
            "univ_test_018": "aggregation_grouping",
            "univ_test_021": "subquery_setop",
            "univ_test_026": "subquery_setop",
            "univ_test_002": "schema_hallucination",
            "univ_test_003": None,          # same SQL without a semicolon
        }
        for item_id, category in expected.items():
            self.assertEqual(grounded[item_id]["failure_category"], category, item_id)
        self.assertTrue(grounded["univ_test_003"]["exact_match"])
        self.assertFalse(grounded["univ_test_001"]["ex"])


if __name__ == "__main__":
    unittest.main()
