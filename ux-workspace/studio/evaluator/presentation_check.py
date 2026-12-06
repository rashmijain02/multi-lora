"""Presentation check on a frozen revision snapshot (contracts §12, research R14/R16).

Reads the copy snapshot's ``index.html`` and the starter commit's ``index.html``, extracts the
heading element by the starter's fixed id (from the STARTER's ``starter.json``, never from the
learner copy, which could edit its own), and decides:

    pass  iff the copy's heading text is non-empty, <= 120 characters, differs from the
          starter's, and ``starters/<starter>`` head still equals the recorded starter_commit
    fail  heading_missing | heading_too_long | heading_unchanged | starter_changed

Stdlib only. Pure functions; the service does the I/O.
"""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
from pathlib import Path

GRADER_ID = "presentation-heading"
GRADER_VERSION = "1"
MAX_HEADING = 120
MAX_HTML_BYTES = 256 * 1024
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
        "track", "wbr"}


def grader_sha256() -> str:
    data = Path(__file__).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


class _Heading(HTMLParser):
    def __init__(self, heading_id: str) -> None:
        super().__init__(convert_charrefs=True)
        self.heading_id = heading_id
        self.depth = 0          # > 0 while inside the first matching element
        self.found = False
        self.done = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.done or tag in VOID:
            return
        if self.depth:
            self.depth += 1
        elif not self.found and dict(attrs).get("id") == self.heading_id:
            self.found, self.depth = True, 1

    def handle_endtag(self, tag: str) -> None:
        if self.depth and tag not in VOID:
            self.depth -= 1
            if self.depth == 0:
                self.done = True

    def handle_data(self, data: str) -> None:
        if self.depth and not self.done:
            self.parts.append(data)


def extract_heading(html: str, heading_id: str) -> str | None:
    """Whitespace-normalized text of the first element with ``id=heading_id``, else None."""
    parser = _Heading(heading_id)
    parser.feed(html)
    parser.close()
    if not parser.found:
        return None
    return " ".join("".join(parser.parts).split())


def check_presentation(copy_html: str, starter_html: str, heading_id: str, *,
                       starter_commit: str, starter_head: str | None) -> tuple[str, str]:
    """Return ``(status, reason_code)``; status is ``pass``, ``fail`` or ``infrastructure_error``."""
    starter_heading = extract_heading(starter_html, heading_id)
    if not starter_heading:
        return "infrastructure_error", "starter_heading_missing"
    if starter_head != starter_commit:
        return "fail", "starter_changed"
    heading = extract_heading(copy_html, heading_id)
    if not heading:
        return "fail", "heading_missing"
    if len(heading) > MAX_HEADING:
        return "fail", "heading_too_long"
    if heading == starter_heading:
        return "fail", "heading_unchanged"
    return "pass", "heading_changed"
