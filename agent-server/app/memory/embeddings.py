from __future__ import annotations

import logging
import math
import time
from array import array
from collections import OrderedDict
from collections.abc import Sequence

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


def cosine_similarity(
    vec_a: Sequence[float] | None, vec_b: Sequence[float] | None
) -> float:
    """C-accelerated cosine similarity via math.sumprod (SQLite JSON & PG vector compatible)."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    try:
        dot = math.sumprod(vec_a, vec_b)
        norm_a = math.sumprod(vec_a, vec_a)
        norm_b = math.sumprod(vec_b, vec_b)
    except TypeError:
        fa = tuple(float(x) for x in vec_a)
        fb = tuple(float(x) for x in vec_b)
        dot = math.sumprod(fa, fb)
        norm_a = math.sumprod(fa, fa)
        norm_b = math.sumprod(fb, fb)
    denom = math.sqrt(norm_a * norm_b)
    if denom <= 1e-12:
        return 0.0
    return float(dot / denom)


def normalize_vector(vec: Sequence[float] | None) -> tuple[float, ...] | None:
    """Return an L2-normalized tuple[float, ...] optimized for CPython math.sumprod."""
    if not vec:
        return None
    try:
        norm_sq = math.sumprod(vec, vec)
        if norm_sq <= 1e-24:
            return None
        inv_norm = 1.0 / math.sqrt(norm_sq)
        return tuple(x * inv_norm for x in vec)
    except TypeError:
        floats = tuple(float(x) for x in vec)
        norm_sq = math.sumprod(floats, floats)
        if norm_sq <= 1e-24:
            return None
        inv_norm = 1.0 / math.sqrt(norm_sq)
        return tuple(x * inv_norm for x in floats)


def normalize_vector_f32(vec: Sequence[float] | None) -> array | None:
    """Return a compact C float32 L2-normalized array (~4 bytes/dim, 8x smaller than Python float tuple)."""
    if not vec:
        return None
    try:
        norm_sq = math.sumprod(vec, vec)
        if norm_sq <= 1e-24:
            return None
        inv_norm = 1.0 / math.sqrt(norm_sq)
        return array("f", (x * inv_norm for x in vec))
    except TypeError:
        floats = tuple(float(x) for x in vec)
        norm_sq = math.sumprod(floats, floats)
        if norm_sq <= 1e-24:
            return None
        inv_norm = 1.0 / math.sqrt(norm_sq)
        return array("f", (x * inv_norm for x in floats))


def binary_quantize_vector(vec: Sequence[float]) -> int:
    """Pack mean-centered sign bits into a Python int via C-speed base-2 conversion (single allocation)."""
    n = len(vec)
    if n == 0:
        return 0
    mean = math.fsum(vec) / n
    return int("".join("1" if val >= mean else "0" for val in vec), 2)


def format_pgvector_literal(vec: Sequence[float]) -> str:
    """Format float sequence into pgvector text literal '[0.123456,...]'."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


class EmbeddingService:
    """OpenAI/DashScope-compatible embedding client with LRU+TTL query cache & key-free degradation."""

    def __init__(
        self,
        settings: Settings,
        *,
        cache_maxsize: int = 512,
        cache_ttl_seconds: float = 600.0,
    ) -> None:
        self._settings = settings
        self._http = httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        self._cache: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()
        self._cache_maxsize = max(16, cache_maxsize)
        self._cache_ttl = max(10.0, cache_ttl_seconds)
        self.cache_hits = 0
        self.cache_misses = 0

    @property
    def enabled(self) -> bool:
        return self._settings.embedding_enabled and self._settings.llm_enabled

    async def aclose(self) -> None:
        await self._http.aclose()

    def _get_cached(self, key: str) -> list[float] | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        ts, vec = entry
        if (time.monotonic() - ts) > self._cache_ttl:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        self.cache_hits += 1
        return vec

    def _put_cached(self, key: str, vec: list[float]) -> None:
        self._cache[key] = (time.monotonic(), vec)
        self._cache.move_to_end(key)
        while len(self._cache) > self._cache_maxsize:
            self._cache.popitem(last=False)

    async def embed_text(self, text: str) -> list[float] | None:
        if not self.enabled:
            return None
        cleaned = text.strip()[:4000]
        if not cleaned:
            return None

        cached = self._get_cached(cleaned)
        if cached is not None:
            return cached
        self.cache_misses += 1

        url = self._settings.effective_llm_base_url.rstrip("/") + "/embeddings"
        payload: dict = {
            "model": self._settings.embedding_model,
            "input": cleaned,
        }
        if self._settings.embedding_dimensions > 0:
            payload["dimensions"] = self._settings.embedding_dimensions
        try:
            resp = await self._http.post(
                url,
                headers={
                    "Authorization": f"Bearer {self._settings.effective_llm_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
            if data and isinstance(data[0].get("embedding"), list):
                vec = [float(x) for x in data[0]["embedding"]]
                self._put_cached(cleaned, vec)
                return vec
        except Exception as exc:
            logger.warning("Embedding API call failed (falling back to lexical): %s", exc)
        return None
