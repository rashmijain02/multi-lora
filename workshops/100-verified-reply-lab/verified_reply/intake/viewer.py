"""Read-only side-by-side data viewer: corpus rows vs our conversion, overlay vs real mail.

Everything is local: Parquet originals from ``artifacts/corpus/<tier>/``, the routed gate store
``artifacts/intake/<tier>/gate.sqlite3`` (opened with ``mode=ro``), ``mailboxes.json`` and the
overlay files. The only file this module writes is its own cache,
``artifacts/viewer/<tier>/index.sqlite3``:

* ``rows``: one entry per Parquet row in dataset order with its file, row group, and offset (from
  the Parquet metadata), so any row is read back by decoding one row group.
* ``items``: the mailbox items each row produced. The keys are derived by running the rows
  through :func:`mailboxes.mailbox_items` itself with the persons recorded in ``mailboxes.json``,
  so they follow exactly the same rules as ``vrl mailbox build`` (duplicates dropped, active
  windows, one copy per owner and Message-ID). The build then checks every derived key against
  the gate store and records how many were missing; routes come from the store's latest
  decisions.

Rendered ``.eml`` text is produced with :func:`mailboxes.to_email` and the same headers that
``vrl mailbox export`` writes, then parsed back with the standard library to compare it with the
original record field by field.
"""

from __future__ import annotations

import difflib
import json
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import corpus, mailboxes, overlay
from .facts import ROUTES

WORKSHOP = Path(__file__).resolve().parents[2]
VIEWER_ROOT = WORKSHOP / "artifacts" / "viewer"
STATIC = Path(__file__).resolve().with_name("viewer_static")
INDEX_SCHEMA = "viewer-index/1"
VIEW_TIERS = ("10k", "1m")
HOST = "127.0.0.1"
DEFAULT_PORT = 8797
CORPUS_LABEL = "Sinabis corpus (LLM-generated dataset, CC BY 4.0)"
SYNTHETIC_LABEL = "synthetic (workshop overlay, AI-authored template, not human-reviewed)"
SEARCH_SCAN = 200_000
COUNT_CAP = 100_000
MAX_NEIGHBOURS = 10
INDEX_COLUMNS = ("idx", "date", "lang", "subject", "from", "to", "cc", "message_id",
                 "duplicate_of")
HEADER_COLUMNS = ("idx", "date", "lang", "subject", "from", "to", "cc", "message_id",
                  "in_reply_to", "body")
THREAD_COLUMNS = ("idx", "date", "from", "message_id", "in_reply_to", "duplicate_of")
NOT_CARRIED = ("file", "case_id", "case_kind", "model_tag", "model", "words", "bytes", "text")
CSP = "default-src 'self'"
STATIC_FILES = {"/": ("index.html", "text/html; charset=utf-8"),
                "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/static/app.css": ("app.css", "text/css; charset=utf-8")}

