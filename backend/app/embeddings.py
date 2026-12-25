"""Embedding providers behind one interface.

The rest of the app only calls get_embedder().embed(texts) and stores
embedder.model_id next to every vector it writes.
"""

import math
from functools import lru_cache
from typing import Protocol

from app.config import settings


class Embedder(Protocol):
    model_id: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def to_pgvector(vec: list[float]) -> str:
    """Text literal accepted by Postgres: '[0.1,0.2,...]'::vector"""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


class FastEmbedEmbedder:
    def __init__(self, model_name: str):
        from fastembed import TextEmbedding

        self.model_id = f"fastembed:{model_name}"
        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_normalize([float(x) for x in v]) for v in self._model.embed(texts)]


class OpenAIEmbedder:
    def __init__(self, model_name: str, api_key: str | None):
        if not api_key:
            raise RuntimeError("EMBEDDING_PROVIDER=openai requires OPENAI_API_KEY")
        from openai import OpenAI

        self.model_id = f"openai:{model_name}"
        self._model_name = model_name
        self._client = OpenAI(api_key=api_key)

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.embeddings.create(model=self._model_name, input=texts)
        ordered = sorted(resp.data, key=lambda d: d.index)
        return [_normalize(list(d.embedding)) for d in ordered]


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    provider = settings.embedding_provider.lower()
    if provider == "fastembed":
        return FastEmbedEmbedder(settings.embedding_model)
    if provider == "openai":
        return OpenAIEmbedder(settings.embedding_model, settings.openai_api_key)
    raise ValueError(f"unknown EMBEDDING_PROVIDER: {settings.embedding_provider!r}")