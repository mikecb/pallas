"""Embeddings, for finding mapping candidates (STACK 9.2).

Frameworks say the same thing in different words, which word search misses.
An embedding only ever proposes a candidate: no mapping, scoping result or
expected control depends on one. The model sits behind two things, a name
and `embed`, so it can be swapped by recomputing the index."""

from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Protocol

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Words and word pairs hashed into a fixed number of buckets. It needs no
    model and no download, and is the same everywhere, which suits tests. It
    sees shared words, not shared meaning, so it adds little to word search."""

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.name = f"hashing-{dim}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        words = re.findall(r"[a-z0-9]+", text.lower())
        vec = [0.0] * self.dim
        for token in words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]:
            h = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0 if (h >> 63) else -1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]


class FastEmbedEmbedder:
    """A small open-weights model run on CPU in this process. The weights are
    fetched once from the model's publisher and cached; no text leaves the
    machine."""

    def __init__(self, model: str = DEFAULT_MODEL):
        # Plain downloads, so one content host is enough to allow.
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        from fastembed import TextEmbedding

        self.name = model
        self._model = TextEmbedding(model)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._model.embed(texts)]


def default_embedder() -> Embedder:
    """`PALLAS_EMBEDDER` names the model, or `hashing` for none. Left unset,
    the small model is used where its library is installed."""
    choice = os.environ.get("PALLAS_EMBEDDER", "")
    if choice == "hashing":
        return HashingEmbedder()
    try:
        return FastEmbedEmbedder(choice or DEFAULT_MODEL)
    except ImportError:
        if choice:
            raise
        return HashingEmbedder()
