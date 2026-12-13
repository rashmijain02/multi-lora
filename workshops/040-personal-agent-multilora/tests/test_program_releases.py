# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk. Licensed under the MIT license in
# workshops/090-prompt-evolution-lab/LICENSE; it does not relicense the rest of this workshop.
"""ReplyOps Phase 4 release extensions: the ``dspy_program`` component kind, revocation and the
release audit log. The legacy memory/skills/adapter tests in ``test_lifecycle.py`` are
unchanged."""

from __future__ import annotations

import hashlib
import json

import pytest

from hermes_plugin.releases import (
    ReleaseError,
    active_release,
    create_candidate,
    is_revoked,
    list_releases,
    promote,
    release_audit,
    revoke,
    rollback,
)

CLIENT = "ro-demo-owner"


def program_candidate(root, name, *, decision="retain", evaluator="bob", created_by="alice",
                      report_digest=None, schema="replyops.evaluation_report/1",
                      component_digest=None):
    base = root / "programs" / name
    base.mkdir(parents=True)
    data = json.dumps({"instructions": {"plan": "p", "write": f"w {name}"}}).encode()
    (base / "prog.json").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    report = {"schema": schema, "decision": decision, "passed": decision == "retain",
              "evaluator": evaluator,
              "candidate": {"program_digest": report_digest or digest}}
    (base / "eval.json").write_text(json.dumps(report), encoding="utf-8")
    return create_candidate(
        root, client_id=CLIENT, created_by=created_by,
        components={"dspy_program": {"path": f"programs/{name}/prog.json",
                                     "program_id": "replyops.plan_write",
                                     "version": f"2.1.0+{digest[:12]}",
                                     "program_digest": component_digest or digest}},
        evaluation_report=f"programs/{name}/eval.json",
        base={"program_id": "replyops.plan_write"}, policy_version="p1")


def memory_candidate(root, name):
    comp = root / "artifacts" / "candidates" / name
    comp.mkdir(parents=True)
    (comp / "memory.md").write_text(f"memory {name}", encoding="utf-8")
    (comp / "eval.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
    rel = f"artifacts/candidates/{name}"
    return create_candidate(
        root, client_id=CLIENT, created_by="alice",
        components={"memory": {"path": f"{rel}/memory.md", "version": name}},
        evaluation_report=f"{rel}/eval.json", base={"model": "m"}, policy_version="v1")


def test_dspy_program_is_an_explicit_component_kind(tmp_path):
    rel = program_candidate(tmp_path, "c1")
    component = rel["components"]["dspy_program"]
    assert component["sha"] == "sha256:" + component["program_digest"]
    with pytest.raises(ReleaseError, match="Unknown component kind"):
        create_candidate(tmp_path, client_id=CLIENT, created_by="alice",
                         components={"prompt": {"path": "programs/c1/prog.json"}},
                         evaluation_report="programs/c1/eval.json", base={},
                         policy_version="p")
    with pytest.raises(ReleaseError, match="does not match its program digest"):
        program_candidate(tmp_path, "c2", component_digest="0" * 64)


def test_program_promotion_needs_an_independent_retained_report(tmp_path):
    good = program_candidate(tmp_path, "c1")
    with pytest.raises(ReleaseError, match="own release"):
        promote(tmp_path, CLIENT, good["release_id"], "alice")
    for name, kwargs, message in (
            ("c2", {"decision": "reject"}, "did not pass"),
            ("c3", {"evaluator": "alice"}, "not independent"),
            ("c4", {"report_digest": "f" * 64}, "different program"),
            ("c5", {"schema": "other"}, "ReplyOps evaluation report")):
        bad = program_candidate(tmp_path, name, **kwargs)
        with pytest.raises(ReleaseError, match=message):
            promote(tmp_path, CLIENT, bad["release_id"], "bob")
    assert active_release(tmp_path, CLIENT) is None
    assert promote(tmp_path, CLIENT, good["release_id"], "bob")["release_id"] == good[
        "release_id"]


def test_program_rollback_restores_the_previous_program(tmp_path):
    first, second = program_candidate(tmp_path, "c1"), program_candidate(tmp_path, "c2")
    promote(tmp_path, CLIENT, first["release_id"], "bob")
    promote(tmp_path, CLIENT, second["release_id"], "bob")
    active = rollback(tmp_path, CLIENT, "carol")
    assert active["release_id"] == first["release_id"]
    assert active["components"]["dspy_program"]["path"] == "programs/c1/prog.json"
    with pytest.raises(ReleaseError, match="No previous release"):
        rollback(tmp_path, CLIENT, "carol")
    audit = release_audit(tmp_path, CLIENT)
    assert [(a["action"], a["approver"]) for a in audit] == [
        ("promote", "bob"), ("promote", "bob"), ("rollback", "carol")]
    assert audit[-1]["rolled_back"] == second["release_id"]


def test_revocation_is_never_undone_by_rollback_or_promotion(tmp_path):
    first, second, third = (program_candidate(tmp_path, n) for n in ("c1", "c2", "c3"))
    for rel in (first, second, third):
        promote(tmp_path, CLIENT, rel["release_id"], "bob")
    revoke(tmp_path, CLIENT, second["release_id"], "bob", "lineage purged")
    assert is_revoked(tmp_path, CLIENT, second["release_id"])
    # rollback from the third skips the revoked second
    assert rollback(tmp_path, CLIENT, "bob")["release_id"] == first["release_id"]
    with pytest.raises(ReleaseError, match="revoked"):
        promote(tmp_path, CLIENT, second["release_id"], "bob")
    # revoking the active release falls back to the previous one, then to none
    promote(tmp_path, CLIENT, third["release_id"], "bob")
    assert revoke(tmp_path, CLIENT, third["release_id"], "bob")["release_id"] == first[
        "release_id"]
    assert revoke(tmp_path, CLIENT, first["release_id"], "bob") is None
    assert active_release(tmp_path, CLIENT) is None
    assert sorted(list_releases(tmp_path, CLIENT)) == sorted(
        r["release_id"] for r in (first, second, third))
    assert [a["action"] for a in release_audit(tmp_path, CLIENT)].count("revoke") == 3


def test_revocation_applies_to_legacy_kinds_without_changing_them(tmp_path):
    first, second = memory_candidate(tmp_path, "m1"), memory_candidate(tmp_path, "m2")
    promote(tmp_path, CLIENT, first["release_id"], "bob")
    promote(tmp_path, CLIENT, second["release_id"], "bob")
    assert revoke(tmp_path, CLIENT, first["release_id"], "bob")["release_id"] == second[
        "release_id"]
    with pytest.raises(ReleaseError, match="No previous release"):
        rollback(tmp_path, CLIENT, "bob")  # the only earlier release was revoked
