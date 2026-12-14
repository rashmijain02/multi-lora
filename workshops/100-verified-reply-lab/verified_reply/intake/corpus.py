"""Scale corpus: pinned tiers, owner-approved fetch, and streaming normalization to facts.

The corpus is *Sinabis Oil - Synthetic Email Dataset* (Sinabis GmbH, 2026, CC BY 4.0). Nothing
here runs over the network unless ``fetch`` is called with ``approve=True``; the files go to the
git-ignored ``artifacts/corpus/<tier>/`` folder and are verified against the SHA-256 published in
the dataset's file tree for the pinned revision (research R1, R2).
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
CORPUS_ROOT = WORKSHOP / "artifacts" / "corpus"
HF = "https://huggingface.co"
LICENSE = "CC BY 4.0"
CORPUS_TITLE = "Sinabis Oil \u2013 Synthetic Email Dataset"


@dataclass(frozen=True)
class TierSpec:
    tier: str
    dataset: str
    revision: str
    rows: int | None
    # Pinned file hashes known at implementation time; others are read from the pinned tree.
    pinned_files: tuple[tuple[str, int, str], ...] = ()

    @property
    def repo(self) -> str:
        return f"sinabis-group/{self.dataset}"

    @property
    def attribution(self) -> str:
        return (
            f"Sinabis GmbH (2026). {CORPUS_TITLE}. {HF}/datasets/{self.repo} "
            f"(revision {self.revision}). Licensed {LICENSE}. All people and companies are "
            "fictional; content was written by language models."
        )


TIERS: dict[str, TierSpec] = {
    "1k": TierSpec("1k", "sinabis-1k-synthetic-emails",
                   "cb5225000e9afc08dbca839f7ecd768178be4ba8", None),
    "10k": TierSpec(
        "10k", "sinabis-10k-synthetic-emails", "4b8e73e28074c94b9c70934501bee1ed8c98e395", 10100,
        (("data/train-00000-of-00001.parquet", 7133232,
          "4c016783ff5f69211f869448d8d87f24044e055deed0304d48793401383f4175"),),
    ),
    "100k": TierSpec("100k", "sinabis-100k-synthetic-emails",
                     "c2bfc90f30da0ea99491a07938830882e07c31fe", None),
    "1m": TierSpec("1m", "sinabis-1m-synthetic-emails",
                   "147b6c501c2910fb06626b9bbb9f109e1c2a6340", 1251102),
}

CORPUS_COLUMNS = (
    "idx", "file", "case_id", "case_kind", "case_size", "position", "date", "lang", "subject",
    "from", "to", "cc", "message_id", "in_reply_to", "model_tag", "model", "calendar_method",
    "attachments", "words", "bytes", "duplicate_of", "text", "body",
)
FACT_COLUMNS = (
    "idx", "case_id", "case_kind", "case_size", "position", "date", "lang", "subject", "from",
    "to", "cc", "message_id", "in_reply_to", "calendar_method", "attachments", "words",
    "duplicate_of", "body",
)

urlopen: Callable[..., Any] = urllib.request.urlopen


class CorpusError(RuntimeError):
    """A prerequisite is missing or a check failed; the message names the repair."""


def tier_spec(tier: str) -> TierSpec:
    if tier not in TIERS:
        raise CorpusError(f"unknown corpus tier {tier!r}; choose one of {', '.join(TIERS)}")
    return TIERS[tier]


def tier_dir(tier: str, root: Path | None = None) -> Path:
    return (root or CORPUS_ROOT) / tier


def manifest_path(tier: str, root: Path | None = None) -> Path:
    return tier_dir(tier, root) / "manifest.json"


def _get_json(url: str) -> Any:
    with urlopen(url, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def remote_files(spec: TierSpec) -> list[dict]:
    """Parquet files of the pinned revision with their published size and LFS SHA-256."""
    if spec.pinned_files:
        return [{"path": p, "bytes": b, "sha256": s} for p, b, s in spec.pinned_files]
    tree = _get_json(f"{HF}/api/datasets/{spec.repo}/tree/{spec.revision}/data")
    files = []
    for item in tree:
        path = item.get("path", "")
        lfs = item.get("lfs") or {}
        if item.get("type") != "file" or not path.endswith(".parquet"):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(lfs.get("oid", ""))):
            raise CorpusError(f"no published SHA-256 for {path}; refusing to fetch unverified data")
        files.append({"path": path, "bytes": int(item["size"]), "sha256": lfs["oid"]})
    if not files:
        raise CorpusError(f"no Parquet files found for {spec.repo} at {spec.revision}")
    return sorted(files, key=lambda f: f["path"])


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, dest: Path, expected_sha: str, expected_bytes: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    size = 0
    with urlopen(url, timeout=120) as resp, part.open("wb") as out:
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
            out.write(chunk)
    if digest.hexdigest() != expected_sha or size != expected_bytes:
        part.unlink(missing_ok=True)
        raise CorpusError(
            f"{dest.name}: SHA-256 or size mismatch (got {size} bytes, {digest.hexdigest()}; "
            f"expected {expected_bytes} bytes, {expected_sha}); the file was discarded"
        )
    part.replace(dest)


def fetch(
    tier: str,
    *,
    approve: bool,
    root: Path | None = None,
    out: Callable[[str], None] = print,
) -> dict:
    """Download the pinned Parquet files of ``tier``, verify them, and write the manifest."""
    spec = tier_spec(tier)
    files = remote_files(spec)
    total = sum(f["bytes"] for f in files)
    out(f"corpus {tier}: {spec.repo} @ {spec.revision}")
    out(f"download size: {total:,} bytes ({total / 1e6:.1f} MB) in {len(files)} file(s)")
    if not approve:
        raise CorpusError(
            "downloading the corpus needs the owner's approval; re-run with --approve-download"
        )
    target = tier_dir(tier, root)
    for f in files:
        dest = target / f["path"]
        if dest.exists() and dest.stat().st_size == f["bytes"] and sha256_file(dest) == f["sha256"]:
            out(f"  {f['path']}: already present, SHA-256 verified")
            continue
        out(f"  {f['path']}: downloading {f['bytes']:,} bytes")
        _download(f"{HF}/datasets/{spec.repo}/resolve/{spec.revision}/{f['path']}", dest,
                  f["sha256"], f["bytes"])
        out(f"  {f['path']}: SHA-256 verified")
    manifest = {
        "schema": "corpus-manifest/1",
        "tier": tier,
        "dataset": spec.repo,
        "revision": spec.revision,
        "license": LICENSE,
        "attribution": spec.attribution,
        "files": files,
        "fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    write_manifest(tier, manifest, root)
    return manifest


def write_manifest(tier: str, manifest: dict, root: Path | None = None) -> None:
    path = manifest_path(tier, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_manifest(tier: str, root: Path | None = None) -> dict:
    path = manifest_path(tier, root)
    if not path.exists():
        raise CorpusError(
            f"corpus tier {tier} is not fetched; run `uv run vrl corpus fetch --tier {tier} "
            "--approve-download` (needs the owner's approval)"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def verify(tier: str, root: Path | None = None) -> dict:
    """Re-check every file of a fetched tier against its recorded SHA-256 before use."""
    manifest = load_manifest(tier, root)
    for f in manifest["files"]:
        path = tier_dir(tier, root) / f["path"]
        if not path.exists():
            raise CorpusError(f"{f['path']} is missing; re-run `vrl corpus fetch --tier {tier}`")
        if sha256_file(path) != f["sha256"]:
            raise CorpusError(f"{f['path']} does not match its pinned SHA-256; re-fetch the tier")
    return manifest


def status(tier: str | None = None, root: Path | None = None) -> list[dict]:
    rows = []
    for name in ([tier] if tier else list(TIERS)):
        spec = tier_spec(name)
        path = manifest_path(name, root)
        if not path.exists():
            rows.append({"tier": name, "dataset": spec.repo, "revision": spec.revision,
                         "fetched": False})
            continue
        manifest = json.loads(path.read_text(encoding="utf-8"))
        present = all((tier_dir(name, root) / f["path"]).exists() for f in manifest["files"])
        rows.append({**manifest, "fetched": present})
    return rows


# ---------------------------------------------------------------------------- normalization

def iter_rows(
    tier: str,
    columns: tuple[str, ...] = FACT_COLUMNS,
    *,
    root: Path | None = None,
    batch_size: int = 2048,
) -> Iterator[dict]:
    """Stream corpus rows (projected columns, one row group batch at a time)."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on the optional extra
        raise CorpusError("the corpus track needs pyarrow; run `uv sync --extra corpus`") from exc
    manifest = verify(tier, root)
    for f in manifest["files"]:
        pf = pq.ParquetFile(tier_dir(tier, root) / f["path"])
        cols = [c for c in columns if c in pf.schema_arrow.names]
        for batch in pf.iter_batches(batch_size=batch_size, columns=cols):
            # Timezone-aware timestamps need tzdata on Windows; the corpus is UTC, so drop the
            # zone before conversion and re-attach UTC in ``_iso``.
            arrays = [
                col.cast(pa.timestamp(col.type.unit)) if pa.types.is_timestamp(col.type)
                and col.type.tz else col
                for col in batch.columns
            ]
            yield from pa.RecordBatch.from_arrays(arrays, names=batch.schema.names).to_pylist()


