"""
Shared LLM client and response parsing helpers.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Optional

import httpx

from config import normalize_llm_base_url


logger = logging.getLogger(__name__)


class LLMClient:
    """OpenAI-compatible client for the configured LLM endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: int = 120,
        temperature: float = 0.1,
        max_retries: int = 2,
        retry_backoff_seconds: float = 2.0,
    ):
        self.base_url = normalize_llm_base_url(base_url)
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.temperature = temperature
        self.max_retries = max(0, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._client: Optional[httpx.Client] = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def chat(self, messages: list[dict], max_tokens: int = 4096) -> Optional[str]:
        """
        Call the OpenAI-compatible /v1/chat/completions endpoint.
        Returns the assistant's message content or None on failure.
        """
        url = f"{self.base_url}/v1/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
        }

        total_attempts = self.max_retries + 1

        for attempt in range(1, total_attempts + 1):
            try:
                client = self._get_client()
                resp = client.post(url, json=payload, headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                is_retryable = status_code == 429 or status_code >= 500
                if is_retryable and attempt < total_attempts:
                    logger.warning(
                        "LLM HTTP error %s on attempt %s/%s; retrying.",
                        status_code,
                        attempt,
                        total_attempts,
                    )
                    time.sleep(self.retry_backoff_seconds * attempt)
                    continue
                logger.error(
                    "LLM HTTP error: %s — %s", status_code, exc.response.text[:300]
                )
                return None
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if attempt < total_attempts:
                    logger.warning(
                        "LLM call failed on attempt %s/%s: %s; retrying.",
                        attempt,
                        total_attempts,
                        exc,
                    )
                    time.sleep(self.retry_backoff_seconds * attempt)
                    continue
                logger.error("LLM call failed: %s", exc)
                return None
            except (
                Exception
            ) as exc:  # pragma: no cover - defensive catch for provider quirks
                logger.error("LLM call failed: %s", exc)
                return None


class LLMResponseError(ValueError):
    """Raised when an LLM response cannot be parsed into the expected schema."""


def extract_json_text(raw: str) -> Optional[str]:
    """
    Normalize provider responses that wrap JSON in code fences or extra prose.
    """
    text = raw.strip()
    if not text:
        return None

    candidates = [text]

    fence_match = re.match(
        r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE
    )
    if fence_match:
        candidates.append(fence_match.group(1).strip())

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1].strip())

    for candidate in candidates:
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue

    return None


def parse_json_object(raw: str) -> dict:
    json_text = extract_json_text(raw)
    if json_text is None:
        raise LLMResponseError("No valid JSON object found")

    try:
        data = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise LLMResponseError(str(exc)) from exc

    if not isinstance(data, dict):
        raise LLMResponseError("Response must be a JSON object")
    return data


def build_llm_client(config: dict, role: str) -> LLMClient:
    role_config = config["llm"].get(role, {})
    return LLMClient(
        base_url=role_config["base_url"],
        model=role_config["model"],
        api_key=role_config.get("api_key"),
        timeout=role_config.get(
            "request_timeout", config["llm"].get("request_timeout", 120)
        ),
        temperature=role_config.get(
            "temperature", config["llm"].get("temperature", 0.1)
        ),
        max_retries=role_config.get("max_retries", config["llm"].get("max_retries", 2)),
        retry_backoff_seconds=role_config.get(
            "retry_backoff_seconds",
            config["llm"].get("retry_backoff_seconds", 2.0),
        ),
    )


def get_role_max_tokens(config: dict, role: str) -> int:
    role_config = config["llm"].get(role, {})
    return int(role_config.get("max_tokens", config["llm"].get("max_tokens", 4096)))
