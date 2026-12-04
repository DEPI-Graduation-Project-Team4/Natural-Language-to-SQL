"""
LLM Generator for Text-to-SQL (Member 2 — Stages 2 & 3).
Handles prompt assembly, API requests (Gemini/OpenAI), deterministic disk caching
with original API latency replay, rate-limit exponential backoff, and result explanation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from src.prompts import (
    build_explanation_prompt,
    build_system_prompt,
    build_user_prompt,
    load_few_shot_pool,
)
from src.schema_loader import extract_schema_metadata, format_schema_for_prompt


def _load_config(config_path: str | Path = "config/experiment_config.yaml") -> Dict[str, Any]:
    """Loads configuration with safe defaults."""
    p = Path(config_path)
    if p.exists():
        try:
            import yaml

            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass

    return {
        "seed": 42,
        "llm": {
            "provider": "gemini",
            "model_id": "gemini-4-hydrogen",
            "api_key_env": "GEMINI_API_KEY",
            "temperature": 0.0,
            "top_p": 1.0,
            "max_retries": 5,
            "backoff_base_seconds": 1.0,
            "cache_path": "data/.llm_cache.json",
        },
    }


class LLMGenerator:
    """Manages prompting, calling the LLM API, deterministic caching, and explanations."""

    def __init__(self, config_path: str | Path = "config/experiment_config.yaml"):
        self.config = _load_config(config_path)
        llm_cfg = self.config.get("llm", {})

        self.seed = int(self.config.get("seed", 42))
        self.provider = str(llm_cfg.get("provider", "gemini")).lower()
        self.model_id = str(llm_cfg.get("model_id", "gemini-4-hydrogen"))
        self.api_key_env = str(llm_cfg.get("api_key_env", "GEMINI_API_KEY"))

        self.temperature = float(llm_cfg.get("temperature", 0.0))
        self.top_p = float(llm_cfg.get("top_p", 1.0))
        self.max_retries = int(llm_cfg.get("max_retries", 5))
        self.backoff_base_seconds = float(llm_cfg.get("backoff_base_seconds", 1.0))
        self.cache_path = Path(llm_cfg.get("cache_path", "data/.llm_cache.json"))

        few_shot_path = self.config.get("datasets", {}).get(
            "few_shot_pool", "data/few_shot_pool.json"
        )
        self.few_shot_pool = load_few_shot_pool(few_shot_path)
        self._disk_cache = self._load_cache()
        self.cache_hits = 0

    def _load_cache(self) -> Dict[str, Any]:
        """Loads prompt-response cache from file."""
        if self.cache_path.exists():
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                return {}
        return {}

    def _save_cache(self) -> None:
        """Saves current cache to file."""
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(self._disk_cache, f, indent=2)
        except Exception:
            pass

    def _get_api_key(self) -> str:
        """Finds the API key from environment variables."""
        return (
            os.getenv(self.api_key_env)
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        )

    def _call_api(
        self,
        system_instruction: str,
        user_content: str,
        expect_json: bool = True,
    ) -> str:
        """Calls Gemini or OpenAI REST API with exponential backoff on HTTP 429."""
        api_key = self._get_api_key()
        if not api_key:
            raise ValueError(
                f"No API key found. Please set {self.api_key_env} (or GEMINI_API_KEY / OPENAI_API_KEY)."
            )

        for attempt in range(self.max_retries):
            try:
                if self.provider == "gemini":
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{self.model_id}:generateContent?key={api_key}"
                    )
                    gen_cfg: Dict[str, Any] = {
                        "temperature": self.temperature,
                        "topP": self.top_p,
                    }
                    if expect_json:
                        gen_cfg["responseMimeType"] = "application/json"

                    payload = {
                        "system_instruction": {"parts": [{"text": system_instruction}]},
                        "contents": [{"parts": [{"text": user_content}]}],
                        "generationConfig": gen_cfg,
                    }
                    resp = requests.post(url, json=payload, timeout=25)
                    if resp.status_code == 200:
                        return resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    error_msg = resp.text
                else:
                    # OpenAI chat completion endpoint
                    url = "https://api.openai.com/v1/chat/completions"
                    headers = {"Authorization": f"Bearer {api_key}"}
                    payload = {
                        "model": self.model_id,
                        "messages": [
                            {"role": "system", "content": system_instruction},
                            {"role": "user", "content": user_content},
                        ],
                        "temperature": self.temperature,
                        "top_p": self.top_p,
                        "seed": self.seed,
                    }
                    if expect_json:
                        payload["response_format"] = {"type": "json_object"}
                    resp = requests.post(url, json=payload, headers=headers, timeout=25)
                    if resp.status_code == 200:
                        return resp.json()["choices"][0]["message"]["content"]
                    error_msg = resp.text

                # Exponential backoff on rate limits (HTTP 429) or transient 5xx
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries - 1:
                    time.sleep(self.backoff_base_seconds * (2 ** attempt))
                    continue

                raise RuntimeError(f"API Error ({resp.status_code}): {error_msg}")

            except requests.RequestException:
                if attempt < self.max_retries - 1:
                    time.sleep(self.backoff_base_seconds * (2 ** attempt))
                    continue
                raise

        raise RuntimeError("Failed to get response after retries.")

    def _parse_response(self, text: str) -> Dict[str, Any]:
        """Parses model output JSON cleanly."""
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)

        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:
                    pass

        return {"status": "ok", "generated_sql": cleaned, "clarification_question": None}

    def generate_sql(
        self,
        question: str,
        db_id: str,
        db_path: str | Path,
        mode: str = "grounded",
        clarification_reply: Optional[str] = None,
        previous_clarification_question: Optional[str] = None,
        schema_meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Translates a natural language question into SQL or asks for clarification."""
        mode = mode.lower()
        cache_payload = (
            f"{self.model_id}|{self.temperature}|{mode}|{db_id}|"
            f"{question}|{clarification_reply}|{previous_clarification_question}"
        )
        cache_key = hashlib.sha256(cache_payload.encode("utf-8")).hexdigest()

        # Return cached answer replaying its original stored API latency (v3.1 Safeguard #4)
        if cache_key in self._disk_cache:
            self.cache_hits += 1
            entry = self._disk_cache[cache_key]
            return {
                "status": entry.get("status", "ok"),
                "generated_sql": entry.get("generated_sql"),
                "clarification_question": entry.get("clarification_question"),
                "sql_gen_latency_ms": float(entry.get("sql_gen_latency_ms", 0.0)),
                "cache_hit": True,
            }

        # Extract schema and build single-factor ablation prompt
        meta = schema_meta if schema_meta is not None else extract_schema_metadata(db_path, mode=mode)
        schema_text = format_schema_for_prompt(meta, mode=mode)

        system_prompt = build_system_prompt(mode=mode)
        user_prompt = build_user_prompt(
            question=question,
            db_id=db_id,
            schema_text=schema_text,
            few_shot_examples=self.few_shot_pool,
            clarification_reply=clarification_reply,
            previous_clarification_question=previous_clarification_question,
        )

        # Call API and time latency
        t0 = time.perf_counter()
        raw_response = self._call_api(system_prompt, user_prompt, expect_json=True)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        parsed = self._parse_response(raw_response)
        status = str(parsed.get("status", "ok")).strip().lower()
        sql = parsed.get("generated_sql") or parsed.get("sql")
        clarification = parsed.get("clarification_question")

        # baseline and grounded_schema never abstain
        if mode in ("baseline", "grounded_schema") or status != "ambiguous":
            status = "ok"

        if isinstance(sql, str) and sql.strip():
            sql = sql.strip().rstrip(";") + ";"
        else:
            sql = None

        result = {
            "status": status,
            "generated_sql": sql if status == "ok" else None,
            "clarification_question": clarification if status == "ambiguous" else None,
            "sql_gen_latency_ms": float(latency_ms),
        }

        # Persist deterministic cache with original API latency
        self._disk_cache[cache_key] = result
        self._save_cache()

        return {**result, "cache_hit": False}

    def explain_results(self, question: str, generated_sql: str, results: Any) -> Tuple[str, float]:
        """Provides a brief 1-2 sentence plain-text explanation of the query results (with fallback)."""
        t0 = time.perf_counter()

        count = len(results) if hasattr(results, "__len__") else 0
        fallback = f"The query returned {count} record(s) matching your question."

        api_key = self._get_api_key()
        if not api_key:
            return fallback, round((time.perf_counter() - t0) * 1000, 2)

        try:
            summary = (
                results.head(5).to_string(index=False)
                if hasattr(results, "head")
                else str(results)[:300]
            )
            prompt = build_explanation_prompt(question, generated_sql, summary)
            explanation = self._call_api(
                "You are a helpful data analyst. Explain the query results concisely in 1-2 plain sentences.",
                prompt,
                expect_json=False,
            )
            cleaned = explanation.strip()
            if not cleaned:
                cleaned = fallback
            return cleaned, round((time.perf_counter() - t0) * 1000, 2)
        except Exception:
            return fallback, round((time.perf_counter() - t0) * 1000, 2)