_QUOTE_RE = re.compile(
    r"^\s*>|^-{2,}\s*(original message|urspr\u00fcngliche nachricht|ursprungliche nachricht|"
    r"message d'origine|messaggio originale|forwarded message|weitergeleitete nachricht)"
    r"|^(on .{3,80} wrote:|am .{3,80} schrieb .{0,80}:|le .{3,80} a \u00e9crit\s*:|"
    r"il .{3,80} ha scritto:)\s*$"
    r"|^(from|von|de|da):\s.+$",
    re.IGNORECASE | re.MULTILINE,
)


def has_quoted_history(body: str) -> bool:
    return bool(_QUOTE_RE.search(body or ""))


_ATTACHMENT_TYPES = {
    "application/pdf": "pdf", "text/calendar": "ics",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel": "xlsx",
}


def attachment_type(filename: str, content_type: str) -> str:
    kind = _ATTACHMENT_TYPES.get((content_type or "").lower().split(";")[0].strip())
    if kind:
        return kind
    ext = Path(filename or "").suffix.lower().lstrip(".")
    return {"doc": "docx", "xls": "xlsx", "csv": "xlsx"}.get(ext, ext if ext in
                                                              ("pdf", "docx", "xlsx", "ics")
                                                              else "other")


def domain_of(address: str) -> str:
    return address.rsplit("@", 1)[1].strip(".").lower() if "@" in address else ""


