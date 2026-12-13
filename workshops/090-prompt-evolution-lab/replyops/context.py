# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Point-in-time drafting context over an approved synthetic snapshot (PROPOSAL.md section 4).

The context for a draft is the target incoming message plus every earlier message of the same
thread in the same approved snapshot. A message sent at or after the target's timestamp (other
than the target itself) is excluded: later replies are the hidden answer, and a message with
the same timestamp has uncertain availability, so strict mode leaves it out.

Timestamps alone are not trusted: every causal descendant of the target, or of any excluded
message, is excluded too (its ``in_reply_to``/``references`` chain reaches one of them), even
when it is stamped before the cutoff. Validation also flags a reply dated before its parent
(``CAUSAL_ORDER``), so such snapshots are not approved in the first place.

Messages are shown to the program under opaque context IDs (``ctx-1`` ... in chronological
order); a deterministic wrapper maps cited IDs back to message IDs and rejects any citation
outside the context. This module is standard-library only (no DSPy).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .errors import ReplyOpsError
from .records import EmailMessage, digest_json
from .registry import Snapshot

CONTEXT_SCHEMA = "replyops.context/1"
MAX_BODY_CHARS = 4000


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass(frozen=True)
class DraftContext:
    snapshot_id: str
    snapshot_digest: str
    thread_id: str
    target: EmailMessage
    messages: tuple[EmailMessage, ...]  # chronological, target last
    excluded_count: int

    @property
    def cutoff(self) -> str:
        return self.target.sent_at

    def context_ids(self) -> dict[str, EmailMessage]:
        return {f"ctx-{i}": m for i, m in enumerate(self.messages, start=1)}

    def id_for(self, message_id: str) -> str:
        for cid, message in self.context_ids().items():
            if message.message_id == message_id:
                return cid
        raise KeyError(message_id)

    @property
    def digest(self) -> str:
        """Digest of exactly what the program may see (IDs, content digests, cutoff)."""
        return digest_json({"schema": CONTEXT_SCHEMA, "snapshot_digest": self.snapshot_digest,
                            "thread_id": self.thread_id, "cutoff": self.cutoff,
                            "messages": [[cid, m.message_id, m.content_digest]
                                         for cid, m in self.context_ids().items()]})

    def render(self, ids: list[str] | None = None) -> str:
        """Text shown to the program: all context entries, or only ``ids``."""
        blocks = []
        for cid, m in self.context_ids().items():
            if ids is not None and cid not in ids:
                continue
            body = m.body_text if len(m.body_text) <= MAX_BODY_CHARS else (
                m.body_text[:MAX_BODY_CHARS] + "\n[truncated]")
            marker = " (target: reply to this message)" if m is self.target else ""
            blocks.append(f"[{cid}]{marker}\nSent: {m.sent_at}\nDirection: {m.direction}\n"
                          f"From: {m.from_addr}\nSubject: {m.subject}\n\n{body}")
        return "\n\n---\n\n".join(blocks)


def _parents(message: EmailMessage) -> set[str]:
    return {*message.references, *((message.in_reply_to,) if message.in_reply_to else ())}


def descendants_of(messages: list[EmailMessage] | tuple[EmailMessage, ...],
                   roots: set[str]) -> set[str]:
    """Message IDs whose reply chain (``in_reply_to``/``references``) reaches ``roots``.

    Walks the reply graph from the roots, so a reply to a reply to a root is included even
    when the intermediate ``references`` list is incomplete. The roots themselves are not
    returned unless they also descend from another root."""
    children: dict[str, list[str]] = {}
    for m in messages:
        for parent in _parents(m):
            children.setdefault(parent, []).append(m.message_id)
    found: set[str] = set()
    queue = list(roots)
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def build_context(snapshot: Snapshot, thread_id: str,
                  target_message_id: str | None = None) -> DraftContext:
    messages = snapshot.thread(thread_id)
    if not messages:
        raise ReplyOpsError("UNKNOWN_THREAD", "No such thread in the approved snapshot.")
    incoming = [m for m in messages if m.direction != "outbound"]
    if target_message_id is None:
        if not incoming:
            raise ReplyOpsError("NO_INCOMING_MESSAGE",
                                "Thread has no incoming message to answer.")
        target = incoming[-1]
    else:
        matches = [m for m in messages if m.message_id == target_message_id]
        if not matches:
            raise ReplyOpsError("UNKNOWN_MESSAGE", "No such message in this thread.")
        target = matches[0]
        if target.direction == "outbound":
            raise ReplyOpsError("TARGET_NOT_INCOMING", "The target must be an incoming message.")
    cutoff = _instant(target.sent_at)
    hidden = descendants_of(messages, {target.message_id} | {
        m.message_id for m in messages if m is not target and _instant(m.sent_at) >= cutoff})
    before = [m for m in messages if m is not target and _instant(m.sent_at) < cutoff
              and m.message_id not in hidden]
    context = (*before, target)
    # Defense in depth: nothing after the cutoff may ever reach the program.
    if any(_instant(m.sent_at) > cutoff for m in context):
        raise ReplyOpsError("CUTOFF_VIOLATION", "Context contains a message after the cutoff.")
    return DraftContext(snapshot_id=snapshot.snapshot_id,
                        snapshot_digest=snapshot.snapshot_digest, thread_id=thread_id,
                        target=target, messages=tuple(context),
                        excluded_count=len(messages) - len(context))
