"""Text embeddings for the semantic cache: a local model, no API key, no network after the first download."""

from __future__ import annotations

import math
import os
from typing import Protocol


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


def cosine(a: list[float], b: list[float]) -> float:
    """How alike two vectors point: 1 = same direction, 0 = unrelated."""
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


class FastEmbedder:
    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", cache_dir: str | None = None):
        self.model_name = model
        self.cache_dir = cache_dir or os.environ.get("GATEY_FASTEMBED_CACHE")
        self._model = None

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self._model is None:
            from fastembed import TextEmbedding  # imported on first use: only semantic caching needs it

            self._model = TextEmbedding(self.model_name, cache_dir=self.cache_dir)
        out = []
        for v in self._model.embed(texts):
            n = math.sqrt(sum(float(x) * float(x) for x in v))
            out.append([float(x) / n for x in v])
        return out
