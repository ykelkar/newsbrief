"""LLM providers behind one interface: structured JSON in, dict out."""

import json
from functools import lru_cache
from typing import Protocol

import httpx

from app.config import settings


class LLM(Protocol):
    model_id: str

    def check_ready(self) -> None: ...

    def generate_json(self, system: str, user: str, schema: dict) -> dict: ...


class OllamaLLM:
    def __init__(self, base_url: str, model: str):
        self.model_id = f"ollama:{model}"
        self._base_url = base_url.rstrip("/")
        self._model = model

    def check_ready(self) -> None:
        try:
            resp = httpx.get(f"{self._base_url}/api/tags", timeout=5)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Cannot reach Ollama at {self._base_url}. Is it running? "
                f"Try: brew services start ollama ({exc})"
            ) from exc
        names = {m["name"] for m in resp.json().get("models", [])}
        if self._model not in names and f"{self._model}:latest" not in names:
            raise RuntimeError(f"Model {self._model!r} is not pulled. Run: ollama pull {self._model}")

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        resp = httpx.post(
            f"{self._base_url}/api/chat",
            json={
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "stream": False,
                "format": schema,  # constrains output to this JSON schema
                "options": {"temperature": 0.2},
            },
            timeout=300,
        )
        resp.raise_for_status()
        return json.loads(resp.json()["message"]["content"])


@lru_cache(maxsize=1)
def get_llm() -> LLM:
    provider = settings.llm_provider.lower()
    if provider == "ollama":
        return OllamaLLM(settings.ollama_url, settings.llm_model)
    raise ValueError(f"unknown LLM_PROVIDER: {settings.llm_provider!r}")