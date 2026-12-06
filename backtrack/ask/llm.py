"""A minimal OpenAI-compatible chat client (works with Ollama, vLLM, LM Studio, hosted APIs)."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

import httpx

from backtrack.config import Settings, get_settings

Message = dict[str, str]


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def complete(self, messages: list[Message], *, temperature: float = 0.0) -> str: ...


class OpenAICompatLLM:
    def __init__(self, settings: Settings | None = None, timeout: float = 60.0) -> None:
        s = settings or get_settings()
        self.base_url = s.llm_base_url.rstrip("/")
        self.api_key = s.llm_api_key
        self.model = s.llm_model
        self.timeout = timeout

    def complete(self, messages: list[Message], *, temperature: float = 0.0) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers=headers,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            raise LLMError(
                f"LLM request to {self.base_url} failed ({e}). Set BACKTRACK_LLM_BASE_URL,"
                " BACKTRACK_LLM_MODEL and BACKTRACK_LLM_API_KEY."
            ) from e
        return str(content)


def parse_json_object(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply (tolerates ``` fences and chatter)."""
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start = cleaned.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(cleaned[start : i + 1])
                    except json.JSONDecodeError:
                        break
                    if isinstance(value, dict):
                        return value
                    break
        start = cleaned.find("{", start + 1)
    raise LLMError(f"the model did not return a JSON object: {text[:200]!r}")
