"""Rule-set versions: check records, approval, activation, and rollback (FR-041, FR-055).

Tables live on ``GateStore.conn``. Approved versions and activation events are append-only
(SQLite triggers refuse UPDATE and DELETE). Without any stored activation an owner's active rule
set is the committed ``fixtures/mailbox-mini/<owner>/rules.v1.json`` as version 1.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import analysis, rules

WORKSHOP = Path(__file__).resolve().parents[2]
MINI = WORKSHOP / "fixtures" / "mailbox-mini"
BASELINE_APPROVER = "workshop-fixture"

SCHEMA = """
CREATE TABLE IF NOT EXISTS intake_rule_checks (
    report_digest TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL,
    decision TEXT NOT NULL, proposal_digest TEXT, report_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intake_ruleset_versions (
    owner TEXT NOT NULL, version INTEGER NOT NULL, ruleset_json TEXT NOT NULL,
    proposal_digest TEXT NOT NULL, approved_by TEXT NOT NULL, approved_at TEXT NOT NULL,
    report_digest TEXT, PRIMARY KEY (owner, version));
CREATE TABLE IF NOT EXISTS intake_ruleset_activations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, version INTEGER NOT NULL,
    kind TEXT NOT NULL, actor TEXT NOT NULL, activated_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS intake_ruleset_versions_no_update
    BEFORE UPDATE ON intake_ruleset_versions
    BEGIN SELECT RAISE(ABORT, 'approved rule-set versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS intake_ruleset_versions_no_delete
    BEFORE DELETE ON intake_ruleset_versions
    BEGIN SELECT RAISE(ABORT, 'approved rule-set versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS intake_ruleset_activations_no_update
    BEFORE UPDATE ON intake_ruleset_activations
    BEGIN SELECT RAISE(ABORT, 'activation events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS intake_ruleset_activations_no_delete
    BEFORE DELETE ON intake_ruleset_activations
    BEGIN SELECT RAISE(ABORT, 'activation events are append-only'); END;
"""


class ApprovalRefused(Exception):
    """Approval or rollback was refused; the message names the reason and the repair."""


class MissingBaseline(LookupError):
    """The owner has no approved version and no mini fixture ``rules.v1.json``."""


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def baseline_path(owner: str) -> Path:
    return MINI / owner / "rules.v1.json"


def load_baseline(owner: str) -> dict:
    path = baseline_path(owner)
    if not path.is_file():
        raise MissingBaseline(f"no baseline rules for owner {owner!r} "
                              f"(expected fixtures/mailbox-mini/{owner}/rules.v1.json)")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.setdefault("version", 1)
    return raw


def proposal_rules(raw: Any) -> tuple[str, list[dict] | dict]:
    """Classify a submitted document: ``("ruleset", doc)`` or ``("rules", [rule, ...])``."""
    if isinstance(raw, list):
        return "rules", raw
    if not isinstance(raw, dict):
        raise rules.RuleError("the rules file must hold a JSON object or list")
    schema = raw.get("schema")
    if schema == "intake-ruleset/1":
        return "ruleset", raw
    if schema == "intake-rule/1":
        return "rules", [raw]
    if isinstance(raw.get("rules"), list):
        if not raw["rules"]:
            questions = raw.get("questions") or []
            hint = f"; the translator asked: {' '.join(questions)}" if questions else ""
            raise rules.RuleError("the proposal contains no rules" + hint)
        return "rules", raw["rules"]
    raise rules.RuleError("unrecognized rules file: expected intake-ruleset/1, intake-rule/1, "
                          "a translator proposal with 'rules', or a list of rules")


class RuleVersions:
    def __init__(self, store: Any):
        self.conn: sqlite3.Connection = store.conn if hasattr(store, "conn") else store
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # --- reading ------------------------------------------------------------------------------

    def _stored(self, owner: str, version: int) -> dict | None:
        row = self.conn.execute(
            "SELECT ruleset_json FROM intake_ruleset_versions WHERE owner=? AND version=?",
            (owner, version)).fetchone()
        return json.loads(row[0]) if row else None

    def active_version(self, owner: str) -> int:
        row = self.conn.execute(
            "SELECT version FROM intake_ruleset_activations WHERE owner=? "
            "ORDER BY seq DESC LIMIT 1", (owner,)).fetchone()
        return int(row[0]) if row else 1

    def active_raw(self, owner: str) -> dict:
        version = self.active_version(owner)
        raw = self._stored(owner, version)
        return raw if raw is not None else load_baseline(owner)

    def active(self, owner: str) -> Any:
        return rules.parse_ruleset(self.active_raw(owner))

    def next_version(self, owner: str) -> int:
        row = self.conn.execute(
            "SELECT MAX(version) FROM intake_ruleset_versions WHERE owner=?", (owner,)).fetchone()
        return max(int(row[0] or 1), self.active_version(owner)) + 1

    def history(self, owner: str) -> dict:
        versions = [
            {"version": v, "approved_by": by, "approved_at": at, "proposal_digest": d,
             "report_digest": r}
            for v, by, at, d, r in self.conn.execute(
                "SELECT version, approved_by, approved_at, proposal_digest, report_digest "
                "FROM intake_ruleset_versions WHERE owner=? ORDER BY version", (owner,))]
        if not versions:
            versions = [{"version": 1, "approved_by": BASELINE_APPROVER, "approved_at": None,
                         "proposal_digest": analysis.digest(load_baseline(owner)),
                         "report_digest": None}]
        activations = [
            {"seq": s, "version": v, "kind": k, "actor": a, "activated_at": t}
            for s, v, k, a, t in self.conn.execute(
                "SELECT seq, version, kind, actor, activated_at FROM intake_ruleset_activations "
                "WHERE owner=? ORDER BY seq", (owner,))]
        return {"owner": owner, "active_version": self.active_version(owner),
                "versions": versions, "activations": activations}

    # --- proposing and checking ---------------------------------------------------------------

    def merge(self, owner: str, raw: Any, *, base: dict | None = None,
              version: int | None = None) -> dict:
        kind, payload = proposal_rules(raw)
        base = copy.deepcopy(base if base is not None else self.active_raw(owner))
        if kind == "ruleset":
            merged = copy.deepcopy(payload)
        else:
            merged = base
            existing = merged.setdefault("rules", [])
            index = {r.get("rule_id"): i for i, r in enumerate(existing)}
            for rule in payload:
                if not isinstance(rule, dict):
                    raise rules.RuleError("each proposed rule must be a JSON object")
                if rule.get("rule_id") in index:
                    existing[index[rule["rule_id"]]] = copy.deepcopy(rule)
                else:
                    index[rule.get("rule_id")] = len(existing)
                    existing.append(copy.deepcopy(rule))
        merged["version"] = version if version is not None else self.next_version(owner)
        return merged

    def propose(self, owner: str, text: str, translator: str = "scripted") -> dict:
        from .translate import get_translator

        return get_translator(translator).propose(owner, text)

    def check(self, owner: str, raw: Any, *, mailbox: list, protections: Any,
              timeout_ms: int = analysis.DEFAULT_TIMEOUT_MS) -> dict:
        active = self.active(owner)
        base_version = self.active_version(owner)
        try:
            merged = self.merge(owner, raw)
            proposal, unsupported = analysis.parse_lenient(merged)
        except (rules.RuleError, KeyError, TypeError, ValueError) as exc:
            report = analysis.check(active, owner=owner, mailbox=[], active=active,
                                    protections=protections,
                                    errors=[f"proposal does not parse: {exc}"])
            merged = None
        else:
            report = analysis.check(proposal, owner=owner, mailbox=mailbox, active=active,
                                    protections=protections, timeout_ms=timeout_ms,
                                    unsupported=unsupported)
        report["proposal"] = raw
        report["base_version"] = base_version
        report["proposal_digest"] = analysis.digest(merged) if merged is not None else None
        self.record_check(report)
        return report

    def record_check(self, report: dict) -> str:
        key = analysis.digest(report)
        self.conn.execute(
            "INSERT OR IGNORE INTO intake_rule_checks VALUES (?, ?, ?, ?, ?, ?)",
            (key, report.get("owner"), _now(), report.get("decision"),
             report.get("proposal_digest"), _dump(report)))
        self.conn.commit()
        return key

    # --- approval and rollback ----------------------------------------------------------------

    def _ensure_baseline(self, owner: str) -> None:
        if self._stored(owner, 1) is not None:
            return
        if self.conn.execute("SELECT 1 FROM intake_ruleset_versions WHERE owner=?",
                             (owner,)).fetchone():
            return
        raw = load_baseline(owner)
        self.conn.execute(
            "INSERT INTO intake_ruleset_versions VALUES (?, 1, ?, ?, ?, ?, NULL)",
            (owner, _dump(raw), analysis.digest(raw), BASELINE_APPROVER, _now()))

    def approve(self, owner: str, report: dict, approved_by: str,
                rules_raw: Any | None = None) -> Any:
        if not approved_by or not str(approved_by).strip():
            raise ApprovalRefused("approval needs the approver's name (--as NAME)")
        if report.get("owner") != owner:
            raise ApprovalRefused(f"the report is for {report.get('owner')!r}, not {owner!r}")
        key = analysis.digest(report)
        if not self.conn.execute("SELECT 1 FROM intake_rule_checks WHERE report_digest=?",
                                 (key,)).fetchone():
            raise ApprovalRefused("this report was not produced by `vrl intake check` on this "
                                  "store, or it was edited; re-run the check")
        if report.get("decision") != "accept":
            raise ApprovalRefused("the check report rejects the proposal: "
                                  + "; ".join(report.get("reasons", [])))
        if report.get("base_version") != self.active_version(owner):
            raise ApprovalRefused(
                f"the active version changed since the check (checked against "
                f"{report.get('base_version')}, active {self.active_version(owner)}); re-run the "
                "check")
        if rules_raw is not None and analysis.digest(rules_raw) != analysis.digest(
                report.get("proposal")):
            raise ApprovalRefused("the submitted rules differ from the checked proposal")
        merged = self.merge(owner, report.get("proposal"),
                            version=report.get("proposed_version"))
        if analysis.digest(merged) != report.get("proposal_digest"):
            raise ApprovalRefused("the proposal digest does not match the checked rules; re-run "
                                  "the check")
        ruleset = rules.parse_ruleset(merged)
        version = int(merged["version"])
        if self._stored(owner, version) is not None:
            raise ApprovalRefused(f"version {version} already exists; re-run the check")
        now = _now()
        with self.conn:
            self._ensure_baseline(owner)
            self.conn.execute(
                "INSERT INTO intake_ruleset_versions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (owner, version, _dump(merged), report["proposal_digest"], approved_by, now, key))
            self.conn.execute(
                "INSERT INTO intake_ruleset_activations (owner, version, kind, actor, "
                "activated_at) VALUES (?, ?, 'approve', ?, ?)", (owner, version, approved_by, now))
        return ruleset

    def rollback(self, owner: str, to_version: int, actor: str = "owner") -> Any:
        with self.conn:
            if to_version == 1:
                self._ensure_baseline(owner)
            raw = self._stored(owner, to_version)
            if raw is None:
                raise ApprovalRefused(f"version {to_version} was never approved for {owner}; "
                                      "see the version history")
            self.conn.execute(
                "INSERT INTO intake_ruleset_activations (owner, version, kind, actor, "
                "activated_at) VALUES (?, ?, 'rollback', ?, ?)", (owner, to_version, actor, _now()))
        return rules.parse_ruleset(raw)


def _versions(store: Any | None) -> RuleVersions:
    if store is None:
        from .store import open_store

        store = open_store("mini")
    return RuleVersions(store)


def active(owner: str, store: Any | None = None) -> Any:
    """The active RuleSet for ``owner``; routing should always call this (FR-041)."""
    return _versions(store).active(owner)


def record_check(report: dict, store: Any | None = None) -> str:
    return _versions(store).record_check(report)


def approve(owner: str, report: dict, approved_by: str, store: Any | None = None) -> Any:
    return _versions(store).approve(owner, report, approved_by)


def rollback(owner: str, to_version: int, store: Any | None = None) -> Any:
    return _versions(store).rollback(owner, to_version)


def history(owner: str, store: Any | None = None) -> dict:
    return _versions(store).history(owner)
