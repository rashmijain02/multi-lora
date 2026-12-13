"""Tiny offline embeddings so retrieval (RAG) works without any embedding service."""

from __future__ import annotations

import hashlib
import math
import re

from langchain_core.embeddings import Embeddings

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "do",
        "for",
        "from",
        "has",
        "have",
        "hi",
        "hello",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "please",
        "so",
        "that",
        "the",
        "their",
        "them",
        "this",
        "to",
        "us",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Lowercase words without common filler words; a plural 's' is dropped."""
    tokens = []
    for word in _TOKEN.findall(text.lower()):
        if word in _STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.append(word)
    return tokens


class HashingEmbeddings(Embeddings):
    """Bag-of-words vectors: each word is hashed to one of `size` slots, then normalized.

    Texts that share words get similar vectors. It is deterministic and needs no network,
    but it does not understand meaning the way a neural embedding model does.
    """

    def __init__(self, size: int = 512) -> None:
        if size < 8:
            raise ValueError("size must be at least 8")
        self.size = size

    def _slot(self, token: str) -> int:
        digest = hashlib.md5(token.encode("utf-8"), usedforsecurity=False).digest()
        return int.from_bytes(digest[:4], "big") % self.size

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.size
        for token in tokenize(text):
            vector[self._slot(token)] += 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            # Empty or all-filler text: use a fixed unit vector so similarity math stays defined.
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def get_embeddings() -> Embeddings:
    """Return the local embeddings used in both fake and live mode."""
    return HashingEmbeddings()