def _addr(entry: Any) -> tuple[str, str]:
    if isinstance(entry, dict):
        return (entry.get("email") or "").strip().lower(), (entry.get("name") or "").strip()
    return str(entry or "").strip().lower(), ""


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return _iso(dt)


def message_key(tier: str, idx: Any) -> str:
    return f"{tier}:{idx}"


def row_facts(row: dict, *, tier: str, orgs: Any) -> dict:
    """Normalize one corpus row to the nested MessageFacts dict (owner/folder left empty).

    Authentication is *simulated* (research R7): ``pass`` for senders whose domain belongs to a
    corpus organization, ``none`` for name-only senders and any other domain.
    """
    sender_addr, sender_name = _addr(row.get("from"))
    sender_domain = domain_of(sender_addr)
    org_kind = orgs.kind(sender_domain) if sender_domain else "external-unknown"
    to = [a for a, _ in map(_addr, row.get("to") or []) if a]
    cc = [a for a, _ in map(_addr, row.get("cc") or []) if a]
    recipients = to + cc
    external = sum(1 for a in recipients
                   if domain_of(a) not in ("", sender_domain) and orgs.kind(domain_of(a))
                   != "internal")
    if sender_addr and org_kind != "external-unknown":
        auth = "pass"
    else:
        auth = "none"
    method = (row.get("calendar_method") or "").strip().upper() or None
    attachments = [
        {"type": attachment_type(a.get("filename", ""), a.get("content_type", "")),
         "bytes": int(a.get("bytes") or 0)}
        for a in (row.get("attachments") or [])
    ]
    if method and not any(a["type"] == "ics" for a in attachments):
        attachments.append({"type": "ics", "bytes": 0})
    body = row.get("body") or ""
    subject = row.get("subject") or ""
    dup = row.get("duplicate_of")
    return {
        "message_key": message_key(tier, row["idx"]),
        "owner": "",
        "folder": "",
        "source": "corpus",
        "scenario": None,
        "date": _iso(row.get("date")),
        "lang": (row.get("lang") or "en").lower(),
        "subject": subject,
        "sender": {"address": sender_addr, "name": sender_name, "domain": sender_domain,
                   "org_kind": org_kind},
        "recipients": {"to": to, "cc": cc,
                       "count": len(row.get("to") or []) + len(row.get("cc") or []),
                       "external_count": external},
        "auth": {"result": auth, "simulated": True},
        "markers": ["calendar"] if method else [],
        "calendar": {"method": method},
        "thread": {"position": int(row.get("position") or 1),
                   "size": int(row.get("case_size") or 1)},
        "in_reply_to": row.get("in_reply_to") or None,
        "has_quoted_history": has_quoted_history(body),
        "forwarded_from": None,
        "attachments": attachments,
        "inspectable": True,
        "size": {"chars": len(subject) + len(body), "words": int(row.get("words") or 0)},
        "duplicate_of": message_key(tier, dup) if dup not in (None, "") else None,
    }
