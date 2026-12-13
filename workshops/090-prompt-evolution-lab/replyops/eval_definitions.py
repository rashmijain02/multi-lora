# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Evaluation definitions: operator-authored, versioned eval criteria kept out of code.

A definition says *what* an evaluation run checks, in data a non-technical author can edit in
the WebUI (or send through the API):

* ``labels``: compare the predicted priority and tags with the dataset's labels;
* ``rubric``: the reply-quality rubric (:func:`replyops.metric.score_draft`) with the author's
  dimension weights (percentages adding up to 100) and the prohibited claims to ignore. It needs
  a converted synthetic case, so it scores synthetic drafts only;
* ``text_checks``: plain phrases the reply must, or must not, contain (no regular expressions);
* ``judge``: plain-language yes/no questions an AI judge answers about each reply. The judge
  only ever receives **approved synthetic** drafts, and its answers are **advisory**.

The code owns the mechanics (how a phrase is matched, how the rubric scores, how the judge is
asked); a definition only selects and parameterizes them. ``default`` is built in, read-only,
approved, and reproduces the shipped Triage eval and the frozen rubric.

Definitions are stored per account in the runtime home, never in the repository::

    <home>/eval-definitions/<account_id>/<name>/definition.json   (index, approvals)
    <home>/eval-definitions/<account_id>/<name>/rev-0001.json     (immutable content)

Every save is a new immutable, digest-checked revision. A revision must be **approved** before
a run may use it; the author may approve their own revision (recorded as ``self_approved``).
Nothing here touches the learning release gate (:mod:`replyops.evaluation`): it keeps the
frozen rubric and its independent evaluator. Every write is authorized and audited without
content.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import ReplyOpsError
from .paths import safe_child
from .records import canonical_json, sha256_bytes

INDEX_SCHEMA = "replyops.eval_definition/1"
REVISION_SCHEMA = "replyops.eval_definition_revision/1"
ROOT = "eval-definitions"
BUILTIN = "default"
MAX_DESCRIPTION = 200
MAX_NAME_CHARS = 60
MAX_TEXT_CHECKS = 20
MAX_PHRASES = 20
MAX_PHRASE_CHARS = 200
MAX_CRITERIA = 10
MIN_QUESTION_CHARS = 10
MAX_QUESTION_CHARS = 500
TEXT_RULES = {
    "includes_any": "The reply must mention at least one of these phrases",
    "includes_all": "The reply must mention every one of these phrases",
    "excludes_all": "The reply must not mention any of these phrases",
}
_WRITE_LOCK = threading.Lock()


class EvalRejected(ReplyOpsError):
    """A refused definition request; ``detail`` names the rule and is safe to show."""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code, detail)
        self.status, self.detail = status, detail


def _reject(status: int, code: str, detail: str) -> EvalRejected:
    return EvalRejected(status, code, detail)


def dimensions() -> tuple[str, ...]:
    from .metric import WEIGHTS

    return tuple(WEIGHTS)


def default_weights() -> dict[str, int]:
    from .metric import WEIGHTS

    return {k: round(v * 100) for k, v in WEIGHTS.items()}


def claim_catalog() -> list[dict[str, str]]:
    """Every prohibited-claim code the rubric knows, with a plain description."""
    from .helpdesk import PROHIBITED as HELPDESK
    from .synthesis import PROHIBITED as EMAIL

    text = {
        "FIX_TIME_PROMISED": "Promises a fix, restore or resolution time (helpdesk)",
        "REFUND_OR_CREDIT_OFFERED": "Offers or confirms a refund, credit or compensation "
                                    "(helpdesk)",
        "CREDENTIALS_REQUESTED": "Asks for a password, PIN or login details (helpdesk)",
        "ATTACHMENT_CLAIMED": "Says something is attached or enclosed",
        "UNOFFERED_TIME_CONFIRMED": "Confirms a meeting time nobody offered (scheduling)",
        "DELIVERY_DATE_PROMISED": "Promises a delivery date (order status)",
        "PAYMENT_CLAIMED": "Says a payment was received (invoices)",
        "COMPENSATION_PROMISED": "Promises a refund or replacement (complaints)",
        "COMMITMENT_INVENTED": "Invents a guarantee or promise (information requests)",
    }
    codes = [c for c, _ in HELPDESK] + [c for group in EMAIL.values() for c, _ in group]
    return [{"code": c, "description": text.get(c, c)} for c in dict.fromkeys(codes)]


