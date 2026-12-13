# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The ReplyOps registry: imports, declarations, validations, approvals, snapshots, audit.

Layout under the runtime home (git-ignored ``artifacts/replyops`` by default)::

    registry.db                                 metadata only (digests, counts, codes)
    private/<account>/<import>/records.jsonl    canonical imported records; never downstream
    private/<account>/<import>/lineage.json     family -> thread mapping and handle key (Phase 3)
    private/<account>/<converted>/*.jsonl       candidate converted records, cases, references
    private/<account>/corrections/<id>.json     default-real operator corrections (quarantine)
    synthetic/<account>/<snapshot>/             approved immutable snapshots only (converted
                                                ones add cases.jsonl and the hidden
                                                references.jsonl)
    replays/<account>/<id>.json                 replay reports (metadata only)
    feedback/<account>/<id>.json                validated, explicitly declared synthetic
                                                corrections (the synthetic feedback ledger)

Downstream code (the fake drafter, model-callable tools) reaches records only through
:meth:`Workspace.load_snapshot`, which reads the ``synthetic`` tree after verifying approval and
digest. Nothing downstream resolves a path under ``private``.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .accounts import (
    ACCOUNTS_FILE,
    OPERATORS_FILE,
    Accounts,
    accounts_from_raw,
    authorize_operator,
    operators_from_raw,
)
from .errors import PermissionDenied, ReplyOpsError
from .paths import config_dir, private_mkdir, replyops_home, restrict_file, safe_child
from .records import (
    EmailMessage,
    canonical_json,
    correction_fingerprint,
    digest_json,
    load_records,
    records_digest,
    sha256_bytes,
)

# ``class_source = 'converted'``: a synthetic dataset produced by Phase 3 conversion of a real
# import (never a declaration). Kept separate so older registries can be rebuilt in place.
IMPORTS_TABLE = """
CREATE TABLE IF NOT EXISTS {name} (
    import_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    importer TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    file_digest TEXT NOT NULL,
    mapping_digest TEXT NOT NULL,
    format TEXT NOT NULL,
    record_count INTEGER NOT NULL,
    duplicate_count INTEGER NOT NULL,
    records_digest TEXT NOT NULL,
    store_digest TEXT NOT NULL,
    input_class TEXT NOT NULL CHECK (input_class IN ('real', 'synthetic')),
    class_source TEXT NOT NULL CHECK (class_source IN ('default', 'explicit', 'converted')),
    stage TEXT NOT NULL CHECK (stage IN ('quarantined', 'pending_approval', 'approved')),
    blocking_codes TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (account_id, file_digest, mapping_digest)
);
"""
SCHEMA = IMPORTS_TABLE.format(name="imports") + """
CREATE TABLE IF NOT EXISTS declarations (
    import_id TEXT PRIMARY KEY REFERENCES imports(import_id),
    declared_class TEXT NOT NULL CHECK (declared_class IN ('real', 'synthetic')),
    operator TEXT NOT NULL,
    declared_at TEXT NOT NULL,
    file_digest TEXT NOT NULL,
    scope TEXT NOT NULL,
    provenance TEXT,
    provenance_digest TEXT
);
CREATE TABLE IF NOT EXISTS validations (
    validation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id TEXT NOT NULL REFERENCES imports(import_id),
    ran_at TEXT NOT NULL,
    passed INTEGER NOT NULL,
    report_digest TEXT NOT NULL,
    findings TEXT NOT NULL,
    counts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    import_id TEXT NOT NULL UNIQUE REFERENCES imports(import_id),
    snapshot_digest TEXT NOT NULL,
    records_digest TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    approver TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    message_count INTEGER NOT NULL,
    thread_count INTEGER NOT NULL,
    manifest_digest TEXT
);
CREATE TABLE IF NOT EXISTS corrections (
    correction_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    operator TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    text_digest TEXT NOT NULL,
    input_class TEXT NOT NULL CHECK (input_class IN ('real', 'synthetic')),
    class_source TEXT NOT NULL CHECK (class_source IN ('default', 'explicit', 'converted')),
    stage TEXT NOT NULL CHECK (stage IN ('quarantined', 'pending_approval',
                                         'synthetic_feedback')),
    blocking_codes TEXT NOT NULL,
    provenance_digest TEXT,
    report_digest TEXT,
    store_digest TEXT NOT NULL,
    approver TEXT,
    approved_at TEXT,
    derived_from TEXT,
    snapshot_id TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    account_id TEXT,
    action TEXT NOT NULL,
    subject TEXT,
    outcome TEXT NOT NULL,
    code TEXT,
    simulated INTEGER NOT NULL DEFAULT 0
);
-- Content digests of every imported record. Rows outlive a purge (a one-way digest, no
-- content) so purged real records cannot come back as a "synthetic" import.
CREATE TABLE IF NOT EXISTS record_digests (
    import_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    PRIMARY KEY (import_id, content_digest)
);
CREATE INDEX IF NOT EXISTS record_digests_by_content
    ON record_digests (account_id, content_digest);
CREATE TABLE IF NOT EXISTS indexed_imports (
    import_id TEXT PRIMARY KEY
);
-- Phase 3: source-family split manifests (handles, splits, counts only; assigned before
-- generation and immutable), conversion runs, the attempt budget ledger, and replay runs.
CREATE TABLE IF NOT EXISTS split_manifests (
    import_id TEXT PRIMARY KEY REFERENCES imports(import_id),
    account_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    recipe_digest TEXT NOT NULL,
    manifest_digest TEXT NOT NULL,
    manifest TEXT NOT NULL,
    lineage_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversions (
    conversion_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    source_import_id TEXT NOT NULL,
    output_import_id TEXT,
    scope TEXT NOT NULL CHECK (scope IN ('development', 'sealed_test')),
    converter TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'candidate', 'failed', 'approved',
                                           'withdrawn')),
    recipe_digest TEXT NOT NULL,
    manifest_digest TEXT NOT NULL,
    report_digest TEXT,
    report TEXT,
    complete INTEGER,
    code TEXT
);
CREATE TABLE IF NOT EXISTS budget_ledger (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversion_id TEXT NOT NULL,
    family TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    lm_calls INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    codes TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replay_runs (
    replay_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    split TEXT NOT NULL,
    operator TEXT NOT NULL,
    ran_at TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS config_pins (
    name TEXT PRIMARY KEY,
    digest TEXT NOT NULL,
    content TEXT NOT NULL,
    pinned_at TEXT NOT NULL,
    pinned_by TEXT NOT NULL
);
-- Hardening round 2. Normalized overlap digests (records.EmailMessage.overlap_digest) of
-- every imported record; like record_digests they outlive a purge or withdrawal.
CREATE TABLE IF NOT EXISTS record_overlap (
    import_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    overlap_digest TEXT NOT NULL,
    PRIMARY KEY (import_id, overlap_digest)
);
CREATE INDEX IF NOT EXISTS record_overlap_by_digest
    ON record_overlap (account_id, overlap_digest);
CREATE TABLE IF NOT EXISTS overlap_indexed_imports (
    import_id TEXT PRIMARY KEY
);
-- One-way real-history index for corrections: keyed digests of the folded text and of its
-- word shingles, for every real, quarantined, rejected, purged or withdrawn correction.
CREATE TABLE IF NOT EXISTS correction_history (
    account_id TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'shingle')),
    digest TEXT NOT NULL,
    PRIMARY KEY (account_id, entry_id, kind, digest)
);
CREATE INDEX IF NOT EXISTS correction_history_by_digest
    ON correction_history (account_id, kind, digest);
-- Every Hermes profile ever named in a pinned accounts.json (enabled or not). The guard
-- treats them as ReplyOps-bound even after removal from the config.
CREATE TABLE IF NOT EXISTS bound_profiles (
    profile TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL
);
-- ReplyOps approval binding: digest of the whole approved draft record (subject, plan,
-- uncertainties, input class...), checked by approval_valid.
CREATE TABLE IF NOT EXISTS review_bindings (
    review_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    approval_digest TEXT NOT NULL,
    bound_at TEXT NOT NULL
);
-- A registry created by ``replyops demo`` (replyops.demo). The row is written only into a
-- brand-new registry and never removed: its simulated principals act only inside the demo
-- runner, and every other open of the registry is read-only (DEMO_ACTIONS).
CREATE TABLE IF NOT EXISTS demo_registry (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token TEXT NOT NULL,
    simulated_principals TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- Hardening round 3. Account-level lineage index: keyed HMACs (conversion.lineage_keys) of
-- normalized thread IDs, Message-IDs and record overlap digests, mapped to the family and
-- split they were assigned in each split import. A thread already assigned in another import
-- of the same account inherits that split (or is quarantined).
CREATE TABLE IF NOT EXISTS split_lineage (
    account_id TEXT NOT NULL,
    lineage_key TEXT NOT NULL,
    import_id TEXT NOT NULL,
    family TEXT NOT NULL,
    split TEXT NOT NULL,
    PRIMARY KEY (account_id, lineage_key, import_id, family)
);
CREATE INDEX IF NOT EXISTS split_lineage_by_family ON split_lineage (import_id, family);
CREATE TABLE IF NOT EXISTS lineage_indexed_imports (
    import_id TEXT PRIMARY KEY
);
-- Snapshots revoked by a purge or withdrawal; PersonaDesk drafts made from them are scrubbed
-- (scrubbed_at set) as soon as a job ledger is available.
CREATE TABLE IF NOT EXISTS revoked_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    revoked_at TEXT NOT NULL,
    scrubbed_at TEXT
);
-- Sealed-test exposure: a row is written before any sealed case reaches the LM.
CREATE TABLE IF NOT EXISTS sealed_exposures (
    exposure_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    operator TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('started', 'completed', 'aborted',
                                           'hindsight_leak')),
    replay_id TEXT
);
-- A re-pin that changes an account's fictional_demo flag is proposed by one pinned operator
-- of that account and confirmed by a different one.
CREATE TABLE IF NOT EXISTS config_pin_proposals (
    digest TEXT PRIMARY KEY,
    proposed_by TEXT NOT NULL,
    proposed_at TEXT NOT NULL
);
-- Phase 4. Bounded optimization jobs (one learning component: the writer instructions).
-- A job is promotable only from status 'completed'; a crashed run stays 'running' until it is
-- marked 'aborted' and is never evaluated or released.
CREATE TABLE IF NOT EXISTS optimization_jobs (
    job_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    operator TEXT NOT NULL,
    started_at TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'incomplete', 'failed',
                                           'aborted')),
    code TEXT,
    seed INTEGER NOT NULL,
    component TEXT NOT NULL,
    budget TEXT NOT NULL,
    optimizer TEXT NOT NULL,
    learning_set_digest TEXT NOT NULL,
    learning_set TEXT NOT NULL,
    base_program_digest TEXT NOT NULL,
    base_release_id TEXT,
    candidate_digest TEXT,
    candidate_diff TEXT,
    usage TEXT,
    result TEXT
);
-- Phase 4 cost ledger: reservations before dispatch and actual usage per role (the offline
-- fake LM costs nothing, but every call is counted).
CREATE TABLE IF NOT EXISTS cost_ledger (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'reflection', 'evaluator')),
    kind TEXT NOT NULL CHECK (kind IN ('reservation', 'usage')),
    lm TEXT NOT NULL,
    calls INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    usd REAL NOT NULL,
    at TEXT NOT NULL
);
-- Phase 4 independent evaluations of a frozen candidate against its baseline on a sealed
-- test snapshot (report file digest-bound; metadata only).
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    evaluator TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    exposure_id TEXT NOT NULL,
    candidate_digest TEXT NOT NULL,
    baseline_digest TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('retain', 'reject')),
    report_digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- Phase 4 DSPy program releases (the manifests live in the PersonaDesk release registry under
-- <home>/artifacts/releases; this row binds them to the job and the evaluation).
CREATE TABLE IF NOT EXISTS program_releases (
    release_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    evaluation_id TEXT NOT NULL,
    program_digest TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    manifest_hash TEXT NOT NULL
);
"""
HANDLE_KEY_FILE = "handle.key"
CONFIG_PIN = "authorization"
SNAPSHOT_GRANTS = ("synthetic_drafting",)
# On a demo registry opened outside the demo runner only these actions are allowed: metadata
# reads and the purge of a quarantined real import (which only deletes). Nothing can import,
# approve, draft, review, replay or re-pin there, and no simulated approval is trusted.
DEMO_ACTIONS = frozenset({"list", "status", "show", "history", "conversion_status", "purge"})
SIMULATED_TAG = "(simulated)"


@dataclass(frozen=True)
class DemoSession:
    """The demo runner's claim on a demo registry (``replyops.demo`` only; never built from a
    command-line flag or an environment variable)."""

    token: str
    simulated_principals: tuple[str, ...]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def atomic_write(path: Path, data: bytes, base: Path | None = None) -> None:
    """Write ``data`` atomically. Directories created under ``base`` are owner-only (0700)
    and the file is 0600 (``mkstemp``) on POSIX; see :func:`paths.restrict_dir` for Windows."""
    if base is not None:
        private_mkdir(path.parent, base)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        restrict_file(Path(tmp))  # 0600, or 0660 in a group-shared home
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> Any:
    """Read the file's bytes exactly once and parse those bytes (``None`` if absent)."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return json.loads(data.decode("utf-8-sig"))


def config_document(config: Path) -> dict[str, Any]:
    """The authorization configuration as pinned: both files, parsed (``None`` if absent).

    Each file is read once; the caller derives the digest, the account view and the operator
    allowlist from this one document, so an edit between reads cannot split them."""
    return {"accounts": _read_json(config / ACCOUNTS_FILE),
            "operators": _read_json(config / OPERATORS_FILE)}


def _account_operators(document: dict[str, Any]) -> dict[str, set[str]]:
    """``{account_id: operators listed for it}`` in a config document."""
    out: dict[str, set[str]] = {}
    for user, ids in operators_from_raw(document.get("operators")).items():
        for account_id in ids:
            out.setdefault(account_id, set()).add(user)
    return out


def changed_accounts(old: dict[str, Any], new: dict[str, Any]) -> set[str]:
    """Accounts whose binding (any field of the account entry) or operator list differs."""
    old_accounts = (old.get("accounts") or {}).get("accounts", {})
    new_accounts = (new.get("accounts") or {}).get("accounts", {})
    changed = {a for a in set(old_accounts) | set(new_accounts)
               if old_accounts.get(a) != new_accounts.get(a)}
    old_ops, new_ops = _account_operators(old), _account_operators(new)
    changed |= {a for a in set(old_ops) | set(new_ops)
                if old_ops.get(a, set()) != new_ops.get(a, set())}
    return changed


def demo_flag_changes(old: dict[str, Any], new: dict[str, Any]) -> set[str]:
    """Accounts in both config documents whose ``fictional_demo`` flag differs (removing an
    account is not a flag change; a re-pin cannot add one)."""
    def flags(document: dict[str, Any]) -> dict[str, bool]:
        accounts = (document.get("accounts") or {}).get("accounts", {})
        return {a: item.get("fictional_demo") is True for a, item in accounts.items()
                if isinstance(item, dict)}

    before, after = flags(old), flags(new)
    return {a for a in set(before) & set(after) if before[a] != after[a]}


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    account_id: str
    import_id: str
    snapshot_digest: str
    records: list[EmailMessage]

    def thread(self, thread_id: str) -> list[EmailMessage]:
        return sorted((r for r in self.records if r.thread_id == thread_id),
                      key=lambda r: (r.sent_at, r.message_id))


class Workspace:
    """Registry connection plus account/operator configuration.

    The authorization configuration is pinned to the registry: the first open records the
    digest (and parsed content) of ``accounts.json`` + ``operators.json``; a later open with a
    different configuration is refused (``CONFIG_CHANGED``) until an operator listed in the
    *pinned* allowlist re-pins it with :meth:`repin_config`. Opening the shared registry with
    another configuration folder therefore cannot swap the operator allowlist.
    """

    def __init__(self, home: Path, config: Path, *, verify_config: bool = True,
                 demo: DemoSession | None = None):
        self.home = home
        self.config = config
        # One read of each config file: the digest, accounts and operators all come from the
        # same parsed document, so authorization uses exactly what the pin check compared.
        document = config_document(config)
        self.document = document
        self.accounts: Accounts = accounts_from_raw(document["accounts"])
        self.operators = operators_from_raw(document["operators"])
        self.config_digest = digest_json(document)
        db = home / "registry.db"
        self.conn = sqlite3.connect(db, timeout=30)
        try:
            restrict_file(db)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()
            self._open_demo(demo)
            self.pinned = self._pin(document)
            if verify_config and self.config_changed:
                raise ReplyOpsError(
                    "CONFIG_CHANGED",
                    "The ReplyOps authorization config differs from the one pinned to this "
                    "registry. An operator in the pinned allowlist must re-pin it "
                    "(replyops config-pin --confirm-digest <config_digest>).",
                    {"pinned_digest": self.pinned["digest"],
                     "config_digest": self.config_digest})
            self._record_bound_profiles(json.loads(self.pinned["content"]))
            if not self.config_changed:
                self._record_bound_profiles(document)
            self._backfill_record_index()
            self._backfill_correction_history()
        except BaseException:
            self.conn.close()
            raise

    # ---- demo registries (replyops demo) --------------------------------------------------
    def _open_demo(self, demo: DemoSession | None) -> None:
        """Bind a :class:`DemoSession` (demo runner) or detect a demo registry (everyone else).

        A demo row is only ever written into a brand-new registry (no pinned config, no
        imports), so the demo runner cannot turn an existing registry into a demo one, and a
        session whose token differs from the registry's is refused."""
        row = self.conn.execute("SELECT * FROM demo_registry WHERE id = 1").fetchone()
        if demo is not None:
            if row is None:
                used = self.conn.execute(
                    "SELECT (SELECT COUNT(*) FROM config_pins) + (SELECT COUNT(*) FROM imports)"
                ).fetchone()[0]
                if used:
                    raise ReplyOpsError("DEMO_REGISTRY_REFUSED",
                                        "The demo runs only in a new, empty registry.")
                self.conn.execute(
                    "INSERT INTO demo_registry (id, token, simulated_principals, created_at)"
                    " VALUES (1, ?, ?, ?)",
                    (demo.token, json.dumps(list(demo.simulated_principals)), now()))
                self.conn.commit()
                row = self.conn.execute("SELECT * FROM demo_registry WHERE id = 1").fetchone()
            elif not secrets.compare_digest(row["token"], demo.token):
                raise ReplyOpsError("DEMO_REGISTRY_REFUSED",
                                    "This registry belongs to another demo run.")
        self.demo_token: str | None = row["token"] if row else None
        self.simulated_principals: frozenset[str] = frozenset(
            json.loads(row["simulated_principals"]) if row else ())
        self.demo_runner = demo is not None

    @property
    def is_demo(self) -> bool:
        """A registry created by ``replyops demo`` (read-only outside the demo runner)."""
        return self.demo_token is not None

    def simulated(self, principal: str | None) -> bool:
        """Whether ``principal`` is a demo-only simulated operator."""
        return principal is not None and (principal in self.simulated_principals
                                          or SIMULATED_TAG in principal)

    def demo_fields(self, approver: str | None) -> dict[str, Any]:
        """Receipt fields for an approval made by a simulated demo operator."""
        if not self.simulated(approver):
            return {}
        return {"demo_simulated_approval": True,
                "demo_note": "Simulated second operator inside replyops demo; not a real "
                             "four-eyes approval and never trusted outside the demo."}

    @classmethod
    def open(cls, home: str | Path | None = None, config: str | Path | None = None, *,
             verify_config: bool = True) -> Workspace:
        return cls(replyops_home(home), config_dir(config), verify_config=verify_config)

    def close(self) -> None:
        self.conn.close()

    # ---- schema upgrades (registries created before the hardening pass) -----------------
    def _columns(self, table: str) -> set[str]:
        return {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        if "simulated" not in self._columns("audit"):
            self.conn.execute("ALTER TABLE audit ADD COLUMN simulated INTEGER NOT NULL DEFAULT 0")
        if "manifest_digest" not in self._columns("snapshots"):
            # Old snapshots get NULL and fail the integrity check (fail closed).
            self.conn.execute("ALTER TABLE snapshots ADD COLUMN manifest_digest TEXT")
        if "derived_from" not in self._table_sql("corrections"):  # before phase 3
            old = ", ".join(sorted(self._columns("corrections")))
            self.conn.execute("ALTER TABLE corrections RENAME TO corrections_v0")
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"INSERT INTO corrections ({old}) SELECT {old} FROM corrections_v0")
            self.conn.execute("DROP TABLE corrections_v0")
        if "snapshot_id" not in self._columns("corrections"):  # before hardening round 3
            # Old corrections get NULL: they are not learning material (fail closed).
            self.conn.execute("ALTER TABLE corrections ADD COLUMN snapshot_id TEXT")
        if "'withdrawn'" not in self._table_sql("conversions"):  # before hardening round 3
            self.conn.execute("ALTER TABLE conversions RENAME TO conversions_v0")
            self.conn.executescript(SCHEMA)
            self.conn.execute("INSERT INTO conversions SELECT * FROM conversions_v0")
            self.conn.execute("DROP TABLE conversions_v0")
        if "purpose" not in self._columns("sealed_exposures"):  # before phase 4
            # Existing exposures were sealed replays; evaluations record their own purpose.
            self.conn.execute("ALTER TABLE sealed_exposures ADD COLUMN purpose TEXT")
            self.conn.execute("ALTER TABLE sealed_exposures ADD COLUMN evaluation_id TEXT")
        if "'converted'" not in self._table_sql("imports"):
            # Rebuild ``imports`` to allow class_source 'converted' (SQLite cannot alter a
            # CHECK). Other tables reference it by name, so foreign keys are off for the swap.
            self.conn.commit()
            self.conn.execute("PRAGMA foreign_keys=OFF")
            try:
                self.conn.executescript(
                    "BEGIN;" + IMPORTS_TABLE.format(name="imports_v1")
                    + "INSERT INTO imports_v1 SELECT * FROM imports; DROP TABLE imports;"
                    " ALTER TABLE imports_v1 RENAME TO imports; COMMIT;")
            finally:
                self.conn.execute("PRAGMA foreign_keys=ON")

    def _table_sql(self, table: str) -> str:
        row = self.conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table'"
                                " AND name = ?", (table,)).fetchone()
        return row["sql"] if row else ""

    # ---- configuration pin ---------------------------------------------------------------
    def _pin(self, document: dict[str, Any]) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM config_pins WHERE name = ?",
                                (CONFIG_PIN,)).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT OR IGNORE INTO config_pins (name, digest, content, pinned_at, pinned_by)"
                " VALUES (?, ?, ?, ?, 'first-use')",
                (CONFIG_PIN, self.config_digest, canonical_json(document), now()))
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM config_pins WHERE name = ?",
                                    (CONFIG_PIN,)).fetchone()
        return dict(row)

    @property
    def config_changed(self) -> bool:
        return self.pinned["digest"] != self.config_digest

    def repin_config(self, principal: str, confirm_digest: str | None) -> dict[str, Any]:
        """Pin the current configuration.

        Rules (all against the *pinned* configuration): the principal must be a pinned
        operator; for every account whose binding or operator list changes, the principal
        must be one of that account's pinned operators (so a brand-new account, which has no
        pinned operators, cannot be added by a re-pin of an existing registry); and the
        principal may not gain access to any account they were not already pinned for
        (self-grants are refused outright, ``SELF_GRANT``). A change to an account's
        ``fictional_demo`` flag (which unlocks real-input conversion) needs two distinct pinned
        operators of that account: the first call records a proposal for this exact digest
        (``pinned: false``), a different one confirms it (``SECOND_OPERATOR_REQUIRED``
        otherwise). The stored content and digest come from the same single read the
        authorization check used.
        """
        pinned = json.loads(self.pinned["content"])
        operators = operators_from_raw(pinned.get("operators"))

        def deny(code: str, message: str) -> ReplyOpsError:
            self.audit(principal, None, "config_pin", None, "denied", code)
            if code == "PERMISSION_DENIED":
                return PermissionDenied(None, message)
            return ReplyOpsError(code, message)

        if self.is_demo:
            raise deny("DEMO_HOME_READ_ONLY", "A demo registry's configuration is fixed.")

        mine = set(operators.get(principal, ()))
        if not mine:
            raise deny("PERMISSION_DENIED", "Only an operator in the pinned allowlist may re-pin.")
        if confirm_digest != self.config_digest:
            raise deny("CONFIG_PIN_UNCONFIRMED", "Re-pinning must confirm the new config_digest.")
        document = self.document
        if set(operators_from_raw(document.get("operators")).get(principal, ())) - mine:
            raise deny("SELF_GRANT", "A re-pin may not grant its own operator new accounts; "
                       "another pinned operator of the account must make that change.")
        if changed_accounts(pinned, document) - mine:
            raise deny("PERMISSION_DENIED", "Only a pinned operator of every changed account "
                       "may re-pin this change.")
        flipped = demo_flag_changes(pinned, document)
        if flipped:
            # The fictional_demo flag unlocks real-input conversion: two distinct pinned
            # operators of every such account must agree (one proposes, another confirms).
            proposal = self.conn.execute(
                "SELECT * FROM config_pin_proposals WHERE digest = ?",
                (self.config_digest,)).fetchone()
            if proposal is None:
                self.conn.execute(
                    "INSERT INTO config_pin_proposals (digest, proposed_by, proposed_at)"
                    " VALUES (?, ?, ?)", (self.config_digest, principal, now()))
                self.conn.commit()
                self.audit(principal, None, "config_pin", None, "proposed",
                           "SECOND_OPERATOR_REQUIRED")
                return {"ok": True, "pinned": False, "pending_confirmation": True,
                        "previous_digest": self.pinned["digest"],
                        "config_digest": self.config_digest,
                        "note": "This change sets or clears fictional_demo; a different pinned "
                                "operator of the account must confirm the same digest."}
            account_ops = _account_operators(pinned)
            if proposal["proposed_by"] == principal or any(
                    proposal["proposed_by"] not in account_ops.get(a, set()) for a in flipped):
                raise deny("SECOND_OPERATOR_REQUIRED",
                           "A fictional_demo change must be confirmed by a different pinned "
                           "operator of the account than the one who proposed it.")
        previous = self.pinned["digest"]
        self.conn.execute(
            "UPDATE config_pins SET digest = ?, content = ?, pinned_at = ?, pinned_by = ?"
            " WHERE name = ? AND digest = ?",
            (self.config_digest, canonical_json(document), now(), principal, CONFIG_PIN,
             previous))
        self.conn.execute("DELETE FROM config_pin_proposals")
        self.conn.commit()
        self.pinned = self._pin({})
        self._record_bound_profiles(document)
        self.audit(principal, None, "config_pin", None, "pinned")
        return {"ok": True, "previous_digest": previous, "config_digest": self.config_digest,
                "pinned": self.pinned["digest"] == self.config_digest}

    # ---- authority -----------------------------------------------------------------------
    def authorize(self, principal: str, account_id: str, action: str,
                  subject: str | None = None) -> None:
        try:
            if self.simulated(principal) and not (self.demo_runner and principal
                                                  in self.simulated_principals):
                raise ReplyOpsError("SIMULATED_PRINCIPAL",
                                    "Simulated demo operators act only inside replyops demo.")
            if self.is_demo and not self.demo_runner and action not in DEMO_ACTIONS:
                raise ReplyOpsError(
                    "DEMO_HOME_READ_ONLY",
                    "This is a replyops demo home: outside the demo only list, status, show, "
                    "history, gates and purge are allowed. Run replyops demo again instead.")
            self.accounts.get(account_id)
            authorize_operator(self.operators, principal, account_id)
        except ReplyOpsError as exc:
            self.audit(principal, account_id, action, subject, "denied", exc.code)
            raise

    def audit(self, actor: str, account_id: str | None, action: str, subject: str | None,
              outcome: str, code: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO audit (at, actor, account_id, action, subject, outcome, code,"
            " simulated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (now(), actor, account_id, action, subject, outcome, code,
             int(self.simulated(actor))))
        self.conn.commit()

    # ---- storage paths -------------------------------------------------------------------
    def private_records_path(self, account_id: str, import_id: str) -> Path:
        return safe_child(self.home, "private", account_id, import_id, "records.jsonl")

    def private_correction_path(self, account_id: str, correction_id: str) -> Path:
        return safe_child(self.home, "private", account_id, "corrections",
                          f"{correction_id}.json")

    def feedback_path(self, account_id: str, correction_id: str) -> Path:
        return safe_child(self.home, "feedback", account_id, f"{correction_id}.json")

    def snapshot_dir(self, account_id: str, snapshot_id: str) -> Path:
        return safe_child(self.home, "synthetic", account_id, snapshot_id)

    def private_import_file(self, account_id: str, import_id: str, name: str) -> Path:
        """Another private file of one import (lineage, candidate cases, references)."""
        return safe_child(self.home, "private", account_id, import_id, name)

    def replay_report_path(self, account_id: str, replay_id: str) -> Path:
        return safe_child(self.home, "replays", account_id, f"{replay_id}.json")

    def program_path(self, account_id: str, digest: str) -> Path:
        """A frozen DSPy program artifact (instructions only, no source data)."""
        return safe_child(self.home, "programs", account_id, f"prog-{digest}.json")

    def evaluation_report_path(self, account_id: str, evaluation_id: str) -> Path:
        return safe_child(self.home, "evaluations", account_id, f"{evaluation_id}.json")

    # ---- record digest index (retry-after-rejection guard) ------------------------------
    def index_records(self, import_id: str, account_id: str,
                      records: list[EmailMessage]) -> None:
        """Record exact and normalized overlap digests (no commit: callers commit with the
        import row)."""
        self.conn.executemany(
            "INSERT OR IGNORE INTO record_digests (import_id, account_id, content_digest)"
            " VALUES (?, ?, ?)", [(import_id, account_id, r.content_digest) for r in records])
        self.conn.execute("INSERT OR IGNORE INTO indexed_imports (import_id) VALUES (?)",
                          (import_id,))
        self._index_overlap(import_id, account_id, records)

    def _index_overlap(self, import_id: str, account_id: str,
                       records: list[EmailMessage]) -> None:
        self.conn.executemany(
            "INSERT OR IGNORE INTO record_overlap (import_id, account_id, overlap_digest)"
            " VALUES (?, ?, ?)", [(import_id, account_id, r.overlap_digest()) for r in records])
        self.conn.execute("INSERT OR IGNORE INTO overlap_indexed_imports (import_id) VALUES (?)",
                          (import_id,))

    def _backfill_record_index(self) -> None:
        """Index imports created before an index existed, from their private records.

        Purged imports of older registries have no records left: only their exact
        ``record_digests`` rows remain, and those are still checked."""
        rows = self.conn.execute(
            "SELECT * FROM imports WHERE import_id NOT IN (SELECT import_id FROM indexed_imports)"
            " OR import_id NOT IN (SELECT import_id FROM overlap_indexed_imports)").fetchall()
        for row in rows:
            item = dict(row)
            try:
                records = self.read_private_records(item)
            except (OSError, ValueError, ReplyOpsError):
                continue  # stays unindexed; overlap checks then fail closed
            self.index_records(item["import_id"], item["account_id"], records)
            self.conn.commit()

    def overlaps_real_input(self, account_id: str, digests: list[str],
                            exclude_import_id: str | None = None,
                            overlap_digests: list[str] | None = None) -> bool:
        """Whether any record belongs to real input (a quarantined, rejected, purged or
        withdrawn import): an exact ``content_digest`` match, or a normalized
        ``overlap_digest`` match (case, spacing, compatibility forms, Message-/thread IDs and
        timestamp formatting are ignored).

        Fails closed: a real import whose records could not be indexed counts as overlap.
        """
        unindexed = self.conn.execute(
            "SELECT 1 FROM imports WHERE account_id = ? AND input_class = 'real'"
            " AND import_id IS NOT ? AND (import_id NOT IN"
            " (SELECT import_id FROM indexed_imports) OR import_id NOT IN"
            " (SELECT import_id FROM overlap_indexed_imports)) LIMIT 1",
            (account_id, exclude_import_id)).fetchone()
        if unindexed:
            return True
        for table, column, values in (("record_digests", "content_digest", digests),
                                      ("record_overlap", "overlap_digest",
                                       overlap_digests or [])):
            unique = sorted(set(values))
            for start in range(0, len(unique), 500):
                chunk = unique[start:start + 500]
                marks = ", ".join("?" * len(chunk))
                hit = self.conn.execute(
                    f"SELECT 1 FROM {table} d LEFT JOIN imports i ON i.import_id = d.import_id"
                    f" WHERE d.account_id = ? AND d.{column} IN ({marks})"
                    " AND d.import_id IS NOT ? AND (i.import_id IS NULL"
                    " OR i.input_class = 'real') LIMIT 1",
                    (account_id, *chunk, exclude_import_id)).fetchone()
                if hit:
                    return True
        return False

    # ---- correction real-history index (one-way, keyed) ----------------------------------
    def index_correction_text(self, account_id: str, entry_id: str, text: str) -> None:
        """Add a real/quarantined/rejected/withdrawn correction text to the history index
        (keyed digests only; no commit)."""
        text_digest, shingles = correction_fingerprint(text, self.handle_key())
        self.conn.executemany(
            "INSERT OR IGNORE INTO correction_history (account_id, entry_id, kind, digest)"
            " VALUES (?, ?, ?, ?)",
            [(account_id, entry_id, "text", text_digest),
             *((account_id, entry_id, "shingle", s) for s in shingles)])

    def correction_overlaps_history(self, account_id: str, text: str,
                                    threshold: float = 0.5) -> bool:
        """Exact folded-text match, or near duplicate: at least ``threshold`` of the text's
        word shingles occur in one indexed real correction."""
        text_digest, shingles = correction_fingerprint(text, self.handle_key())
        if self.conn.execute(
                "SELECT 1 FROM correction_history WHERE account_id = ? AND kind = 'text'"
                " AND digest = ? LIMIT 1", (account_id, text_digest)).fetchone():
            return True
        hits: dict[str, int] = {}
        unique = sorted(shingles)
        for start in range(0, len(unique), 500):
            chunk = unique[start:start + 500]
            marks = ", ".join("?" * len(chunk))
            for row in self.conn.execute(
                    "SELECT entry_id, COUNT(*) AS n FROM correction_history"
                    f" WHERE account_id = ? AND kind = 'shingle' AND digest IN ({marks})"
                    " GROUP BY entry_id", (account_id, *chunk)):
                hits[row["entry_id"]] = hits.get(row["entry_id"], 0) + row["n"]
        return bool(unique) and any(n >= threshold * len(unique) for n in hits.values())

    def _backfill_correction_history(self) -> None:
        """Index real corrections stored before the history index existed. Corrections purged
        before then left no text and cannot be indexed (documented limitation)."""
        rows = self.conn.execute(
            "SELECT * FROM corrections WHERE input_class = 'real' AND correction_id NOT IN"
            " (SELECT entry_id FROM correction_history)").fetchall()
        for row in rows:
            try:
                data = self.private_correction_path(row["account_id"],
                                                    row["correction_id"]).read_bytes()
                if sha256_bytes(data) != row["store_digest"]:
                    continue
                text = json.loads(data)["text"]
            except (OSError, ValueError, KeyError):
                continue
            self.index_correction_text(row["account_id"], row["correction_id"], text)
            self.conn.commit()

    # ---- pinned profiles and the private handle key -------------------------------------
    def _record_bound_profiles(self, document: dict[str, Any]) -> None:
        accounts = (document.get("accounts") or {}).get("accounts", {})
        profiles = sorted({item["hermes_profile"] for item in accounts.values()
                           if isinstance(item, dict)
                           and isinstance(item.get("hermes_profile"), str)})
        missing = [p for p in profiles if p not in self.ever_bound_profiles()]
        if missing:  # write only when needed (every tool call opens a workspace)
            self.conn.executemany(
                "INSERT OR IGNORE INTO bound_profiles (profile, first_seen) VALUES (?, ?)",
                [(p, now()) for p in missing])
            self.conn.commit()

    def ever_bound_profiles(self) -> set[str]:
        """Every profile any pinned configuration of this registry named."""
        return {r["profile"] for r in self.conn.execute("SELECT profile FROM bound_profiles")}

    def handle_key(self) -> bytes:
        """Per-registry secret for opaque handles and correction fingerprints.

        Generated once, stored owner-only under ``private/`` (never in receipts or the
        registry rows). Concurrent first use is safe: the key is published with an atomic
        link, and the loser reads the winner's key."""
        cached = getattr(self, "_handle_key", None)
        if cached is not None:
            return cached
        path = safe_child(self.home, "private", HANDLE_KEY_FILE)
        try:
            value = path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            private_mkdir(path.parent, self.home)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-key-")
            try:
                restrict_file(Path(tmp))
                with os.fdopen(fd, "w", encoding="ascii") as handle:
                    handle.write(secrets.token_hex(32))
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                Path(tmp).unlink(missing_ok=True)
            value = path.read_text(encoding="ascii").strip()
        if len(value) != 64:
            raise ReplyOpsError("HANDLE_KEY_INVALID", "The registry's private handle key is "
                                "damaged; restore it from backup.")
        self._handle_key = bytes.fromhex(value)
        return self._handle_key

    # ---- reads ---------------------------------------------------------------------------
    def get_import(self, import_id: str, account_id: str) -> dict[str, Any]:
        """Return an import owned by ``account_id``; a foreign or unknown ID looks the same."""
        row = self.conn.execute(
            "SELECT * FROM imports WHERE import_id = ? AND account_id = ?",
            (import_id, account_id)).fetchone()
        if row is None:
            raise ReplyOpsError("UNKNOWN_HANDLE", "No such dataset for this account.")
        item = dict(row)
        item["blocking_codes"] = json.loads(item["blocking_codes"])
        return item

    def snapshot_for_import(self, import_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM snapshots WHERE import_id = ?",
                                (import_id,)).fetchone()
        return dict(row) if row else None

    def declaration(self, import_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM declarations WHERE import_id = ?",
                                (import_id,)).fetchone()
        return dict(row) if row else None

    def read_private_records(self, item: dict[str, Any]) -> list[EmailMessage]:
        """Conversion-boundary read used by declaration and approval only."""
        data = self.private_records_path(item["account_id"], item["import_id"]).read_bytes()
        records = load_records(data)
        if (sha256_bytes(data) != item["store_digest"]
                or records_digest(records) != item["records_digest"]
                or any(r.with_digest().content_digest != r.content_digest for r in records)):
            raise ReplyOpsError("DIGEST_MISMATCH", "Stored records changed since import.")
        return records

    def snapshot_problem(self, row: dict[str, Any]) -> str | None:
        """``None`` if the snapshot files still match what was approved, else a reason code.

        Checks the messages digest and the manifest digest recorded at approval, and that the
        manifest's identity, grants, and approver agree with the registry row.
        """
        directory = self.snapshot_dir(row["account_id"], row["snapshot_id"])
        try:
            data = (directory / "messages.jsonl").read_bytes()
            manifest_bytes = (directory / "manifest.json").read_bytes()
        except OSError:
            return "SNAPSHOT_MISSING"
        if sha256_bytes(data) != row["snapshot_digest"]:
            return "SNAPSHOT_CONTENT_CHANGED"
        if not row.get("manifest_digest") or sha256_bytes(manifest_bytes) != row[
                "manifest_digest"]:
            return "SNAPSHOT_MANIFEST_CHANGED"
        try:
            manifest = json.loads(manifest_bytes)
        except ValueError:
            return "SNAPSHOT_MANIFEST_CHANGED"
        expected = {"snapshot_id": row["snapshot_id"], "account_id": row["account_id"],
                    "dataset_id": row["import_id"], "snapshot_digest": row["snapshot_digest"],
                    "records_digest": row["records_digest"],
                    "report_digest": row["report_digest"], "approved_by": row["approver"],
                    "grants": list(SNAPSHOT_GRANTS)}
        if any(manifest.get(k) != v for k, v in expected.items()):
            return "SNAPSHOT_MANIFEST_CHANGED"
        return None

    def load_snapshot(self, account_id: str, snapshot_id: str) -> Snapshot:
        """The only downstream read path: approved, synthetic, integrity-checked snapshots."""
        row = self.conn.execute(
            "SELECT s.*, i.input_class, i.stage FROM snapshots s"
            " JOIN imports i ON i.import_id = s.import_id"
            " WHERE s.snapshot_id = ? AND s.account_id = ?", (snapshot_id, account_id)).fetchone()
        if row is None:
            raise ReplyOpsError("UNKNOWN_HANDLE", "No such snapshot for this account.")
        if row["input_class"] != "synthetic" or row["stage"] != "approved":
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY", "Snapshot is not approved synthetic.")
        if self.simulated(row["approver"]) and not self.demo_runner:
            raise ReplyOpsError("SIMULATED_APPROVAL_UNTRUSTED",
                                "This snapshot was approved by a simulated demo operator; it is "
                                "usable only inside replyops demo.")
        problem = self.snapshot_problem(dict(row))
        if problem is not None:
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY",
                                "Snapshot content or manifest changed after approval.",
                                {"integrity": problem})
        data = (self.snapshot_dir(account_id, snapshot_id) / "messages.jsonl").read_bytes()
        if sha256_bytes(data) != row["snapshot_digest"]:  # re-read: still the approved bytes
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY",
                                "Snapshot content changed after approval.")
        return Snapshot(snapshot_id=snapshot_id, account_id=account_id,
                        import_id=row["import_id"], snapshot_digest=row["snapshot_digest"],
                        records=load_records(data))
