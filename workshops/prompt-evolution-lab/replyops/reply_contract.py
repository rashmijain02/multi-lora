# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The reply contract shared by every drafting program: one strict JSON object.

    {"priority": "high", "tags": ["IT Support"], "subject": "Re: ...", "body": "Hello, ..."}

* ``priority``: exactly one of ``low``, ``medium``, ``high``;
* ``tags``: one or more unique tags, each a non-empty one-line string. With an allowed set
  (``triage_reply``: the helpdesk queues) every tag must be in it;
* ``subject``: one non-empty line;
* ``body``: the non-empty reply text.

Parsing is strict ``json.loads`` of the whole text: no code fences, no prose around the
object, no missing, extra or duplicate key, no ``NaN``/``Infinity``, exact enum spellings.
Anything else is ``INVALID_PROGRAM_OUTPUT``; nothing is repaired or retried.
"""

from __future__ import annotations

import json
from typing import Any

from .errors import ReplyOpsError

KEYS = ("priority", "tags", "subject", "body")
PRIORITIES = ("low", "medium", "high")
MAX_SUBJECT_CHARS = 300
MAX_BODY_CHARS = 20000


def _invalid(message: str) -> ReplyOpsError:
    return ReplyOpsError("INVALID_PROGRAM_OUTPUT", message)


def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse_reply(text: Any, *, allowed_tags: tuple[str, ...] | None = None) -> dict[str, Any]:
    """The validated reply object (see the module docstring)."""
    if not isinstance(text, str):
        raise _invalid("The model returned no text.")
    try:
        value = json.loads(text, parse_constant=_reject_constant,
                           object_pairs_hook=_no_duplicates)
    except ValueError:
        raise _invalid("The model output is not one strict JSON object.") from None
    if not isinstance(value, dict) or set(value) != set(KEYS):
        raise _invalid("The reply must have exactly priority, tags, subject and body.")
    priority, tags = value["priority"], value["tags"]
    if not isinstance(priority, str) or priority not in PRIORITIES:
        raise _invalid("The reply has an unknown priority.")
    if (not isinstance(tags, list) or not tags or len(set(map(str, tags))) != len(tags)
            or not all(isinstance(t, str) and t.strip() and "\n" not in t for t in tags)):
        raise _invalid("The reply tags must be one or more unique one-line strings.")
    if allowed_tags is not None and any(t not in allowed_tags for t in tags):
        raise _invalid("The reply has an unknown tag.")
    subject, body = value["subject"], value["body"]
    if (not isinstance(subject, str) or not subject.strip() or "\n" in subject.strip()
            or len(subject) > MAX_SUBJECT_CHARS):
        raise _invalid("The reply subject must be one non-empty line.")
    if not isinstance(body, str) or not body.strip():
        raise _invalid("The reply has an empty body.")
    if len(body) > MAX_BODY_CHARS:
        raise _invalid("The reply body exceeds the size limit.")
    return {"priority": priority, "tags": list(tags), "subject": subject.strip(),
            "body": body.strip()}


def dumps(priority: str, tags: list[str], subject: str, body: str) -> str:
    """The canonical JSON text of a reply (used by the offline fake LMs)."""
    return json.dumps({"priority": priority, "tags": tags, "subject": subject, "body": body})