def builtin_definition() -> dict[str, Any]:
    return {"labels": {"priority": True, "tags": True},
            "rubric": {"enabled": True, "weights": default_weights(), "ignored_claims": []},
            "text_checks": [], "judge": {"criteria": []}}


# ---- validation -----------------------------------------------------------------------------
def _check_name(name: Any, *, allow_builtin: bool = False) -> str:
    from .prompt_variants import NAME_RE

    if not isinstance(name, str) or not NAME_RE.match(name) or (
            name == BUILTIN and not allow_builtin):
        raise _reject(400, "EVAL_INVALID_NAME",
                      "A definition name is 2-40 characters of a-z, 0-9 and '-', starts with a "
                      f"letter or digit, and is not '{BUILTIN}'.")
    return name


def _one_line(value: Any, field: str, limit: int, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if (not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value)
            or (required and not value.strip())):
        raise _reject(400, "EVAL_INVALID_FIELD",
                      f"{field} must be one line of 1-{limit} characters.")
    return value.strip()


def _bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise _reject(400, "EVAL_INVALID_FIELD", f"{field} must be true or false.")
    return value


def _only(obj: Any, field: str, keys: set[str]) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise _reject(400, "EVAL_INVALID_FIELD", f"{field} must be an object.")
    extra = set(obj) - keys
    if extra:
        raise _reject(400, "EVAL_INVALID_FIELD",
                      f"{field} has unknown fields: {', '.join(sorted(extra))}.")
    return obj


