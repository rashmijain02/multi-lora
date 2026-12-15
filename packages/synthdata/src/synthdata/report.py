"""Manifest helpers: counts, codes, and detector versions, never original values."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from importlib import metadata
from typing import Any


def detector_versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in ("synthdata", "faker", "presidio-analyzer", "spacy", "en-core-web-sm"):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def presidio_status() -> dict[str, Any]:
    from . import presidio

    reason = presidio.unavailable_reason()
    return {"available": reason is None, "reason": reason, "languages": ["en"],
            "note": "Presidio uses the English spaCy model only; other languages rely on the "
                    "dictionary and pattern detectors"}


class Tally:
    """Accumulates per-scope counts for a manifest (types, detectors, codes, stats)."""

    def __init__(self) -> None:
        self.entities_by_type: Counter = Counter()
        self.entities_by_detector: Counter = Counter()
        self.codes: Counter = Counter()
        self.stats: Counter = Counter()
        self.scopes = 0

    def add_scope(self, entity_map: Any, codes: dict[str, int] | None = None) -> None:
        self.scopes += 1
        for e in entity_map.entities.values():
            self.entities_by_type[e.type] += 1
            for d in e.detectors:
                self.entities_by_detector[d] += 1
        self.stats.update(entity_map.stats)
        if codes:
            self.codes.update(codes)

    def as_dict(self) -> dict[str, Any]:
        return {"scopes": self.scopes,
                "entities_by_type": dict(sorted(self.entities_by_type.items())),
                "entities_by_detector": dict(sorted(self.entities_by_detector.items())),
                "codes": dict(sorted(self.codes.items())), "stats": dict(sorted(
                    self.stats.items()))}


def merge_counts(items: Iterable[dict[str, int]]) -> dict[str, int]:
    total: Counter = Counter()
    for item in items:
        total.update(item)
    return dict(sorted(total.items()))
