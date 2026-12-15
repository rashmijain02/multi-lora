"""synthdata: domain-free PII detection, templating, fake replacement, and leakage gates.

Standard library only by default; Faker (``fake`` extra) and Presidio (``presidio`` extra) are
imported lazily and never download anything at runtime. See README.md.
"""

from .detect import (
    ENTITY_TYPES,
    DictEntry,
    DictionaryDetector,
    PatternDetector,
    Span,
    detect,
    iban_valid,
)
from .entities import Entity, EntityMap
from .leakage import LeakageResult, SourceIndex, build_index, check
from .render import (
    FakeRenderer,
    Rendered,
    Replacement,
    SynthdataError,
    fake,
    faker_available,
    placeholders,
)

__version__ = "0.1.0"
__all__ = [
    "ENTITY_TYPES", "DictEntry", "DictionaryDetector", "PatternDetector", "Span", "detect",
    "iban_valid", "Entity", "EntityMap", "LeakageResult", "SourceIndex", "build_index", "check",
    "FakeRenderer", "Rendered", "Replacement", "SynthdataError", "fake", "faker_available",
    "placeholders", "__version__",
]