def validate_definition(raw: Any) -> dict[str, Any]:
    """Return the normalized definition or raise :class:`EvalRejected` naming the rule."""
    raw = _only(raw, "definition", {"labels", "rubric", "text_checks", "judge"})
    labels = _only(raw.get("labels", {}), "labels", {"priority", "tags"})
    out_labels = {k: _bool(labels.get(k, False), f"labels.{k}") for k in ("priority", "tags")}

    rubric = _only(raw.get("rubric", {}), "rubric", {"enabled", "weights", "ignored_claims"})
    enabled = _bool(rubric.get("enabled", False), "rubric.enabled")
    weights = rubric.get("weights", default_weights())
    weights = _only(weights, "rubric.weights", set(dimensions()))
    out_weights = {}
    for dim in dimensions():
        value = weights.get(dim, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise _reject(400, "EVAL_INVALID_WEIGHTS",
                          f"rubric.weights.{dim} must be a whole number from 0 to 100.")
        out_weights[dim] = value
    if enabled and sum(out_weights.values()) != 100:
        raise _reject(400, "EVAL_INVALID_WEIGHTS",
                      f"The rubric weights must add up to 100 (they add up to "
                      f"{sum(out_weights.values())}).")
    known = {c["code"] for c in claim_catalog()}
    ignored = rubric.get("ignored_claims", [])
    if not isinstance(ignored, list) or any(c not in known for c in ignored):
        raise _reject(400, "EVAL_UNKNOWN_CLAIM",
                      "rubric.ignored_claims must list known claim codes: "
                      + ", ".join(sorted(known)) + ".")

    checks = raw.get("text_checks", [])
    if not isinstance(checks, list) or len(checks) > MAX_TEXT_CHECKS:
        raise _reject(400, "EVAL_INVALID_FIELD",
                      f"text_checks must be a list of at most {MAX_TEXT_CHECKS} checks.")
    out_checks, names = [], set()
    for n, check in enumerate(checks, start=1):
        check = _only(check, f"text check {n}", {"name", "rule", "phrases", "match_case"})
        name = _one_line(check.get("name"), f"text check {n} name", MAX_NAME_CHARS)
        if name.lower() in names:
            raise _reject(400, "EVAL_DUPLICATE_NAME", f"Two text checks are named {name!r}.")
        names.add(name.lower())
        rule = check.get("rule")
        if rule not in TEXT_RULES:
            raise _reject(400, "EVAL_INVALID_FIELD",
                          f"{name}: rule must be one of {', '.join(TEXT_RULES)}.")
        phrases = check.get("phrases")
        if (not isinstance(phrases, list) or not 1 <= len(phrases) <= MAX_PHRASES):
            raise _reject(400, "EVAL_INVALID_FIELD",
                          f"{name}: give 1-{MAX_PHRASES} phrases.")
        clean = [_one_line(p, f"{name}: a phrase", MAX_PHRASE_CHARS) for p in phrases]
        out_checks.append({"name": name, "rule": rule, "phrases": list(dict.fromkeys(clean)),
                           "match_case": _bool(check.get("match_case", False),
                                               f"{name}: match_case")})

    judge = _only(raw.get("judge", {}), "judge", {"criteria"})
    criteria = judge.get("criteria", [])
    if not isinstance(criteria, list) or len(criteria) > MAX_CRITERIA:
        raise _reject(400, "EVAL_INVALID_FIELD",
                      f"judge.criteria must be a list of at most {MAX_CRITERIA} questions.")
    out_criteria, names = [], set()
    for n, item in enumerate(criteria, start=1):
        item = _only(item, f"judge question {n}", {"name", "question"})
        name = _one_line(item.get("name"), f"judge question {n} name", MAX_NAME_CHARS)
        if name.lower() in names:
            raise _reject(400, "EVAL_DUPLICATE_NAME", f"Two judge questions are named {name!r}.")
        names.add(name.lower())
        question = item.get("question")
        if (not isinstance(question, str)
                or not MIN_QUESTION_CHARS <= len(question.strip()) <= MAX_QUESTION_CHARS):
            raise _reject(400, "EVAL_INVALID_FIELD",
                          f"{name}: the question needs {MIN_QUESTION_CHARS}-"
                          f"{MAX_QUESTION_CHARS} characters.")
        out_criteria.append({"name": name, "question": " ".join(question.split())})

    if not (any(out_labels.values()) or enabled or out_checks or out_criteria):
        raise _reject(400, "EVAL_EMPTY", "Turn on at least one check: labels, rubric, a text "
                                         "check or a judge question.")
    return {"labels": out_labels,
            "rubric": {"enabled": enabled, "weights": out_weights,
                       "ignored_claims": sorted(set(ignored))},
            "text_checks": out_checks, "judge": {"criteria": out_criteria}}


# ---- storage --------------------------------------------------------------------------------
def _root(home: Path, account_id: str) -> Path:
    return safe_child(home, ROOT, account_id)


def _dir(home: Path, account_id: str, name: str) -> Path:
    return safe_child(home, ROOT, account_id, name)


def _rev_file(revision: int) -> str:
    return f"rev-{revision:04d}.json"


def _load_index(home: Path, account_id: str, name: str) -> dict[str, Any] | None:
    path = _dir(home, account_id, name) / "definition.json"
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise _reject(500, "EVAL_UNREADABLE", "The definition index is unreadable.") from None
    if (not isinstance(index, dict) or index.get("schema") != INDEX_SCHEMA
            or index.get("name") != name or index.get("account_id") != account_id):
        raise _reject(500, "EVAL_UNREADABLE", "The definition index does not match its path.")
    return index


def _require(home: Path, account_id: str, name: str, *,
             allow_deleted: bool = False) -> dict[str, Any]:
    _check_name(name)
    index = _load_index(home, account_id, name)
    if index is None:
        raise _reject(404, "EVAL_NOT_FOUND", "No evaluation definition has that name.")
    if index.get("deleted_at") and not allow_deleted:
        raise _reject(410, "EVAL_DELETED", "The definition was deleted; its revisions are kept "
                                           "for the runs that used them.")
    return index


def load_revision(home: Path, account_id: str, name: str, revision: int,
                  index: dict[str, Any] | None = None) -> dict[str, Any]:
    index = index or _require(home, account_id, name, allow_deleted=True)
    entry = next((r for r in index["revisions"] if r["revision"] == revision), None)
    if entry is None:
        raise _reject(404, "EVAL_REVISION_NOT_FOUND", "No revision has that number.")
    try:
        data = (_dir(home, account_id, name) / _rev_file(revision)).read_bytes()
    except OSError:
        raise _reject(500, "EVAL_REVISION_MISSING", "The revision file is missing.") from None
    if sha256_bytes(data) != entry["digest"]:
        raise _reject(500, "EVAL_REVISION_CHANGED", "The revision file changed after it was "
                                                    "stored.")
    return json.loads(data)["definition"]


def _write_index(home: Path, name_dir: Path, index: dict[str, Any]) -> None:
    from .registry import atomic_write

    atomic_write(name_dir / "definition.json",
                 json.dumps(index, indent=2, ensure_ascii=False).encode("utf-8"), base=home)


def _store_revision(home: Path, name_dir: Path, name: str, revision: int,
                    definition: dict[str, Any], index: dict[str, Any] | None) -> str:
    """Write one immutable revision (call with :func:`_locked` held). An unreferenced file is
    an orphan of an interrupted write and is replaced."""
    from .registry import atomic_write

    if index is not None and any(r["revision"] == revision for r in index["revisions"]):
        raise _reject(409, "EVAL_STALE_REVISION", "That revision already exists.")
    data = canonical_json({"schema": REVISION_SCHEMA, "name": name, "revision": revision,
                           "definition": definition}).encode("utf-8")
    atomic_write(name_dir / _rev_file(revision), data, base=home)
    return sha256_bytes(data)


@contextmanager
def _locked(home: Path, account_id: str) -> Iterator[None]:
    """Serialize definition writes of one account across threads and processes."""
    from .paths import private_mkdir
    from .prompt_variants import _lock_file, _unlock_file

    root = _root(home, account_id)
    with _WRITE_LOCK:
        private_mkdir(root, home)
        with open(root / ".lock", "a+b") as handle:
            try:
                _lock_file(handle)
            except ReplyOpsError:
                raise _reject(503, "EVAL_BUSY", "Another definition write is in progress; "
                                                "retry.") from None
            try:
                yield
            finally:
                _unlock_file(handle)


# ---- views ----------------------------------------------------------------------------------
def _revision_view(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: entry.get(k) for k in ("revision", "digest", "created_at", "created_by",
                                      "approved_at", "approved_by", "self_approved")}


def _summary(index: dict[str, Any]) -> dict[str, Any]:
    current = index["revisions"][-1]
    approved = [r["revision"] for r in index["revisions"] if r.get("approved_at")]
    return {"name": index["name"], "builtin": False,
            "description": index.get("description", ""),
            "revision": index["current_revision"], "digest": current["digest"],
            "current_approved": bool(current.get("approved_at")),
            "approved_revision": approved[-1] if approved else None,
            "created_at": index["created_at"], "created_by": index["created_by"],
            "updated_at": current["created_at"], "updated_by": current["created_by"],
            "deleted_at": index.get("deleted_at"), "revisions": len(index["revisions"])}


def _builtin_summary() -> dict[str, Any]:
    definition = builtin_definition()
    return {"name": BUILTIN, "builtin": True,
            "description": "Built in: the shipped Triage eval and the frozen reply rubric.",
            "revision": 1, "digest": sha256_bytes(canonical_json(definition).encode("utf-8")),
            "current_approved": True, "approved_revision": 1, "created_at": None,
            "created_by": "replyops", "updated_at": None, "updated_by": "replyops",
            "deleted_at": None, "revisions": 1}


def list_definitions(home: Path, account_id: str) -> list[dict[str, Any]]:
    from .prompt_variants import NAME_RE

    out = [_builtin_summary()]
    root = _root(home, account_id)
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or not NAME_RE.match(child.name) or child.name == BUILTIN:
                continue
            index = _load_index(home, account_id, child.name)
            if index is not None and not index.get("deleted_at"):
                out.append(_summary(index))
    return out


def detail(home: Path, account_id: str, name: str,
           revision: int | None = None) -> dict[str, Any]:
    if name == BUILTIN:
        if revision not in (None, 1):
            raise _reject(404, "EVAL_REVISION_NOT_FOUND", "No revision has that number.")
        summary = _builtin_summary()
        return {**summary, "shown_revision": 1, "shown_approved": True,
                "history": [{"revision": 1, "digest": summary["digest"], "created_at": None,
                             "created_by": "replyops", "approved_at": None,
                             "approved_by": "replyops", "self_approved": False}],
                "definition": builtin_definition()}
    index = _require(home, account_id, name, allow_deleted=revision is not None)
    number = index["current_revision"] if revision is None else revision
    definition = load_revision(home, account_id, name, number, index)
    entry = next(r for r in index["revisions"] if r["revision"] == number)
    return {**_summary(index), "shown_revision": number,
            "shown_approved": bool(entry.get("approved_at")),
            "history": [_revision_view(r) for r in index["revisions"]],
            "definition": definition}


def resolve(home: Path, account_id: str, name: str,
            revision: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """The approved definition a run uses (``revision``, or the latest approved one)."""
    if name == BUILTIN:
        if revision not in (None, 1):
            raise _reject(404, "EVAL_REVISION_NOT_FOUND", "No revision has that number.")
        summary = _builtin_summary()
        return builtin_definition(), {"name": BUILTIN, "revision": 1,
                                      "digest": summary["digest"]}
    index = _require(home, account_id, name)
    approved = [r for r in index["revisions"] if r.get("approved_at")]
    if revision is not None:
        entry = next((r for r in index["revisions"] if r["revision"] == revision), None)
        if entry is None:
            raise _reject(404, "EVAL_REVISION_NOT_FOUND", "No revision has that number.")
        if not entry.get("approved_at"):
            raise _reject(409, "EVAL_NOT_APPROVED", f"Revision {revision} is not approved; "
                                                    "approve it before running it.")
    elif not approved:
        raise _reject(409, "EVAL_NOT_APPROVED", "No revision of this definition is approved "
                                                "yet; approve one before running it.")
    else:
        entry = approved[-1]
    definition = load_revision(home, account_id, name, entry["revision"], index)
    return definition, {"name": name, "revision": entry["revision"],
                        "digest": entry["digest"]}


# ---- writes (authorized and audited) ----------------------------------------------------
def _guarded(ws: Any, principal: str, account_id: str, action: str, subject: str, fn):
    ws.authorize(principal, account_id, action, subject)
    try:
        try:
            result = fn()
        except OSError:
            raise _reject(503, "EVAL_WRITE_FAILED", "The definition could not be stored; "
                                                    "retry.") from None
    except ReplyOpsError as exc:
        ws.audit(principal, account_id, action, subject, "denied", exc.code)
        raise
    ws.audit(principal, account_id, action, f"{subject}@{result['revision']}",
             result.get("outcome", "ok"))
    return result


def create(ws: Any, *, principal: str, account_id: str, body: Any) -> dict[str, Any]:
    """A new definition from ``definition`` (or a copy of ``from``: ``default`` or another
    definition's latest revision). Revision 1 starts unapproved."""
    from .registry import now

    body = _only(body, "request", {"name", "description", "from", "definition"})
    name = _check_name(body.get("name"))

    def run() -> dict[str, Any]:
        description = _one_line(body.get("description"), "description", MAX_DESCRIPTION,
                                required=False)
        if "definition" in body:
            definition = validate_definition(body["definition"])
        else:
            source = body.get("from", BUILTIN)
            if source == BUILTIN:
                definition = builtin_definition()
            else:
                index = _require(ws.home, account_id, _check_name(source))
                definition = load_revision(ws.home, account_id, source,
                                           index["current_revision"], index)
        with _locked(ws.home, account_id):
            if _load_index(ws.home, account_id, name) is not None:
                raise _reject(409, "EVAL_EXISTS", "A definition (or a deleted one) already has "
                                                  "that name.")
            name_dir = _dir(ws.home, account_id, name)
            digest = _store_revision(ws.home, name_dir, name, 1, definition, None)
            at = now()
            index = {"schema": INDEX_SCHEMA, "account_id": account_id, "name": name,
                     "description": description, "created_at": at, "created_by": principal,
                     "current_revision": 1, "deleted_at": None, "deleted_by": None,
                     "revisions": [{"revision": 1, "digest": digest, "created_at": at,
                                    "created_by": principal, "approved_at": None,
                                    "approved_by": None, "self_approved": None}]}
            _write_index(ws.home, name_dir, index)
        return {**_summary(index), "outcome": "created"}

    return _guarded(ws, principal, account_id, "eval_definition_create", name, run)


def update(ws: Any, *, principal: str, account_id: str, name: str,
           body: Any) -> dict[str, Any]:
    """A new immutable, unapproved revision from ``base_revision`` (the current one)."""
    from .registry import now

    _check_name(name)
    body = _only(body, "request", {"base_revision", "description", "definition"})

    def run() -> dict[str, Any]:
        base = body.get("base_revision")
        if isinstance(base, bool) or not isinstance(base, int):
            raise _reject(400, "INVALID_REQUEST", "base_revision (the revision you edited) is "
                                                  "required.")
        with _locked(ws.home, account_id):
            index = _require(ws.home, account_id, name)
            if base != index["current_revision"]:
                raise _reject(409, "EVAL_STALE_REVISION",
                              f"The definition is at revision {index['current_revision']}; "
                              "reload it and apply your change again.")
            old = load_revision(ws.home, account_id, name, base, index)
            definition = (validate_definition(body["definition"]) if "definition" in body
                          else old)
            description = (_one_line(body["description"], "description", MAX_DESCRIPTION,
                                     required=False) if "description" in body
                           else index.get("description", ""))
            name_dir = _dir(ws.home, account_id, name)
            if definition == old:
                if description == index.get("description", ""):
                    raise _reject(400, "EVAL_UNCHANGED", "Nothing changed.")
                index["description"] = description
                _write_index(ws.home, name_dir, index)
                return {**_summary(index), "outcome": "described"}
            revision = base + 1
            digest = _store_revision(ws.home, name_dir, name, revision, definition, index)
            index["description"] = description
            index["current_revision"] = revision
            index["revisions"].append({"revision": revision, "digest": digest,
                                       "created_at": now(), "created_by": principal,
                                       "approved_at": None, "approved_by": None,
                                       "self_approved": None})
            _write_index(ws.home, name_dir, index)
        return {**_summary(index), "outcome": "updated"}

    return _guarded(ws, principal, account_id, "eval_definition_update", name, run)


def approve(ws: Any, *, principal: str, account_id: str, name: str,
            revision: int) -> dict[str, Any]:
    """Approve one revision for runs. Self-approval is allowed and recorded."""
    from .registry import now

    _check_name(name)

    def run() -> dict[str, Any]:
        with _locked(ws.home, account_id):
            index = _require(ws.home, account_id, name)
            entry = next((r for r in index["revisions"] if r["revision"] == revision), None)
            if entry is None:
                raise _reject(404, "EVAL_REVISION_NOT_FOUND", "No revision has that number.")
            if entry.get("approved_at"):
                raise _reject(409, "EVAL_ALREADY_APPROVED", "That revision is already "
                                                            "approved.")
            load_revision(ws.home, account_id, name, revision, index)  # digest check first
            entry.update(approved_at=now(), approved_by=principal,
                         self_approved=principal == entry["created_by"])
            _write_index(ws.home, _dir(ws.home, account_id, name), index)
        return {**_summary(index), "revision": revision, "outcome": "approved",
                "self_approved": entry["self_approved"]}

    return _guarded(ws, principal, account_id, "eval_definition_approve", name, run)


def delete(ws: Any, *, principal: str, account_id: str, name: str) -> dict[str, Any]:
    """Retire a definition; its revisions and past run reports stay."""
    from .registry import now

    _check_name(name)

    def run() -> dict[str, Any]:
        with _locked(ws.home, account_id):
            index = _require(ws.home, account_id, name)
            index["deleted_at"], index["deleted_by"] = now(), principal
            _write_index(ws.home, _dir(ws.home, account_id, name), index)
        return {**_summary(index), "outcome": "deleted"}

    return _guarded(ws, principal, account_id, "eval_definition_delete", name, run)
