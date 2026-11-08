"""OpenAI 相容的 Chat Completions 客戶端。

直接用 HTTP 呼叫，任何提供 OpenAI 相容 API 的服務都能用（OpenAI、Gemini、Azure、本地 vLLM / Ollama）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Protocol

import requests


class ChatModel(Protocol):
    async def complete(self, messages: list[dict], tools: list[dict]) -> dict: ...


class LLMError(RuntimeError):
    pass


class OpenAICompatibleChat:
    def __init__(self, base_url: str, api_key: str, model: str,
                 temperature: float | None = 0, timeout: float = 90, retries: int = 2):
        if not api_key:
            raise LLMError("LLM_API_KEY 未設定")
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model, self.temperature = model, temperature
        self.timeout, self.retries = timeout, retries
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _post(self, body: dict) -> dict:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                r = requests.post(self.url, json=body, headers=self._headers, timeout=self.timeout)
                if r.status_code in {429, 500, 502, 503, 504} and attempt < self.retries:
                    time.sleep(2 ** attempt)
                    continue
                if r.status_code >= 400:
                    raise LLMError(f"LLM API 錯誤 HTTP {r.status_code}：{r.text[:300]}")
                return r.json()
            except requests.RequestException as exc:
                last = exc
                time.sleep(2 ** attempt)
        raise LLMError(f"LLM API 連線失敗：{last}")

    async def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "tools": tools,
                                "tool_choice": "auto"}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        return await asyncio.to_thread(self._post, body)
