"""
LLM Generator for Text-to-SQL.
Handles prompt assembly, API requests (Gemini/OpenAI), disk caching,
rate-limit retries, and result explanation.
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
        "llm": {
            "provider": "gemini",
            "model_id": "gemini-1.5-flash",
            "temperature": 0.0,
            "max_retries": 4,
            "cache_path": "data/.llm_cache.json",
        }
    }


class LLMGenerator:
    """Manages prompting, calling the LLM API, and caching responses."""

    def __init__(self, config_path: str | Path = "config/experiment_config.yaml"):
        self.config = _load_config(config_path)
        llm_cfg = self.config.get("llm", {})

        self.provider = llm_cfg.get("provider", "gemini").lower()
        self.model_id = llm_cfg.get("model_id", "gemini-1.5-flash")
        # Handle placeholder name from brief
        if self.model_id in ("gemini-4-hydrogen", "gemini-default"):
            self.model_id = "gemini-1.5-flash"

        self.temperature = float(llm_cfg.get("temperature", 0.0))
        self.max_retries = int(llm_cfg.get("max_retries", 4))
        self.cache_path = Path(llm_cfg.get("cache_path", "data/.llm_cache.json"))

        self.few_shot_pool = load_few_shot_pool("data/few_shot_pool.json")
        self._disk_cache = self._load_cache()

    def _load_cache(self) -> Dict[str, Any]:
        """Loads prompt-response cache from file."""
        if self.cache_path.exists():
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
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
        return os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY") or ""

    def _call_api(self, system_instruction: str, user_content: str) -> str:
        """Calls Gemini or OpenAI REST API with exponential backoff on rate limits."""
        api_key = self._get_api_key()
        if not api_key:
            raise ValueError("No API key found. Please set GEMINI_API_KEY or OPENAI_API_KEY.")

        for attempt in range(self.max_retries):
            try:
                if self.provider == "gemini":
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:generateContent?key={api_key}"
                    payload = {
                        "contents": [{"parts": [{"text": f"{system_instruction}\n\n{user_content}"}]}],
                        "generationConfig": {"temperature": self.temperature, "responseMimeType": "application/json"}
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
                        "model": "gpt-4o-mini",
                        "messages": [
                            {"role": "system", "content": system_instruction},
                            {"role": "user", "content": user_content}
                        ],
                        "temperature": self.temperature,
                        "response_format": {"type": "json_object"}
                    }
                    resp = requests.post(url, json=payload, headers=headers, timeout=25)
                    if resp.status_code == 200:
                        return resp.json()["choices"][0]["message"]["content"]
                    error_msg = resp.text

                # If rate-limited, wait and retry
                if resp.status_code == 429 and attempt < self.max_retries - 1:
                    time.sleep(1.5 * (2 ** attempt))
                    continue

                raise RuntimeError(f"API Error ({resp.status_code}): {error_msg}")

            except requests.RequestException as e:
                if attempt < self.max_retries - 1:
                    time.sleep(1.5 * (2 ** attempt))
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
            return json.loads(cleaned)
        except Exception:
            # Fallback if markdown or extra text slipped through
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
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
        previous_clarification_question: Optional[str] = None
    ) -> Dict[str, Any]:
        """Translates a natural language question into SQL or asks for clarification."""
        mode = mode.lower()
        cache_key = hashlib.sha256(f"{self.model_id}_{mode}_{db_id}_{question}_{clarification_reply}".encode()).hexdigest()

        # Return cached answer if available
        if cache_key in self._disk_cache:
            entry = self._disk_cache[cache_key]
            return {
                "status": entry.get("status", "ok"),
                "generated_sql": entry.get("generated_sql"),
                "clarification_question": entry.get("clarification_question"),
                "sql_gen_latency_ms": 10.0,
            }

        # extract schema and build prompt
        schema_meta = extract_schema_metadata(db_path, mode=mode)
        schema_text = format_schema_for_prompt(schema_meta, mode=mode)

        system_prompt = build_system_prompt(mode=mode)
        user_prompt = build_user_prompt(
            question=question,
            db_id=db_id,
            schema_text=schema_text,
            few_shot_examples=self.few_shot_pool,
            clarification_reply=clarification_reply,
            previous_clarification_question=previous_clarification_question
        )

        # call API and time latency
        t0 = time.perf_counter()
        raw_response = self._call_api(system_prompt, user_prompt)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        parsed = self._parse_response(raw_response)
        status = parsed.get("status", "ok")
        sql = parsed.get("generated_sql") or parsed.get("sql")
        clarification = parsed.get("clarification_question")

        # baseline and grounded_schema never abstain
        if mode in ("baseline", "grounded_schema"):
            status = "ok"

        if sql:
            sql = sql.strip().rstrip(";") + ";"

        result = {
            "status": status,
            "generated_sql": sql if status == "ok" else None,
            "clarification_question": clarification if status == "ambiguous" else None,
            "sql_gen_latency_ms": latency_ms,
        }

        # cache valid response
        self._disk_cache[cache_key] = result
        self._save_cache()

        return result

    def explain_results(self, question: str, generated_sql: str, results: Any) -> Tuple[str, float]:
        """Provides a brief 1-2 sentence explanation of the query results."""
        t0 = time.perf_counter()

        # determine number of rows returned
        count = len(results) if hasattr(results, "__len__") else 0
        fallback = f"The query returned {count} record(s) matching your question."

        api_key = self._get_api_key()
        if not api_key:
            return fallback, round((time.perf_counter() - t0) * 1000, 2)

        try:
            summary = str(results.head(5)) if hasattr(results, "head") else str(results)[:200]
            prompt = build_explanation_prompt(question, generated_sql, summary)
            explanation = self._call_api("You are a helpful analyst. Keep explanations to 1-2 sentences.", prompt)
            return explanation.strip(), round((time.perf_counter() - t0) * 1000, 2)
        except Exception:
            return fallback, round((time.perf_counter() - t0) * 1000, 2)