INDEX_DDL = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (file_no INTEGER PRIMARY KEY, path TEXT NOT NULL,
    first_pos INTEGER NOT NULL, rows INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rows (pos INTEGER PRIMARY KEY, file_no INTEGER NOT NULL,
    rg INTEGER NOT NULL, off INTEGER NOT NULL, idx INTEGER, date TEXT, lang TEXT, subject TEXT,
    sender TEXT, sender_name TEXT, org_kind TEXT, dup TEXT, n_items INTEGER NOT NULL,
    why_none TEXT);
CREATE TABLE IF NOT EXISTS items (message_key TEXT PRIMARY KEY, pos INTEGER NOT NULL,
    owner TEXT NOT NULL, folder TEXT NOT NULL, route TEXT, deciding_rule TEXT);
"""
INDEX_INDEXES = """
CREATE INDEX IF NOT EXISTS rows_idx ON rows(idx);
CREATE INDEX IF NOT EXISTS rows_lang ON rows(lang, pos);
CREATE INDEX IF NOT EXISTS rows_org ON rows(org_kind, pos);
CREATE INDEX IF NOT EXISTS items_pos ON items(pos);
CREATE INDEX IF NOT EXISTS items_owner ON items(owner, pos);
CREATE INDEX IF NOT EXISTS items_route ON items(route, pos);
"""


class ViewerError(RuntimeError):
    """A prerequisite is missing or a request is invalid; the message names the repair."""


class PortInUse(ViewerError):
    pass


# ------------------------------------------------------------------------------ small helpers

def default_tier(corpus_root: Path | None = None) -> str:
    """``1m`` when its corpus is fetched, otherwise ``10k``."""
    return "1m" if corpus.manifest_path("1m", corpus_root).exists() else "10k"


def index_path(tier: str, root: Path | None = None) -> Path:
    return (root or VIEWER_ROOT) / tier / "index.sqlite3"


def open_ro(path: str | Path) -> sqlite3.Connection:
    """Open an existing SQLite file read-only; any write raises ``sqlite3.OperationalError``."""
    p = Path(path).resolve()
    if not p.exists():
        raise ViewerError(f"{p.name} not found; build the tier first with `uv run vrl mailbox "
                          "build --tier <tier> --with-overlay` and `uv run vrl intake route`")
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _naive_utc(table: Any) -> Any:
    """Drop the UTC zone from timestamp columns (Windows has no tzdata; the corpus is UTC)."""
    import pyarrow as pa

    cols = []
    for col in table.columns:
        if pa.types.is_timestamp(col.type) and col.type.tz:
            col = col.cast(pa.timestamp(col.type.unit))
        cols.append(col)
    return pa.Table.from_arrays(cols, names=table.column_names)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(WORKSHOP).as_posix()
    except ValueError:
        return path.name


def corpus_header(row: dict) -> dict:
    """The header dict ``mailboxes.corpus_headers`` builds for one row (same fields, same rules)."""
    sender, sname = corpus._addr(row.get("from"))
    return {
        "from": sender, "from_name": sname,
        "to": [(n, a) for a, n in map(corpus._addr, row.get("to") or [])],
        "cc": [(n, a) for a, n in map(corpus._addr, row.get("cc") or [])],
        "subject": row.get("subject") or "", "date": corpus._iso(row.get("date")),
        "message_id": row.get("message_id") or "", "in_reply_to": row.get("in_reply_to"),
        "lang": row.get("lang") or "en", "body": row.get("body") or "",
    }


def export_extra(facts: dict, decision: dict | None) -> dict:
    """The ``X-VRL-*`` headers ``mailboxes.export`` adds to every exported message."""
    auth = facts.get("auth") or {}
    return {"X-VRL-Message-Key": facts.get("message_key"), "X-VRL-Source": facts.get("source"),
            "X-VRL-Auth-Simulated": "true" if auth.get("simulated") else None,
            "X-VRL-Auth-Result": auth.get("result"),
            "X-VRL-Route": (decision or {}).get("route")}


def render(header: dict, body: str, extra: dict) -> tuple[bytes, Any]:
    """Render as ``vrl mailbox export`` does and parse the bytes back with the stdlib."""
    data = mailboxes.to_email(header, body, extra).as_bytes()
    return data, BytesParser(policy=policy.default).parsebytes(data)


def mail_view(msg: Any) -> dict:
    """The headers a mail client shows, decoded from our rendered .eml, plus its body."""
    return {"from": _parsed_addrs(msg, "From"), "to": _parsed_addrs(msg, "To"),
            "cc": _parsed_addrs(msg, "Cc"), "date": _parsed_date(msg),
            "subject": str(msg["Subject"] or ""), "body": _decoded_body(msg)}


def original_mail_view(row: dict) -> dict:
    """The same client view, taken straight from the dataset row (no conversion)."""
    return {"from": _orig_addrs([row.get("from")] if row.get("from") else []),
            "to": _orig_addrs(row.get("to")), "cc": _orig_addrs(row.get("cc")),
            "date": corpus._iso(row.get("date")), "subject": row.get("subject") or "",
            "body": row.get("body") or ""}


def _decoded_body(msg: Any) -> str:
    part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    return part.get_content() if part is not None else ""


def _attachment_parts(msg: Any) -> list[str]:
    return [f"{p.get_filename() or '(no name)'} ({p.get_content_type()})"
            for p in msg.iter_attachments()] if msg.is_multipart() else []


def _addr_text(name: str, email: str) -> str:
    return f"{name} <{email}>" if name else f"<{email}>"


def _parsed_addrs(msg: Any, name: str) -> list[str]:
    header = msg[name]
    if header is None:
        return []
    out = []
    for group in header.groups:
        if group.display_name is not None and not group.addresses:
            out.append(f"(empty group {group.display_name or ''}:;)")
        for a in group.addresses:
            out.append(_addr_text(a.display_name, a.addr_spec))
    return out


def _orig_addrs(entries: Any) -> list[str]:
    out = []
    for e in entries or []:
        e = e or {}
        out.append(_addr_text(e.get("name") or "", e.get("email") or ""))
    return out


def _parsed_date(msg: Any) -> str:
    if msg["Date"] is None:
        return ""
    return parsedate_to_datetime(str(msg["Date"])).astimezone(UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def compare(row: dict, msg: Any) -> dict:
    """Field-by-field comparison of an original Parquet row with our rendered, re-parsed .eml.

    ``kind`` is ``mismatch`` when a value differs, ``info`` when a column is deliberately not
    carried into the .eml, ``same`` otherwise.
    """
    fields = []

    def add(name: str, orig: Any, ours: Any, note: str = "", kind: str | None = None) -> None:
        if kind is None:
            kind = "same" if orig == ours else "mismatch"
        fields.append({"field": name, "original": orig, "ours": ours, "kind": kind,
                       "note": note})

    sender = row.get("from") or {}
    orig_from = _addr_text(sender.get("name") or "", sender.get("email") or "")
    ours_from = (_parsed_addrs(msg, "From") or [""])[0]
    note = ""
    if orig_from != ours_from:
        if not sender.get("email"):
            note = "name-only sender: rendered as an undisclosed group"
        elif orig_from.lower() == ours_from.lower():
            note = "address lower-cased"
    orig_subject = row.get("subject") or ""
    ours_subject = str(msg.get("Subject", ""))
    add("subject", orig_subject, ours_subject,
        "leading/trailing whitespace trimmed by the header"
        if orig_subject != ours_subject and orig_subject.strip() == ours_subject.strip() else "")
    add("from", orig_from, ours_from, note)
    for name in ("to", "cc"):
        orig = _orig_addrs(row.get(name))
        ours = _parsed_addrs(msg, name.capitalize())
        lnote = ""
        if any(not (e or {}).get("email") for e in row.get(name) or []):
            lnote = "name-only recipient rendered as an undisclosed group"
        elif orig != ours and [a.lower() for a in orig] == [a.lower() for a in ours]:
            lnote = "address lower-cased"
        add(name, orig, ours, lnote)
    raw_date = row.get("date")
    orig_date = _jsonable(raw_date) if isinstance(raw_date, datetime) else str(raw_date or "")
    ours_date = _parsed_date(msg)
    same_second = corpus._iso(raw_date) == ours_date
    add("date", orig_date, ours_date,
        "sub-second part dropped (RFC 5322 dates have second precision)"
        if same_second and orig_date != ours_date else "",
        "same" if same_second else "mismatch")
    add("message_id", row.get("message_id") or "",
        str(msg.get("Message-ID", "")).strip().strip("<>"))
    add("in_reply_to", row.get("in_reply_to") or "",
        str(msg.get("In-Reply-To", "") or "").strip().strip("<>"))
    lang = row.get("lang")
    ours_lang = str(msg.get("Content-Language", "") or "")
    add("lang", lang or "", ours_lang,
        "missing language rendered as en" if not lang else
        "no Content-Language header in the .eml (mailboxes.to_email sets it before set_content, "
        "which drops Content-* headers); the gate facts keep the language"
        if not ours_lang else "")
    body = row.get("body") or ""
    ours_body = _decoded_body(msg)
    identical = body == ours_body
    body_note = ""
    if not identical:
        if body.replace("\r\n", "\n").rstrip("\n") == ours_body.rstrip("\n"):
            body_note = "line endings or final newline only"
        else:
            body_note = "content differs"
    add("body_length", len(body), len(ours_body))
    add("body_identical", True, identical, body_note, "same" if identical else "mismatch")
    atts = [f"{a.get('filename')} ({a.get('content_type')}, {a.get('bytes')} bytes)"
            for a in row.get("attachments") or []]
    add("attachments", atts, _attachment_parts(msg),
        "attachments are not rendered as MIME parts; the gate facts keep type and size"
        if atts else "")
    method = row.get("calendar_method") or ""
    cal = [p for p in msg.walk() if p.get_content_type() == "text/calendar"]
    add("calendar_method", method, "text/calendar part" if cal else "",
        "calendar method kept only in the gate facts (marker calendar)" if method else "",
        "same" if bool(method) == bool(cal) else "mismatch")
    text = row.get("text")
    if text is not None:
        extra = len(text) - len(body)
        if text == body:
            note = "text and body are identical"
        elif extra > 0 and text.startswith(body.rstrip()):
            note = ("the .eml uses the body column; "
                    f"text = body plus {extra} chars (footer/disclaimer)")
        elif text.rstrip() == body.rstrip():
            note = "text and body differ only in trailing whitespace"
        else:
            note = "text differs from body"
        add("text_vs_body", f"text column: {len(text)} chars", f"body rendered: {len(body)} chars",
            note, "info")
    carried = [c for c in NOT_CARRIED if c in row and c != "text"]
    if carried:
        add("not_carried", ", ".join(carried), "", "dataset columns not written into the .eml",
            "info")
    diff = []
    if not identical:
        diff = list(difflib.unified_diff(body.splitlines(), ours_body.splitlines(),
                                         "original body", "our .eml body", lineterm="", n=2))
        if not diff:
            diff = [f"(only line endings/final newline differ: original ends {body[-2:]!r}, "
                    f"ours ends {ours_body[-2:]!r})"]
        diff = diff[:400]
    return {"fields": fields, "body_identical": identical, "diff": diff,
            "mismatches": [f["field"] for f in fields if f["kind"] == "mismatch"]}


_GR = r"gr(?:u|ü|ue)(?:ss|ß)"
_CLOSINGS = re.compile(
    r"^\s*(?:best|kind|warm)?\s*(?:regards|wishes|cheers|thanks|thank you|sincerely|"
    rf"mit freundlichen {_GR}en|viele {_GR}e|beste {_GR}e|{_GR}|lg|"
    r"cordialement|bien (?:à|a) vous|bonne journ(?:é|e)e|a\+|salutations|"
    r"cordiali saluti|saluti|distinti saluti|un saluto|grazie)(?=\W|$)",
    re.IGNORECASE)


def signature_present(body: str) -> bool:
    """Heuristic: a sign-off word, a ``-- `` delimiter, or a role line in the own text."""
    own = re.split(r"^\s*(-{5,}|>|_{5,})", body or "", maxsplit=1, flags=re.MULTILINE)[0]
    lines = [ln for ln in own.splitlines() if ln.strip()]
    tail = lines[-12:]
    if any(ln.rstrip() == "--" for ln in tail) or any(_CLOSINGS.match(ln) for ln in tail):
        return True
    return bool(mailboxes.signature_roles(own))


def message_stats(header: dict, body: str, msg: Any, facts: dict | None = None) -> dict:
    lang = (facts or {}).get("lang") or header.get("lang") or ""
    return {
        "body_chars": len(body or ""),
        "body_lines": len((body or "").splitlines()),
        "lang": lang,
        "quoted_history": corpus.has_quoted_history(body or ""),
        "signature": signature_present(body or ""),
        "headers": sorted({k for k in msg.keys()}, key=str.lower),
        "recipients": len(header.get("to") or []) + len(header.get("cc") or []),
        "attachments": len(_attachment_parts(msg)),
    }


def _why_none(row: dict, by_addr: dict[str, dict]) -> str:
    """Best-effort explanation for a row that produced no mailbox item."""
    dup = row.get("duplicate_of")
    if dup:
        return (f"duplicate copy (duplicate_of {dup}); duplicates are dropped before mailboxes "
                "are built")
    date = corpus._iso(row.get("date"))
    parts = []
    sender, _ = corpus._addr(row.get("from"))
    if not sender:
        parts.append("the sender has no address (name-only sender), so there is no Sent copy")
    elif sender in by_addr:
        p = by_addr[sender]
        if p["active_from"] <= date <= p["active_to"]:
            parts.append("the Sent copy was already made from an earlier row with the same "
                         "Message-ID")
        else:
            parts.append("the sender's active window does not include this date")
    else:
        parts.append("the sender is not a mailbox owner")
    recips = [a for a, _ in map(corpus._addr, (row.get("to") or []) + (row.get("cc") or []))]
    named = [a for a in recips if a]
    if not recips:
        parts.append("there are no To/Cc recipients")
    if len(named) < len(recips):
        parts.append(f"{len(recips) - len(named)} recipient(s) have no address")
    not_owner = [a for a in named if a not in by_addr]
    outside = [a for a in named if a in by_addr and not (
        by_addr[a]["active_from"] <= date <= by_addr[a]["active_to"])]
    seen = [a for a in named if a in by_addr and a not in outside]
    if not_owner:
        parts.append(f"{len(not_owner)} recipient(s) never sent mail, so have no mailbox")
    if outside:
        parts.append(f"{len(outside)} recipient(s) outside their active window (first to last "
                     "sent message)")
    if seen:
        parts.append(f"{len(seen)} recipient(s) already received an earlier row with the same "
                     "Message-ID")
    return "; ".join(parts) or "not determinable"


# ---------------------------------------------------------------------------------- the index

def _signature(manifest: dict, info: dict) -> str:
    return json.dumps({"schema": INDEX_SCHEMA, "revision": manifest.get("revision"),
                       "files": [[f["path"], f["sha256"]] for f in manifest["files"]],
                       "mailboxes_built_at": info.get("built_at")}, sort_keys=True)


def _gate_signature(gate_path: Path) -> str:
    st = gate_path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _connect_index(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path.resolve().as_uri(), uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(INDEX_DDL)
    return conn


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                 (key, value if isinstance(value, str) else json.dumps(value)))


def build_index(
    tier: str,
    *,
    corpus_root: Path | None = None,
    state_root: Path | None = None,
    gate_path: Path | None = None,
    root: Path | None = None,
    rebuild: bool = False,
    out: Callable[[str], None] = print,
) -> Path:
    """Build (or resume, or reuse) the viewer index for ``tier``; returns its path.

    Rows and items are committed per Parquet file; an interrupted build resumes at the first
    unfinished file (earlier files are replayed through ``mailbox_items`` without writing, so its
    Message-ID de-duplication state is exact). Routes are refreshed whenever the gate store file
    changes.
    """
    import pyarrow.parquet as pq

    from .orgs import load_orgs

    manifest = corpus.load_manifest(tier, corpus_root)
    info = mailboxes.load_mailboxes(tier, state_root)
    gate_path = gate_path or mailboxes.tier_state_dir(tier, state_root) / "gate.sqlite3"
    if not gate_path.exists():
        raise ViewerError(f"gate store for tier {tier} not found; run `uv run vrl mailbox build "
                          f"--tier {tier} --with-overlay` and `uv run vrl intake route --tier "
                          f"{tier}`")
    path = index_path(tier, root)
    sig = _signature(manifest, info)
    if rebuild or (path.exists() and _stored_signature(path) not in (None, sig)):
        for suffix in ("", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    conn = _connect_index(path)
    try:
        _set_meta(conn, "signature", sig)
        conn.commit()
        if _meta(conn, "rows_done") != "1":
            _build_rows(conn, tier, manifest, info, corpus_root, load_orgs(), out, pq)
        if _meta(conn, "threads_done") != "1":
            _build_threads(conn, tier, manifest, corpus_root, out, pq)
        if _meta(conn, "people_done") != "1":
            _build_people(conn, tier, manifest, corpus_root, out, pq)
        gsig = _gate_signature(gate_path)
        if _meta(conn, "routes_signature") != gsig:
            _build_routes(conn, gate_path, out)
            _set_meta(conn, "routes_signature", gsig)
            conn.commit()
    finally:
        conn.close()
    return path


def _stored_signature(path: Path) -> str | None:
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT v FROM meta WHERE k='signature'").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return ""
    return row[0] if row else None


def _build_rows(conn, tier, manifest, info, corpus_root, orgs, out, pq) -> None:
    started = time.perf_counter()
    persons = [dict(p) for p in info["persons"]]
    by_addr = {p["address"]: p for p in persons}
    done = {r[0] for r in conn.execute("SELECT file_no FROM files")}
    files = [corpus.tier_dir(tier, corpus_root) / f["path"] for f in manifest["files"]]
    total = sum(pq.ParquetFile(f).metadata.num_rows for f in files)
    out(f"viewer index {tier}: {total:,} rows in {len(files)} file(s)"
        + (f"; resuming after {len(done)} finished file(s)" if done else ""))
    cur: dict[str, Any] = {"row": None}
    rows_buf: list[tuple] = []
    items_buf: list[tuple] = []

    def finish_prev() -> None:
        row = cur.get("row")
        if row is None or not cur["write"]:
            return
        sender, sname = corpus._addr(row.get("from"))
        domain = corpus.domain_of(sender)
        rows_buf.append((
            cur["pos"], cur["file_no"], cur["rg"], cur["off"], row.get("idx"),
            corpus._iso(row.get("date")), row.get("lang") or "", row.get("subject") or "",
            sender, sname, orgs.kind(domain) if domain else "external-unknown",
            row.get("duplicate_of") or None, cur["n"],
            None if cur["n"] else _why_none(row, by_addr)))
        cur["row"] = None

    def flush() -> None:
        conn.executemany("INSERT OR REPLACE INTO rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         rows_buf)
        conn.executemany("INSERT OR REPLACE INTO items (message_key, pos, owner, folder) "
                         "VALUES (?,?,?,?)", items_buf)
        rows_buf.clear()
        items_buf.clear()

    def feed():
        pos = 0
        for file_no, fpath in enumerate(files):
            t0 = time.perf_counter()
            pf = pq.ParquetFile(fpath)
            write = file_no not in done
            first = pos
            for rg in range(pf.num_row_groups):
                table = _naive_utc(pf.read_row_group(
                    rg, columns=[c for c in INDEX_COLUMNS if c in pf.schema_arrow.names]))
                for off, row in enumerate(table.to_pylist()):
                    finish_prev()
                    cur.update(row=row, pos=pos, file_no=file_no, rg=rg, off=off, n=0,
                               write=write)
                    yield row
                    pos += 1
                    if len(rows_buf) >= 50_000:
                        flush()
            finish_prev()
            if write:
                flush()
                conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                             (file_no, _rel(fpath), first, pos - first))
                conn.commit()
                out(f"  file {file_no + 1}/{len(files)}: {pos - first:,} rows indexed in "
                    f"{time.perf_counter() - t0:.1f} s (total {pos:,}/{total:,}, "
                    f"{time.perf_counter() - started:.0f} s)")
            else:
                out(f"  file {file_no + 1}/{len(files)}: already indexed, replayed")

    for facts, _body in mailboxes.mailbox_items(feed(), persons, tier=tier, orgs=orgs):
        cur["n"] += 1
        if cur["write"]:
            items_buf.append((facts["message_key"], cur["pos"], facts["owner"], facts["folder"]))
    flush()
    out("  creating lookup indexes")
    conn.executescript(INDEX_INDEXES)
    _set_meta(conn, "rows_done", "1")
    _set_meta(conn, "rows_seconds", round(time.perf_counter() - started, 1))
    conn.commit()


def _build_threads(conn, tier, manifest, corpus_root, out, pq) -> None:
    """Message-ID and In-Reply-To per non-duplicate row, for reply and ancestor lookups."""
    started = time.perf_counter()
    conn.execute("DROP TABLE IF EXISTS threads")
    conn.execute("CREATE TABLE threads (pos INTEGER PRIMARY KEY, idx INTEGER, message_id TEXT, "
                 "in_reply_to TEXT, sender TEXT, date TEXT)")
    pos = 0
    buf: list[tuple] = []
    for f in manifest["files"]:
        pf = pq.ParquetFile(corpus.tier_dir(tier, corpus_root) / f["path"])
        cols = [c for c in THREAD_COLUMNS if c in pf.schema_arrow.names]
        for rg in range(pf.num_row_groups):
            for row in _naive_utc(pf.read_row_group(rg, columns=cols)).to_pylist():
                if not row.get("duplicate_of"):
                    buf.append((pos, row.get("idx"), row.get("message_id") or None,
                                row.get("in_reply_to") or None, corpus._addr(row.get("from"))[0],
                                corpus._iso(row.get("date"))))
                pos += 1
            if len(buf) >= 50_000:
                conn.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?)", buf)
                buf.clear()
    conn.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?)", buf)
    conn.execute("CREATE INDEX threads_mid ON threads(message_id)")
    conn.execute("CREATE INDEX threads_irt ON threads(in_reply_to, date)")
    _set_meta(conn, "threads_done", "1")
    conn.commit()
    out(f"  thread index (Message-ID, In-Reply-To): {pos:,} rows in "
        f"{time.perf_counter() - started:.1f} s")


def _build_people(conn, tier, manifest, corpus_root, out, pq) -> None:
    """Every name and address in From/To/Cc (most frequent name per address; name-only too).

    This is the corpus dictionary the PII scrubber matches first (``privacy.py``).
    """
    from collections import Counter

    started = time.perf_counter()
    pairs: Counter = Counter()
    name_only: Counter = Counter()
    for f in manifest["files"]:
        pf = pq.ParquetFile(corpus.tier_dir(tier, corpus_root) / f["path"])
        cols = [c for c in ("from", "to", "cc") if c in pf.schema_arrow.names]
        for rg in range(pf.num_row_groups):
            for row in pf.read_row_group(rg, columns=cols).to_pylist():
                for entry in [row.get("from"), *(row.get("to") or []), *(row.get("cc") or [])]:
                    addr, name = corpus._addr(entry)
                    if addr:
                        pairs[(addr, name)] += 1
                    elif name:
                        name_only[name] += 1
    best: dict[str, tuple[str, int]] = {}
    totals: Counter = Counter()
    for (addr, name), n in pairs.items():
        totals[addr] += n
        if name and (addr not in best or n > best[addr][1]):
            best[addr] = (name, n)
    conn.execute("DROP TABLE IF EXISTS people")
    conn.execute("DROP TABLE IF EXISTS people_name_only")
    conn.execute("CREATE TABLE people (address TEXT PRIMARY KEY, name TEXT, n INTEGER)")
    conn.execute("CREATE TABLE people_name_only (name TEXT PRIMARY KEY, n INTEGER)")
    conn.executemany("INSERT INTO people VALUES (?,?,?)",
                     [(a, best.get(a, ("", 0))[0], n) for a, n in sorted(totals.items())])
    conn.executemany("INSERT INTO people_name_only VALUES (?,?)", sorted(name_only.items()))
    _set_meta(conn, "people_done", "1")
    conn.commit()
    out(f"  people dictionary: {len(totals):,} addresses, {len(name_only):,} name-only senders "
        f"or recipients in {time.perf_counter() - started:.1f} s")


def _build_routes(conn: sqlite3.Connection, gate_path: Path, out: Callable[[str], None]) -> None:
    t0 = time.perf_counter()
    out("  reading current decisions and checking derived keys against the gate store "
        "(read-only)")
    conn.execute("ATTACH DATABASE ? AS gate", (gate_path.resolve().as_uri() + "?mode=ro",))
    try:
        conn.execute("DROP TABLE IF EXISTS temp.routes")
        conn.execute(
            "CREATE TEMP TABLE routes AS SELECT d.message_key AS k, d.route, d.deciding_rule "
            "FROM gate.decisions d JOIN (SELECT message_key, MAX(seq) AS seq FROM "
            "gate.decisions GROUP BY message_key) l ON l.seq = d.seq")
        conn.execute("CREATE INDEX temp.routes_k ON routes(k)")
        conn.execute("UPDATE items SET route = NULL, deciding_rule = NULL")
        conn.execute("UPDATE items SET route = r.route, deciding_rule = r.deciding_rule "
                     "FROM temp.routes r WHERE r.k = items.message_key")
        has_sent = conn.execute("SELECT 1 FROM gate.sqlite_master WHERE name='vrl_sent'"
                                ).fetchone() is not None
        missing_inbox = conn.execute(
            "SELECT COUNT(*) FROM items i WHERE i.folder='Inbox' AND NOT EXISTS "
            "(SELECT 1 FROM gate.messages m WHERE m.message_key = i.message_key)").fetchone()[0]
        missing_sent = conn.execute(
            "SELECT COUNT(*) FROM items i WHERE i.folder='Sent' AND NOT EXISTS "
            "(SELECT 1 FROM gate.vrl_sent s WHERE s.message_key = i.message_key)").fetchone()[0] \
            if has_sent else None
        store_inbox = conn.execute(
            "SELECT COUNT(*) FROM gate.messages WHERE message_key NOT LIKE '%:ov-%'"
        ).fetchone()[0]
        derived_inbox = conn.execute("SELECT COUNT(*) FROM items WHERE folder='Inbox'"
                                     ).fetchone()[0]
        conn.execute("DROP TABLE temp.routes")
        conn.commit()
    finally:
        conn.execute("DETACH DATABASE gate")
    check = {"derived_inbox": derived_inbox, "store_corpus_inbox": store_inbox,
             "derived_inbox_missing_in_store": missing_inbox,
             "derived_sent_missing_in_store": missing_sent,
             "seconds": round(time.perf_counter() - t0, 1)}
    _set_meta(conn, "store_check", check)
    out(f"  derived {derived_inbox:,} inbox items; the store has {store_inbox:,} corpus inbox "
        f"items; missing in store: inbox {missing_inbox:,}, sent {missing_sent}")


# --------------------------------------------------------------------------------- the viewer

class Viewer:
    """Read-only queries behind the HTTP API (thread-safe through one lock)."""

    def __init__(
        self,
        tier: str,
        *,
        corpus_root: Path | None = None,
        state_root: Path | None = None,
        gate_path: Path | None = None,
        index_root: Path | None = None,
        rebuild: bool = False,
        out: Callable[[str], None] = print,
    ) -> None:
        if tier not in VIEW_TIERS:
            raise ViewerError(f"tier must be one of {', '.join(VIEW_TIERS)} (the mini fixtures "
                              "have no Parquet originals)")
        self.tier = tier
        self.corpus_root = corpus_root
        self.state_root = state_root
        self.manifest = corpus.load_manifest(tier, corpus_root)
        self.info = mailboxes.load_mailboxes(tier, state_root)
        self.gate_path = gate_path or mailboxes.tier_state_dir(tier, state_root) / "gate.sqlite3"
        started = time.perf_counter()
        self.index_file = build_index(tier, corpus_root=corpus_root, state_root=state_root,
                                      gate_path=self.gate_path, root=index_root,
                                      rebuild=rebuild, out=out)
        self.index_seconds = round(time.perf_counter() - started, 1)
        self.idx = open_ro(self.index_file)
        self.gate = open_ro(self.gate_path)
        self.lock = threading.Lock()
        self.files = {r["file_no"]: r["path"] for r in self.idx.execute("SELECT * FROM files")}
        self.total = self.idx.execute("SELECT COUNT(*) FROM rows").fetchone()[0]
        self._pf: dict[int, Any] = {}
        self._rg: OrderedDict[tuple, Any] = OrderedDict()
        self.rg_cache = 6
        self._rulesets: dict[str, Any] = {}
        self._protections: Any = None
        self._orgs: Any = None
        self.overlay = overlay.load_injected(tier, state_root)
        self.persons = {p["person_id"]: p for p in self.info["persons"]}

    def close(self) -> None:
        self.idx.close()
        self.gate.close()

    # ------------------------------------------------------------- raw access

    def _parquet(self, file_no: int) -> Any:
        import pyarrow.parquet as pq

        if file_no not in self._pf:
            self._pf[file_no] = pq.ParquetFile(
                corpus.tier_dir(self.tier, self.corpus_root) / self.manifest["files"][file_no]
                ["path"])
        return self._pf[file_no]

    def _row_group(self, file_no: int, rg: int) -> Any:
        key = (file_no, rg)
        if key in self._rg:
            self._rg.move_to_end(key)
            return self._rg[key]
        table = _naive_utc(self._parquet(file_no).read_row_group(rg))
        self._rg[key] = table
        while len(self._rg) > self.rg_cache:
            self._rg.popitem(last=False)
        return table

    def _locate(self, pos: int) -> sqlite3.Row:
        loc = self.idx.execute("SELECT * FROM rows WHERE pos=?", (pos,)).fetchone()
        if loc is None:
            raise KeyError(pos)
        return loc

    def raw_row(self, pos: int) -> tuple[dict, sqlite3.Row, Any]:
        loc = self._locate(pos)
        table = self._row_group(loc["file_no"], loc["rg"])
        return table.slice(loc["off"], 1).to_pylist()[0], loc, table.schema

    def _store_facts(self, key: str, folder: str) -> dict | None:
        table = "vrl_sent" if folder == "Sent" else "messages"
        try:
            row = self.gate.execute(f"SELECT facts FROM {table} WHERE message_key=?",
                                    (key,)).fetchone()
        except sqlite3.OperationalError:
            return None
        return json.loads(row[0]) if row else None

    def _decision(self, key: str) -> dict | None:
        row = self.gate.execute("SELECT * FROM decisions WHERE message_key=? ORDER BY seq DESC "
                                "LIMIT 1", (key,)).fetchone()
        if row is None:
            return None
        return {"route": row["route"], "folder": row["folder"],
                "deciding_rule": row["deciding_rule"], "rule_version": row["rule_version"],
                "reason": row["reason"], "withheld_attachments": json.loads(row["withheld"]),
                "limited_reply_to": row["limited_reply_to"], "decided_at": row["decided_at"]}

    # ------------------------------------------------------------- API: meta

    def meta(self) -> dict:
        q = self.idx.execute
        langs = [r[0] for r in q("SELECT DISTINCT lang FROM rows ORDER BY lang")]
        kinds = [r[0] for r in q("SELECT DISTINCT org_kind FROM rows ORDER BY org_kind")]
        story = {v: k for k, v in (self.info.get("story_roles") or {}).items() if v}
        owners = sorted(self.persons, key=lambda p: (p not in story, p))
        check = _meta(self.idx, "store_check")
        return {
            "tier": self.tier, "dataset": self.manifest.get("dataset"),
            "revision": self.manifest.get("revision"),
            "attribution": self.manifest.get("attribution"), "rows": self.total,
            "files": [self.files[k] for k in sorted(self.files)],
            "langs": langs, "org_kinds": kinds, "routes": list(ROUTES),
            "owners": [{"id": o, "story_role": story.get(o)} for o in owners],
            "overlay": {
                "count": len(self.overlay),
                "templates": sorted({m["expected"].get("template") or "" for m in self.overlay}),
                "scenarios": sorted({m["facts"].get("scenario") or "" for m in self.overlay}),
                "owners": sorted({m["facts"]["owner"] for m in self.overlay}),
                "langs": sorted({m["facts"].get("lang") or "" for m in self.overlay}),
                "routes": sorted({m["expected"]["route"] for m in self.overlay}),
            },
            "labels": {"corpus": CORPUS_LABEL, "synthetic": SYNTHETIC_LABEL},
            "index": {"path": _rel(self.index_file), "store_check": json.loads(check)
                      if check else None,
                      "method": "mailbox item keys derived by mailboxes.mailbox_items over the "
                                "Parquet rows with the persons in mailboxes.json, checked "
                                "against the gate store; routes from the store's latest "
                                "decisions"},
            "notes": {"search": f"subject search scans at most {SEARCH_SCAN:,} rows per request",
                      "mismatch_filter": "omitted: comparing needs a render per row; each "
                                         "row's comparison is shown in the detail view"},
        }

    # ------------------------------------------------------------- API: rows

    def rows(self, *, start: int = 0, limit: int = 50, direction: str = "next",
             lang: str | None = None, owner: str | None = None, route: str | None = None,
             org_kind: str | None = None, q: str | None = None) -> dict:
        limit = max(1, min(int(limit), 200))
        start = max(0, int(start))
        where, args = [], []
        forward = direction != "prev"
        where.append("r.pos >= ?" if forward else "r.pos <= ?")
        args.append(start)
        if lang:
            where.append("r.lang = ?")
            args.append(lang)
        if org_kind:
            where.append("r.org_kind = ?")
            args.append(org_kind)
        item_cond, item_args = [], []
        if owner:
            item_cond.append("i.owner = ?")
            item_args.append(owner)
        if route == "sent":
            item_cond.append("i.folder = 'Sent'")
        elif route == "unrouted":
            item_cond.append("i.folder = 'Inbox' AND i.route IS NULL")
        elif route:
            if route not in ROUTES:
                raise ViewerError(f"route must be one of {', '.join(ROUTES)}, sent, unrouted")
            item_cond.append("i.route = ?")
            item_args.append(route)
        if item_cond:
            sub = "SELECT i.pos FROM items i WHERE " + " AND ".join(item_cond)
            if owner:
                where.append(f"r.pos IN ({sub})")
            else:
                where.append("EXISTS (" + sub.replace("SELECT i.pos", "SELECT 1")
                             + " AND i.pos = r.pos)")
            args.extend(item_args)
        searched = None
        if q:
            lo, hi = (start, start + SEARCH_SCAN - 1) if forward else (
                max(0, start - SEARCH_SCAN + 1), start)
            where.append("r.pos BETWEEN ? AND ?")
            args.extend([lo, hi])
            where.append("instr(lower(r.subject), ?) > 0")
            args.append(q.lower())
            searched = {"from": lo, "to": min(hi, self.total - 1),
                        "rows": max(0, min(hi, self.total - 1) - lo + 1)}
        sql_where = " AND ".join(where)
        order = "ASC" if forward else "DESC"
        with self.lock:
            found = self.idx.execute(
                f"SELECT r.* FROM rows r WHERE {sql_where} ORDER BY r.pos {order} LIMIT ?",
                (*args, limit)).fetchall()
            filtered = bool(lang or org_kind or owner or route or q)
            if filtered:
                cwhere = sql_where.replace("r.pos >= ?", "1=1", 1) if forward else \
                    sql_where.replace("r.pos <= ?", "1=1", 1)
                count = self.idx.execute(
                    f"SELECT COUNT(*) FROM (SELECT 1 FROM rows r WHERE {cwhere} LIMIT ?)",
                    (*args[1:], COUNT_CAP + 1)).fetchone()[0]
            else:
                count = self.total
            positions = [r["pos"] for r in found]
            items: dict[int, list] = {}
            if positions:
                marks = ",".join("?" * len(positions))
                for it in self.idx.execute(
                        f"SELECT pos, owner, folder, route FROM items WHERE pos IN ({marks}) "
                        "ORDER BY pos, folder DESC, owner", positions):
                    items.setdefault(it["pos"], []).append(
                        {"owner": it["owner"], "folder": it["folder"], "route": it["route"]})
        out = [{"pos": r["pos"], "idx": r["idx"], "date": r["date"], "lang": r["lang"],
                "subject": r["subject"], "from": r["sender"] or f"(name only) {r['sender_name']}",
                "org_kind": r["org_kind"], "duplicate_of": r["dup"], "n_items": r["n_items"],
                "items": items.get(r["pos"], [])} for r in found]
        if not forward:
            out.reverse()
        return {"rows": out, "total": self.total,
                "matching": count if not filtered or count <= COUNT_CAP else f"{COUNT_CAP:,}+",
                "searched": searched}

    # ------------------------------------------------------------- API: row detail

    def row_detail(self, pos: int) -> dict:
        t0 = time.perf_counter()
        with self.lock:
            try:
                row, loc, schema = self.raw_row(pos)
            except KeyError:
                raise ViewerError(f"row {pos} does not exist (0..{self.total - 1})") from None
            items = self.idx.execute("SELECT * FROM items WHERE pos=? ORDER BY folder DESC, owner",
                                     (pos,)).fetchall()
            header = corpus_header(row)
            body = header["body"]
            derived = []
            for it in items:
                key = it["message_key"]
                facts = self._store_facts(key, it["folder"])
                in_store = facts is not None
                if facts is None:
                    from .orgs import load_orgs

                    facts = {**corpus.row_facts(row, tier=self.tier, orgs=load_orgs()),
                             "owner": it["owner"], "folder": it["folder"], "message_key": key}
                decision = self._decision(key) if it["folder"] == "Inbox" else None
                data, msg = render(header, body, export_extra(facts, decision))
                derived.append({
                    "message_key": key, "owner": it["owner"], "folder": it["folder"],
                    "story_role": (self.persons.get(it["owner"]) or {}).get("story_role"),
                    "in_store": in_store, "facts": facts, "decision": decision,
                    "decision_note": None if decision else (
                        "Sent copy: the owner's own mail is never routed" if it["folder"] ==
                        "Sent" else "no decision in the gate store (run `vrl intake route`)"),
                    "eml": data.decode("utf-8", "replace"), "eml_bytes": len(data),
                    "decoded_body": _decoded_body(msg), "mail": mail_view(msg),
                    "comparison": compare(row, msg),
                    "label": CORPUS_LABEL})
            file_first = self.idx.execute("SELECT first_pos FROM files WHERE file_no=?",
                                          (loc["file_no"],)).fetchone()[0]
            original = [{"name": f.name, "type": str(f.type),
                         "value": _jsonable(row.get(f.name))}
                        for f in self._parquet(loc["file_no"]).schema_arrow]
        return {
            "pos": pos, "total": self.total, "file": self.files.get(loc["file_no"]),
            "row_group": loc["rg"], "offset_in_row_group": loc["off"],
            "row_in_file": pos - file_first, "idx": row.get("idx"),
            "message_id": row.get("message_id"), "duplicate_of": row.get("duplicate_of"),
            "label": CORPUS_LABEL, "original": original,
            "original_mail": original_mail_view(row), "items": derived,
            "no_items_reason": None if derived else loc["why_none"],
            "schema_columns": len(schema),
            "timing_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # ------------------------------------------------------------- API: overlay

    def _overlay_summary(self, i: int, m: dict) -> dict:
        f, exp = m["facts"], m["expected"]
        dec = self._decision(f["message_key"])
        return {"i": i, "message_key": f["message_key"], "owner": f["owner"],
                "template": exp.get("template"), "scenario": f.get("scenario"),
                "lang": f.get("lang"), "date": f.get("date"), "subject": f.get("subject"),
                "expected": {"route": exp["route"], "folder": exp.get("folder")},
                "actual": {"route": dec["route"], "folder": dec["folder"]} if dec else None,
                "pass": _passes(exp, dec)}

    def overlay_list(self, *, template: str | None = None, scenario: str | None = None,
                     owner: str | None = None, lang: str | None = None,
                     expected: str | None = None) -> dict:
        out = []
        with self.lock:
            for i, m in enumerate(self.overlay):
                f, exp = m["facts"], m["expected"]
                if template and exp.get("template") != template:
                    continue
                if scenario and f.get("scenario") != scenario:
                    continue
                if owner and f["owner"] != owner:
                    continue
                if lang and f.get("lang") != lang:
                    continue
                if expected and exp["route"] != expected:
                    continue
                out.append(self._overlay_summary(i, m))
        return {"items": out, "total": len(self.overlay)}

    def overlay_detail(self, i: int, n: int = 3) -> dict:
        t0 = time.perf_counter()
        if not 0 <= i < len(self.overlay):
            raise ViewerError(f"overlay item {i} does not exist (0..{len(self.overlay) - 1})")
        n = max(1, min(int(n), MAX_NEIGHBOURS))
        m = self.overlay[i]
        f = m["facts"]
        with self.lock:
            dec = self._decision(f["message_key"])
            extra = {**export_extra(f, dec), "X-VRL-Overlay": "true",
                     "X-VRL-Scenario": f.get("scenario"), **m.get("headers", {})}
            data, msg = render(m["header"], m["body"], extra)
            summary = self._overlay_summary(i, m)
            neighbours = self._neighbours(f["owner"], f["date"], n)
        return {
            **summary, "label": SYNTHETIC_LABEL, "facts": f, "decision": dec,
            "expected_reason": m["expected"].get("reason"),
            "eml": data.decode("utf-8", "replace"), "decoded_body": _decoded_body(msg),
            "mail": mail_view(msg),
            "stats": message_stats(m["header"], m["body"], msg, f), "neighbours": neighbours,
            "timing_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def _neighbours(self, owner: str, date: str, n: int) -> list[dict]:
        """Real corpus Inbox items of the same owner nearest in time (overlay excluded)."""
        pat = f"{self.tier}:{owner}:ov-%"
        cand = []
        for op, order in (("<=", "DESC"), (">", "ASC")):
            cand += self.gate.execute(
                f"SELECT message_key, date FROM messages WHERE owner=? AND date {op} ? AND "
                f"message_key NOT LIKE ? ORDER BY date {order} LIMIT ?",
                (owner, date, pat, n)).fetchall()
        anchor = _dt(date)
        cand.sort(key=lambda r: (abs((_dt(r["date"]) - anchor).total_seconds()),
                                 r["message_key"]))
        out = []
        for r in sorted(cand[:n], key=lambda r: (r["date"], r["message_key"])):
            key = r["message_key"]
            idx = int(key.rsplit(":", 1)[1].lstrip("s"))
            loc = self.idx.execute("SELECT pos FROM rows WHERE idx=?", (idx,)).fetchone()
            facts = self._store_facts(key, "Inbox") or {}
            dec = self._decision(key)
            entry = {"message_key": key, "date": r["date"], "label": CORPUS_LABEL,
                     "delta_minutes": round((_dt(r["date"]) - anchor).total_seconds() / 60, 1),
                     "facts": facts, "decision": dec, "pos": loc["pos"] if loc else None}
            if loc is not None:
                row, _, _ = self.raw_row(loc["pos"])
                header = corpus_header(row)
                data, msg = render(header, header["body"], export_extra(facts, dec))
                entry.update(eml=data.decode("utf-8", "replace"),
                             decoded_body=_decoded_body(msg), mail=mail_view(msg),
                             stats=message_stats(header, header["body"], msg, facts))
            else:
                entry.update(eml="", decoded_body="", mail=None, stats=None,
                             note="original row not found in the viewer index")
            out.append(entry)
        return out

    # ------------------------------------------------------------- items, variants, training

    def _items(self, pos: int) -> list[sqlite3.Row]:
        return self.idx.execute("SELECT * FROM items WHERE pos=? ORDER BY folder DESC, owner",
                                (pos,)).fetchall()

    def _pick_inbox(self, items: list[sqlite3.Row], item: int | None) -> tuple[Any, str | None]:
        """The selected copy if it is an Inbox copy, else the first Inbox copy (with a note)."""
        if item is not None and 0 <= item < len(items) and items[item]["folder"] == "Inbox":
            return items[item], None
        inbox = [it for it in items if it["folder"] == "Inbox"]
        if not inbox:
            return None, ("this row has no received (Inbox) copy, so there is no receiving "
                          "owner to build it for")
        note = None
        if item is not None and 0 <= item < len(items):
            note = (f"the selected copy is {items[item]['owner']}'s Sent copy; using the first "
                    f"Inbox copy ({inbox[0]['owner']})")
        return inbox[0], note

    def _gate_tools(self, owner: str) -> tuple[Any, Any, Any, str]:
        from .orgs import load_orgs
        from .rules import load_protections
        from .variants import active_ruleset_ro

        if self._protections is None:
            self._protections = load_protections()
            self._orgs = load_orgs()
        if owner not in self._rulesets:
            self._rulesets[owner] = active_ruleset_ro(self.gate, owner)
        ruleset, source = self._rulesets[owner]
        return ruleset, self._protections, self._orgs, source

    def variants(self, pos: int, item: int | None = None) -> dict:
        from . import variants as vmod
        from .rules import sender_identity_trusted

        t0 = time.perf_counter()
        with self.lock:
            try:
                row, _, _ = self.raw_row(pos)
            except KeyError:
                raise ViewerError(f"row {pos} does not exist (0..{self.total - 1})") from None
            chosen, note = self._pick_inbox(self._items(pos), item)
            if chosen is None:
                return {"pos": pos, "owner": None, "note": note, "variants": []}
            owner = chosen["owner"]
            person = self.persons.get(owner) or {"person_id": owner, "address": ""}
            ruleset, protections, orgs, source = self._gate_tools(owner)
            header = corpus_header(row)
            out = []
            for kind in vmod.SCENARIOS:
                v = vmod.generate(header, owner=person, kind=kind,
                                  original_key=chosen["message_key"],
                                  trusted=lambda a, d, rs=ruleset: sender_identity_trusted(
                                      a, d, rs))
                r = vmod.route(v, owner=owner, tier=self.tier, ruleset=ruleset,
                               protections=protections, orgs=orgs)
                data = r["message"].as_bytes()
                msg = BytesParser(policy=policy.default).parsebytes(data)
                out.append({"kind": kind, "title": v["title"], "label": v["label"],
                            "summary": vmod.SCENARIOS[kind]["summary"], "mail": mail_view(msg),
                            "eml": data.decode("utf-8", "replace"), "expected": r["expected"],
                            "actual": r["decision"], "pass": r["pass"], "checks": r["checks"],
                            "derivation": v["derivation"], "facts": r["facts"]})
        return {"pos": pos, "owner": owner, "message_key": chosen["message_key"], "note": note,
                "ruleset": {"source": source, "version": ruleset.version},
                "limits_note": "routed one message at a time in memory: rate limits, which "
                               "need the whole mailbox, are not applied; nothing is stored",
                "variants": out, "timing_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def iter_inbox(self, *, owner: str | None = None, lang: str | None = None):
        """Every received copy in dataset order (then owner), with its route and language."""
        sql = ("SELECT i.message_key, i.pos, i.owner, i.route, i.deciding_rule, r.lang, r.idx "
               "FROM items i JOIN rows r ON r.pos = i.pos WHERE i.folder = 'Inbox'")
        args: list[Any] = []
        if owner:
            sql += " AND i.owner = ?"
            args.append(owner)
        if lang:
            sql += " AND r.lang = ?"
            args.append(lang)
        sql += " ORDER BY i.pos, i.owner"
        cur = self.idx.cursor()
        for r in cur.execute(sql, args):
            yield dict(r)

    def _reply_for(self, pos: int, owner: str) -> tuple[int | None, str | None]:
        mid = self.idx.execute("SELECT message_id FROM threads WHERE pos=?", (pos,)).fetchone()
        if mid is None or not mid[0]:
            return None, None
        for c in self.idx.execute("SELECT pos, idx FROM threads WHERE in_reply_to=? "
                                  "ORDER BY date, pos", (mid[0],)):
            key = mailboxes.item_key(self.tier, owner, c["idx"], "Sent")
            if self.idx.execute("SELECT 1 FROM items WHERE message_key=?", (key,)).fetchone():
                return c["pos"], key
        return None, None

    def _ancestors(self, row: dict) -> list[int]:
        out: list[int] = []
        irt = row.get("in_reply_to")
        seen = {row.get("message_id")}
        from .trainpairs import MAX_ANCESTORS

        while irt and irt not in seen and len(out) < MAX_ANCESTORS:
            seen.add(irt)
            hit = self.idx.execute("SELECT pos, in_reply_to FROM threads WHERE message_id=? "
                                   "ORDER BY pos LIMIT 1", (irt,)).fetchone()
            if hit is None:
                break
            out.append(hit["pos"])
            irt = hit["in_reply_to"]
        return list(reversed(out))

    def training_for(self, item: dict, *, fetch_reason: bool = True) -> dict:
        """Training example for one Inbox item (``iter_inbox`` row); caller holds the lock."""
        from .trainpairs import build_pair

        key, owner, pos = item["message_key"], item["owner"], item["pos"]
        decision = self._decision(key) if fetch_reason else {
            "route": item["route"], "deciding_rule": item.get("deciding_rule"),
            "rule_version": None, "reason": None}
        reply_pos, reply_key = (self._reply_for(pos, owner)
                                if (decision or {}).get("route") == "drafting" else (None, None))
        if not fetch_reason and reply_pos is None:
            return {"eligible": False, "exclusion": {"code": "no_owner_reply"}}
        row, _, _ = self.raw_row(pos)
        received = corpus_header(row)
        ancestors = [corpus_header(self.raw_row(p)[0]) for p in self._ancestors(row)]
        reply = corpus_header(self.raw_row(reply_pos)[0]) if reply_pos is not None else None
        pair = build_pair(received, ancestors=ancestors, reply=reply, decision=decision,
                          message_key=key, owner=owner, reply_key=reply_key,
                          source_revision=self.manifest.get("revision"))
        pair["reply_pos"] = reply_pos
        return pair

    def scrubbed(self, pos: int, item: int | None = None) -> dict:
        """Templated and fake-value versions of the selected Inbox copy (and its training pair)."""
        from . import privacy

        t0 = time.perf_counter()
        st = privacy.status()
        if not st["available"]:
            return {"pos": pos, "available": False, "reason": privacy.INSTALL_HINT}
        with self.lock:
            try:
                self._locate(pos)
            except KeyError:
                raise ViewerError(f"row {pos} does not exist (0..{self.total - 1})") from None
            chosen, note = self._pick_inbox(self._items(pos), item)
            if chosen is None:
                return {"pos": pos, "available": True, "note": note, "result": None}
            pair = self.training_for(dict(chosen), fetch_reason=True)
            if getattr(self, "_scrubber", None) is None:
                self._scrubber = privacy.Scrubber(self)
            msgs = pair["conversation_messages"]
            reply = pair.get("reply")
            reply = {k: v for k, v in reply.items() if k != "cleaned"} if (
                reply and pair["eligible"]) else None
            res = self._scrubber.scrub(msgs, reply, scope_key=chosen["message_key"])
        res.pop("entity_map")
        views = {}
        for mode, o in res.pop("outputs").items():
            views[mode] = {
                "received": header_mail(o["messages"][-1]),
                "conversation": [header_mail(h) for h in o["messages"]],
                "reply": header_mail(o["reply"], o.get("reply_cleaned")) if o["reply"] else None,
                "jsonl": privacy.jsonl(o.get("record")),
                "record_invalid": o.get("record_invalid"), "marks": o["marks"]}
        return {"pos": pos, "available": True, "note": note, "status": st,
                "message_key": chosen["message_key"], "owner": chosen["owner"],
                "eligible": pair["eligible"], "exclusion": pair["exclusion"], "views": views,
                **res, "timing_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def training(self, pos: int, item: int | None = None) -> dict:
        from .trainpairs import EXCLUSIONS, jsonl_line

        t0 = time.perf_counter()
        with self.lock:
            try:
                self._locate(pos)
            except KeyError:
                raise ViewerError(f"row {pos} does not exist (0..{self.total - 1})") from None
            chosen, note = self._pick_inbox(self._items(pos), item)
            if chosen is None:
                return {"pos": pos, "note": note, "eligible": False,
                        "exclusion": {"code": "no_inbox_copy", "reason": note}}
            pair = self.training_for(dict(chosen), fetch_reason=True)
        conv = [header_mail(h) for h in pair.pop("conversation_messages")]
        reply = pair.pop("reply")
        record = pair.get("record")
        return {
            "pos": pos, "note": note, **pair,
            "conversation_mails": conv,
            "reply_mail": header_mail(reply, reply["cleaned"]["text"]) if reply else None,
            "stripped": ({"signature": reply["cleaned"]["signature"],
                          "quoted_history": reply["cleaned"]["quoted_history"]}
                         if reply else None),
            "jsonl": jsonl_line(record) if record else None,
            "exclusion_codes": EXCLUSIONS,
            "duplicate_note": "duplicates are only detected across the whole export "
                              "(`vrl corpus pairs`)",
            "timing_ms": round((time.perf_counter() - t0) * 1000, 1),
        }


def header_mail(header: dict, body: str | None = None) -> dict:
    """Mail-client view of a corpus header dict (no conversion)."""
    def fmt(n: str, a: str) -> str:
        return _addr_text(n, a) if a else n

    return {"from": [fmt(header.get("from_name", ""), header.get("from", ""))],
            "to": [fmt(n, a) for n, a in header.get("to") or []],
            "cc": [fmt(n, a) for n, a in header.get("cc") or []],
            "date": header.get("date", ""), "subject": header.get("subject", ""),
            "body": header.get("body", "") if body is None else body,
            "message_id": header.get("message_id", "")}


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _passes(exp: dict, dec: dict | None) -> bool | None:
    """Same rule as ``vrl intake evaluate``: route matches; for file, the folder too if given."""
    if dec is None:
        return None
    return dec["route"] == exp["route"] and (
        exp["route"] != "file" or exp.get("folder") in (None, dec["folder"]))


def sample_mismatches(viewer: Viewer, n: int = 2000) -> dict:
    """Comparison summary over ``n`` rows evenly spaced through the tier (rows with items)."""
    from collections import Counter

    kinds: Counter = Counter()
    notes: Counter = Counter()
    examples: dict[str, int] = {}
    checked = skipped = 0
    step = max(1, viewer.total // n)
    for pos in range(0, viewer.total, step):
        if checked >= n:
            break
        with viewer.lock:
            row, _, _ = viewer.raw_row(pos)
            has_items = viewer.idx.execute("SELECT n_items FROM rows WHERE pos=?",
                                           (pos,)).fetchone()[0]
        if not has_items:
            skipped += 1
            continue
        header = corpus_header(row)
        _, msg = render(header, header["body"], {})
        result = compare(row, msg)
        checked += 1
        for fld in result["fields"]:
            if fld["kind"] == "mismatch":
                label = f"{fld['field']}: {fld['note'] or 'differs'}"
                kinds[label] += 1
                examples.setdefault(label, pos)
            elif fld["kind"] == "info":
                notes[fld["field"]] += 1
    return {"rows_checked": checked, "rows_without_items_skipped": skipped, "step": step,
            "mismatch_kinds": kinds.most_common(), "example_rows": examples,
            "info_fields": dict(notes)}


# ---------------------------------------------------------------------------------- HTTP layer

class LoopbackServer(ThreadingHTTPServer):
    """Loopback-only server that refuses a port someone else holds (no address reuse)."""

    allow_reuse_address = False
    daemon_threads = True
    viewer: Viewer | None = None

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def port_holder(port: int) -> str:
    """Best-effort description of the process listening on ``port``."""
    try:
        if sys.platform == "win32":
            text = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                  text=True, timeout=10).stdout
            for line in text.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[1].endswith(f":{port}") and \
                        parts[3].upper() == "LISTENING":
                    pid = parts[4]
                    name = subprocess.run(
                        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                        capture_output=True, text=True, timeout=10).stdout.strip()
                    proc = name.split(",")[0].strip('"') if name.startswith('"') else "unknown"
                    return f"PID {pid} ({proc}) listening on {parts[1]}"
        else:
            text = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
                                  capture_output=True, text=True, timeout=10).stdout
            lines = text.strip().splitlines()
            if len(lines) > 1:
                parts = lines[1].split()
                return f"PID {parts[1]} ({parts[0]})"
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown process"


def make_server(viewer: Viewer | None, port: int = DEFAULT_PORT, host: str = HOST
                ) -> LoopbackServer:
    if host != HOST:
        raise ViewerError(f"the viewer binds only to {HOST}")
    try:
        server = LoopbackServer((HOST, port), Handler)
    except OSError as exc:
        raise PortInUse(f"port {port} on {HOST} is not free ({exc.strerror or exc}); held by "
                        f"{port_holder(port)}. Stop it or pass --port.") from exc
    server.viewer = viewer
    return server


def _arg(qs: dict, name: str, default: Any = None) -> Any:
    vals = qs.get(name)
    return vals[0] if vals and vals[0] != "" else default


def _int(qs: dict, name: str, default: int) -> int:
    try:
        return int(_arg(qs, name, default))
    except (TypeError, ValueError):
        raise ViewerError(f"{name} must be an integer") from None


class Handler(BaseHTTPRequestHandler):
    server_version = "vrl-viewer/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, value: Any) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _not_allowed(self) -> None:
        self.close_connection = True
        self._send(HTTPStatus.METHOD_NOT_ALLOWED,
                   b'{"error": "read-only viewer: only GET is allowed"}',
                   "application/json; charset=utf-8", {"Allow": "GET", "Connection": "close"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _not_allowed

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost")

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "loopback host names only"})
            return
        url = urlsplit(self.path)
        path = url.path
        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            self._send(HTTPStatus.OK, (STATIC / name).read_bytes(), ctype)
            return
        if not path.startswith("/api/"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        viewer = self.server.viewer  # type: ignore[attr-defined]
        if viewer is None:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "index not ready"})
            return
        qs = parse_qs(url.query)
        parts = [p for p in path.split("/") if p][1:]
        try:
            result = self._route(viewer, parts, qs)
        except ViewerError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001 - report instead of dropping the connection
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                       {"error": f"{type(exc).__name__}: {exc}"})
            return
        if result is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._json(HTTPStatus.OK, result)

    @staticmethod
    def _route(viewer: Viewer, parts: list[str], qs: dict) -> Any:
        if parts == ["meta"]:
            return viewer.meta()
        if parts == ["rows"]:
            return viewer.rows(start=_int(qs, "start", 0), limit=_int(qs, "limit", 50),
                               direction=_arg(qs, "dir", "next"), lang=_arg(qs, "lang"),
                               owner=_arg(qs, "owner"), route=_arg(qs, "route"),
                               org_kind=_arg(qs, "org_kind"), q=_arg(qs, "q"))
        if len(parts) == 2 and parts[0] == "row" and parts[1].isdigit():
            return viewer.row_detail(int(parts[1]))
        if len(parts) == 3 and parts[0] == "row" and parts[1].isdigit():
            item = _arg(qs, "item")
            item = _int(qs, "item", 0) if item is not None else None
            if parts[2] == "variants":
                return viewer.variants(int(parts[1]), item)
            if parts[2] == "training":
                return viewer.training(int(parts[1]), item)
            if parts[2] == "scrubbed":
                return viewer.scrubbed(int(parts[1]), item)
            return None
        if parts == ["overlay"]:
            return viewer.overlay_list(template=_arg(qs, "template"),
                                       scenario=_arg(qs, "scenario"), owner=_arg(qs, "owner"),
                                       lang=_arg(qs, "lang"), expected=_arg(qs, "expected"))
        if len(parts) >= 2 and parts[0] == "overlay" and parts[1].isdigit():
            detail = viewer.overlay_detail(int(parts[1]), _int(qs, "n", 3))
            if parts[2:] == ["neighbours"]:
                return {"i": detail["i"], "neighbours": detail["neighbours"]}
            return detail if len(parts) == 2 else None
        return None
