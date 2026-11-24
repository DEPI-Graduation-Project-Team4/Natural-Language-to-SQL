"""
Prompt templates for baseline and grounded Text-to-SQL generation.
Isolates demonstration examples under [Demonstration Schema: university] to prevent
cross-schema leakage during evaluation on unseen Spider databases.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

# fallback 8 static examples on university schema
DEFAULT_FEW_SHOT_POOL = [
    {
        "question": "List the names of all students who belong to the 'Mathematics' department.",
        "gold_sql": "SELECT name FROM students WHERE department = 'Mathematics';"
    },
    {
        "question": "Find the total number of enrolled students across all courses.",
        "gold_sql": "SELECT COUNT(DISTINCT student_id) FROM enrollments;"
    },
    {
        "question": "What is the average credit count for courses whose names contain 'Programming'?",
        "gold_sql": "SELECT AVG(credits) FROM courses WHERE course_name LIKE '%Programming%';"
    },
    {
        "question": "Show each department alongside the total count of students in it.",
        "gold_sql": "SELECT department, COUNT(*) AS student_count FROM students GROUP BY department;"
    },
    {
        "question": "Which courses have an average grade of at least 80?",
        "gold_sql": "SELECT c.course_name, AVG(g.grade) AS avg_grade FROM courses c JOIN enrollments e ON c.course_id = e.course_id JOIN grades g ON e.enrollment_id = g.enrollment_id GROUP BY c.course_id, c.course_name HAVING AVG(g.grade) >= 80;"
    },
    {
        "question": "Find the names of students who have enrolled in course ID 1.",
        "gold_sql": "SELECT s.name FROM students s JOIN enrollments e ON s.student_id = e.student_id WHERE e.course_id = 1;"
    },
    {
        "question": "Find the names of students whose age is strictly greater than the average student age.",
        "gold_sql": "SELECT name FROM students WHERE age > (SELECT AVG(age) FROM students);"
    },
    {
        "question": "Show the 3 courses that have the highest number of credits, ordered alphabetically by name in case of ties.",
        "gold_sql": "SELECT course_name, credits FROM courses ORDER BY credits DESC, course_name ASC LIMIT 3;"
    }
]


def load_few_shot_pool(pool_path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    """Loads few-shot examples from file, or returns the default pool."""
    if pool_path and Path(pool_path).exists():
        try:
            with open(pool_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and data:
                    return data[:8]
        except Exception:
            pass
    return DEFAULT_FEW_SHOT_POOL


def build_system_prompt(mode: str = "grounded") -> str:
    """Builds system instructions according to mode."""
    mode = mode.lower()

    base = (
        "You are an SQLite expert assistant that converts natural language into read-only SQL queries.\n"
        "Rules:\n"
        "1. READ-ONLY ONLY: Use only SELECT statements. Never produce INSERT, UPDATE, DELETE, DROP, or ALTER.\n"
        "2. SCHEMA ACCURACY: Use only tables and columns from the provided target schema.\n"
        "3. FORMAT: Output valid JSON only, without markdown fences or extra explanations.\n"
    )

    if mode in ("baseline", "grounded_schema"):
        return base + (
            '\nRespond in this JSON format:\n'
            '{\n  "status": "ok",\n  "generated_sql": "SELECT ...;",\n  "clarification_question": null\n}'
        )

    # in grounded mode, ambiguity detection is enabled
    return base + (
        "\n4. AMBIGUITY CHECK:\n"
        "- If the question is ambiguous, subjective (e.g. 'best student'), or asks for non-existent data:\n"
        '  Return: {"status": "ambiguous", "generated_sql": null, "clarification_question": "<question>"}\n'
        "- If the question is clear and answerable:\n"
        '  Return: {"status": "ok", "generated_sql": "SELECT ...;", "clarification_question": null}'
    )


def build_user_prompt(
    question: str,
    db_id: str,
    schema_text: str,
    few_shot_examples: List[Dict[str, Any]],
    clarification_reply: Optional[str] = None,
    previous_clarification_question: Optional[str] = None,
) -> str:
    """Combines demonstration examples, target database schema, and user question."""
    # format few-shot demonstration examples
    few_shot_lines = [
        "[Demonstration Schema: university]",
        "# The following examples show query style on a sample university database."
    ]
    for i, ex in enumerate(few_shot_examples, 1):
        few_shot_lines.append(f"Q: {ex['question']}\nSQL: {ex['gold_sql']}")

    sections = [
        "\n".join(few_shot_lines),
        f"[Target Database Schema: {db_id}]\n{schema_text}",
        "[Current Request]"
    ]

    if clarification_reply:
        sections.append(
            f"Original Question: {question}\n"
            f"Clarification Asked: {previous_clarification_question}\n"
            f"User Reply: {clarification_reply}\n"
            "Task: Generate the final SQL query using the user's clarification."
        )
    else:
        sections.append(f"Question: {question}\nTask: Generate the JSON response.")

    return "\n\n".join(sections)


def build_explanation_prompt(question: str, generated_sql: str, table_summary: str) -> str:
    """Builds a prompt to summarize query results in 1-2 concise sentences."""
    return (
        f"User Question: {question}\n"
        f"Executed SQL: {generated_sql}\n"
        f"Data Results:\n{table_summary}\n\n"
        "Task: In 1 or 2 clear sentences, provide a human-friendly answer to the user question based on the data."
    )
