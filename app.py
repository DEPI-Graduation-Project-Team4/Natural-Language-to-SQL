"""
Interactive Streamlit Application for Natural Language to SQL (Member 5).

Features (aligned with Project 3 v3.1 Section 4):
- Database switcher for university + 3 unseen Spider DBs (concert_singer, pets_1, car_1)
- Schema & sample-row inspector powered by src/schema_loader.py
- 3-way ablation config selector (baseline, grounded_schema, grounded)
- Live LLM vs. Offline Stub mode toggle
- Multi-turn clarification box when status == "ambiguous"
- Validation & security badges (Syntax, Read-Only Safe, Schema, Execution)
- Results DataFrame table, concise natural language explanation, and split latency chart
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from src.executor import load_experiment_config, resolve_allowed_db_path
from src.pipeline import TextToSQLPipeline
from src.schema_loader import extract_schema_metadata

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config" / "experiment_config.yaml"

DEMO_EXAMPLES: Dict[str, List[str]] = {
    "university": [
        "List departments whose average student grade exceeds 85.",
        "Show the top performing students.",
        "Remove all students who have no enrollments.",
        "List each student's GPA and advisor name.",
    ],
    "concert_singer": [
        "Show each country and the number of singers from that country.",
        "Find the names of singers who performed in both 2014 and 2015.",
        "Find the names of stadiums that have never hosted a concert.",
    ],
    "pets_1": [
        "Find the maximum weight for each type of pet.",
        "List the first names of female students who own a dog along with the number of dogs each owns.",
        "Find the first name and age of students who do not own a cat.",
    ],
    "car_1": [
        "How many countries belong to each continent? List the continent ID, continent name, and country count.",
        "Which country has the most car makers? List the country name and maker count.",
        "List the full names of car makers located in America that produce more than 2 models.",
    ],
}

MODE_DESCRIPTIONS: Dict[str, str] = {
    "baseline": "Stage 2 — Table & column names + 8 static few-shot pairs (no ambiguity detection).",
    "grounded_schema": "Stage 3a — Baseline + full DDL, PK/FK join graph, 3 sample rows, low-cardinality values.",
    "grounded": "Stage 3b — Grounded schema + explicit ambiguity rules & multi-turn clarification.",
}


@st.cache_data(show_spinner=False)
def _cached_schema(db_id: str) -> Dict[str, Any]:
    db_path = resolve_allowed_db_path(db_id, config_path=CONFIG_PATH)
    return extract_schema_metadata(db_path, mode="grounded")


def _get_pipeline(use_stub: bool) -> TextToSQLPipeline:
    cache_key = f"pipeline_stub_{use_stub}"
    if cache_key not in st.session_state:
        st.session_state[cache_key] = TextToSQLPipeline(
            config_path=CONFIG_PATH,
            use_stub=use_stub,
        )
    return st.session_state[cache_key]


def _render_badge(label: str, passed: bool) -> str:
    icon = "✅" if passed else "❌"
    return f"{icon} **{label}**"


def _render_result_panel(resp: Dict[str, Any]) -> None:
    status = resp["status"]

    # Status Banner
    if status == "ok":
        st.success("Status: **OK** — Query validated, executed read-only, and explained.")
    elif status == "ambiguous":
        st.warning("Status: **AMBIGUOUS** — Clarification required before generating SQL.")
    elif status == "security_violation":
        st.error(f"Status: **SECURITY VIOLATION** — {resp['error_message']}")
    else:
        st.error(f"Status: **{status.upper()}** — {resp['error_message']}")

    # Validation & Security Badges
    st.subheader("Validation & Security Checks")
    b1, b2, b3, b4 = st.columns(4)
    b1.markdown(_render_badge("Syntax Valid", resp["syntax_valid"]))
    b2.markdown(_render_badge("Read-Only Safe", resp["is_read_only_safe"]))
    b3.markdown(_render_badge("Schema Valid", resp["schema_valid"]))
    b4.markdown(_render_badge("Execution Success", resp["execution_success"]))

    # Generated SQL
    if resp.get("generated_sql"):
        st.subheader("Generated SQL")
        st.code(resp["generated_sql"], language="sql")

    # Results Table & Concise Explanation
    if status == "ok":
        st.subheader("Concise Explanation")
        st.info(resp["explanation"])

        st.subheader("Query Results")
        df = resp["results_df"]
        if isinstance(df, pd.DataFrame) and not df.empty:
            st.dataframe(df, width="stretch")
            st.caption(f"Showing {len(df)} row(s) (read-only cap: 1,000 rows).")
        else:
            st.write("Query succeeded and returned 0 rows.")

    # Split Latency Chart
    st.subheader("Latency Breakdown (ms)")
    lat = resp["latency_breakdown_ms"]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("SQL Gen", f"{lat['sql_gen_latency_ms']:.1f} ms")
    m2.metric("Validation + Exec", f"{lat['validation_exec_latency_ms']:.1f} ms")
    m3.metric("Explanation", f"{lat['explanation_latency_ms']:.1f} ms")
    m4.metric("Total", f"{lat['total_latency_ms']:.1f} ms")

    chart_df = pd.DataFrame(
        {
            "Stage": ["SQL Gen", "Validation + Exec", "Explanation"],
            "Latency (ms)": [
                lat["sql_gen_latency_ms"],
                lat["validation_exec_latency_ms"],
                lat["explanation_latency_ms"],
            ],
        }
    ).set_index("Stage")
    st.bar_chart(chart_df)


def main() -> None:
    st.set_page_config(
        page_title="Natural Language to SQL — Project 3",
        page_icon="🗄️",
        layout="wide",
    )

    cfg = load_experiment_config(CONFIG_PATH)
    allowed_dbs = list(cfg.get("databases", {}).keys())
    modes = list(cfg.get("modes", ["baseline", "grounded_schema", "grounded"]))
    api_key_env = cfg.get("llm", {}).get("api_key_env", "GEMINI_API_KEY")
    has_api_key = bool(
        os.getenv(api_key_env) or os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")
    )

    st.title("🗄️ Natural Language to SQL")
    st.caption(
        "Schema-agnostic, AST-validated, read-only Text-to-SQL system "
        "(In-Domain University DB + 3 Unseen Spider DBs)"
    )

    # Sidebar: DB Switcher, Mode Selector, Engine Toggle & Schema Inspector
    with st.sidebar:
        st.header("Configuration")
        selected_db = st.selectbox("Target Database", options=allowed_dbs, index=0)
        selected_mode = st.selectbox(
            "Ablation Config (mode)",
            options=modes,
            index=modes.index("grounded") if "grounded" in modes else 0,
        )
        st.caption(MODE_DESCRIPTIONS.get(selected_mode, ""))

        use_stub = st.toggle(
            "Offline Stub Mode (Mock Fixtures)",
            value=not has_api_key,
            help="Use fixture Contract B responses when no API key is set.",
        )
        if not use_stub and not has_api_key:
            st.warning(f"No `{api_key_env}` found in `.env` or environment variables.")

        st.divider()
        st.header("Schema Inspector")
        schema_meta = _cached_schema(selected_db)
        st.write(f"**Tables ({len(schema_meta['tables'])}):** {', '.join(schema_meta['tables'])}")

        if schema_meta.get("foreign_keys"):
            with st.expander("Foreign Key Join Graph", expanded=False):
                for fk in schema_meta["foreign_keys"]:
                    st.markdown(
                        f"- `{fk['from_table']}.{fk['from_column']}` → "
                        f"`{fk['to_table']}.{fk['to_column']}`"
                    )

        for tbl in schema_meta["tables"]:
            with st.expander(f"Table: `{tbl}`", expanded=False):
                st.markdown("**Columns:** " + ", ".join(f"`{c}`" for c in schema_meta["columns"][tbl]))
                sample_rows = schema_meta.get("sample_rows", {}).get(tbl, [])
                if sample_rows:
                    st.markdown("**Sample Rows (up to 3):**")
                    st.dataframe(pd.DataFrame(sample_rows), width="stretch")
                low_card = schema_meta.get("low_cardinality_values", {}).get(tbl, {})
                if low_card:
                    st.markdown("**Low-Cardinality Values:**")
                    for col_name, vals in low_card.items():
                        st.caption(f"`{col_name}`: {vals}")

    # Main Query Panel
    examples = DEMO_EXAMPLES.get(selected_db, [])
    if examples:
        preset = st.selectbox(
            "Try an example question (optional)",
            options=["— Custom question —"] + examples,
            index=0,
        )
    else:
        preset = "— Custom question —"

    default_q = "" if preset == "— Custom question —" else preset
    question = st.text_input(
        "Ask a question in plain English",
        value=default_q,
        placeholder="e.g., List departments whose average student grade exceeds 85.",
    )

    run_clicked = st.button("Generate & Execute SQL", type="primary")

    if run_clicked:
        if not question.strip():
            st.warning("Please enter a question first.")
        else:
            pipeline = _get_pipeline(use_stub=use_stub)
            try:
                resp = pipeline.run(
                    question=question.strip(),
                    db_id=selected_db,
                    mode=selected_mode,
                    clarification_reply=None,
                )
                st.session_state["last_response"] = resp
                st.session_state["pending_question"] = question.strip()
                st.session_state["pending_db"] = selected_db
                st.session_state["pending_mode"] = selected_mode
            except Exception as exc:
                st.error(f"Pipeline error: {exc}")

    # Display Latest Response & Multi-Turn Clarification Box
    last_resp = st.session_state.get("last_response")
    if last_resp is not None:
        _render_result_panel(last_resp)

        if last_resp["status"] == "ambiguous":
            st.divider()
            st.subheader("Clarification Needed")
            st.info(last_resp["clarification_question"])

            clar_reply = st.text_input(
                "Your clarification",
                key="clarification_reply_input",
                placeholder="e.g., Top 5 students by highest average grade.",
            )
            if st.button("Submit Clarification", type="primary"):
                if not clar_reply.strip():
                    st.warning("Please provide a clarification answer.")
                else:
                    pipeline = _get_pipeline(use_stub=use_stub)
                    try:
                        resolved = pipeline.run(
                            question=st.session_state["pending_question"],
                            db_id=st.session_state["pending_db"],
                            mode=st.session_state["pending_mode"],
                            clarification_reply=clar_reply.strip(),
                        )
                        st.session_state["last_response"] = resolved
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Pipeline error on clarification: {exc}")


if __name__ == "__main__":
    main()
