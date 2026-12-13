# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""``replyops demo``: a scripted, single-user walkthrough of every ReplyOps gate.

Every approval in ReplyOps needs a second operator, and the operator is the OS login, so one
person cannot complete the flow alone. The demo runs the whole route in a throwaway home with a
*simulated* second operator:

* **Fresh demo home** under the git-ignored ``artifacts/demo/`` folder of this workshop (never
  the normal runtime home). An existing folder is used only if it is empty and inside
  ``artifacts/demo/``, or if it holds the marker file a previous demo run created (it is then
  reset). A demo home holds its own ``config/`` (one ``fictional_demo`` account, one locked
  account, the OS user and the simulated approver) pinned in its own registry.
* **Fixtures only**: the input bytes must be the repository fixtures pinned by
  :data:`FIXTURE_SHA256`; any other path or changed content is refused.
* **Two modes**: step 1 drafts the (fictional) real import in production mode, then shows the
  same data refused by the learning paths (replay, synthetic correction, learning cases).
* **Simulated approver**: :data:`SIMULATED_APPROVER` exists only in this module. The demo
  opens its registry with a :class:`~replyops.registry.DemoSession`, which writes a
  ``demo_registry`` row into the brand-new registry. Every action of a simulated principal is
  audited with ``simulated = 1``; snapshots, reviews and receipts it approves carry
  ``demo_simulated_approval: true``. Any other open of a demo registry (the normal CLI, Hermes)
  is read-only (list, status, show, history, gates, purge), refuses simulated principals, never
  reports a simulated approval as ``approval_valid``, and refuses to load its snapshots.

Nothing is sent, no network is used, and the LM is the offline fake LM.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import conversion, corrections, drafting, identity, replay, service
from .errors import ReplyOpsError
from .mapping import FieldMapping
from .paths import HOME_ENV, LAB_ROOT, restrict_dir
from .records import sha256_bytes
from .registry import DemoSession, Workspace

DEMO_ROOT = LAB_ROOT / "artifacts" / "demo"
FIXTURES = LAB_ROOT / "fixtures"
MARKER = ".replyops-demo.json"
MARKER_SCHEMA = "replyops.demo_home/1"
SIMULATED_APPROVER = "demo-approver (simulated)"
ACCOUNT, PROFILE = "ro-demo-owner", "ro-demo"
LOCKED_ACCOUNT, LOCKED_PROFILE = "ro-locked-owner", "ro-locked"
OWNER_ADDRESS = "owner@mailbox.replyops.test"
EXPORT, MAPPING = "demo-export.csv", "demo-mapping.json"
# The only inputs the demo accepts: original fictional fixtures, pinned by SHA-256.
FIXTURE_SHA256 = {
    EXPORT: "a3ad6a8e25a7bb133806dbc27ecffbfebe13cab8809dd6c6aa23c56a59a622c4",
    MAPPING: "abb5930d59abe27a62075e13c89184ffb440a9e0ba2cd0b64c8512117c15cb45",
}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
RULE = "-" * 78


class DemoError(ReplyOpsError):
    code = "DEMO_REFUSED"


# ---- inputs and homes ----------------------------------------------------------------------
def load_fixture(path: str | Path) -> bytes:
    """Bytes of an allowlisted fixture; anything else is refused."""
    resolved = Path(path).resolve()
    if resolved.parent != FIXTURES.resolve() or resolved.name not in FIXTURE_SHA256:
        raise DemoError("DEMO_INPUT_NOT_ALLOWED",
                        "The demo only reads the repository's fictional fixtures "
                        f"({', '.join(sorted(FIXTURE_SHA256))}).")
    data = resolved.read_bytes()
    if sha256_bytes(data) != FIXTURE_SHA256[resolved.name]:
        raise DemoError("DEMO_FIXTURE_CHANGED",
                        "The fixture's SHA-256 differs from the pinned value.")
    return data


def read_marker(home: Path) -> dict[str, Any] | None:
    """The marker a demo run wrote into ``home``, or ``None``."""
    try:
        marker = json.loads((home / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(marker, dict) or marker.get("schema") != MARKER_SCHEMA
            or not isinstance(marker.get("token"), str) or len(marker["token"]) != 32):
        return None
    return marker


def _registry_token(home: Path) -> tuple[bool, str | None]:
    """``(registry exists, its demo token)`` without creating anything."""
    db = home / "registry.db"
    if not db.is_file():
        return False, None
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT token FROM demo_registry WHERE id = 1").fetchone()
    except sqlite3.DatabaseError:
        row = None
    finally:
        conn.close()
    return True, row[0] if row else None


def is_demo_home(home: Path) -> bool:
    """A home created by ``replyops demo``: marker file and registry row agree."""
    marker = read_marker(home)
    exists, token = _registry_token(home)
    return marker is not None and exists and token == marker["token"]


def _inside(path: Path, root: Path) -> bool:
    root = root.resolve()
    return root in path.parents


def resolve_home(value: str | None, stamp: str) -> Path:
    """``None``: a new timestamped folder; a bare name: a folder under ``artifacts/demo``;
    anything else: that path (checked by :func:`prepare_home`)."""
    if value is None:
        return (DEMO_ROOT / f"run-{stamp}").resolve()
    if NAME.fullmatch(value) and value not in (".", ".."):
        return (DEMO_ROOT / value).resolve()
    return Path(value).expanduser().resolve()


def prepare_home(home: Path) -> None:
    """Refuse anything but a fresh demo home; reset a home an earlier demo run created."""
    normal = [(LAB_ROOT / "artifacts" / "replyops").resolve()]
    if os.environ.get(HOME_ENV):
        normal.append(Path(os.environ[HOME_ENV]).expanduser().resolve())
    for other in normal:
        if home == other or other in home.parents or home in other.parents:
            raise DemoError("DEMO_HOME_NOT_ALLOWED",
                            "The demo never uses (or contains) the normal ReplyOps home.")
    inside = _inside(home, DEMO_ROOT)
    if home.exists():
        if not home.is_dir():
            raise DemoError("DEMO_HOME_NOT_DEMO", "The demo home must be a folder.")
        if not any(home.iterdir()):
            if not inside:
                raise DemoError("DEMO_HOME_OUTSIDE",
                                "A new demo home must be inside artifacts/demo/.")
            return
        marker = read_marker(home)
        exists, token = _registry_token(home)
        if marker is None or (exists and token != marker["token"]):
            raise DemoError("DEMO_HOME_NOT_DEMO",
                            "That folder is not a demo home; the demo never reuses it.")
        shutil.rmtree(home)  # a home an earlier demo run created: start it fresh
        return
    if not inside:
        raise DemoError("DEMO_HOME_OUTSIDE", "A new demo home must be inside artifacts/demo/.")


def demo_config(owner: str) -> dict[str, Any]:
    """The demo's own authorization config (written into the demo home and pinned there)."""
    tools = ["pd_ro_dataset_status", "pd_ro_job_status"]
    return {
        "accounts": {
            "_comment": "Generated by replyops demo. Fictional fixtures only.",
            "version": "demo-1",
            "accounts": {
                ACCOUNT: {"enabled": True, "hermes_profile": PROFILE, "fictional_demo": True,
                          "owned_addresses": [OWNER_ADDRESS], "tools": tools},
                LOCKED_ACCOUNT: {"enabled": True, "hermes_profile": LOCKED_PROFILE,
                                 "owned_addresses": [OWNER_ADDRESS], "tools": tools},
            },
        },
        "operators": {
            "_comment": "Generated by replyops demo: you and a simulated approver that exists "
                        "only inside the demo runner.",
            "operators": {owner: [ACCOUNT, LOCKED_ACCOUNT], SIMULATED_APPROVER: [ACCOUNT]},
        },
    }


def create_home(home: Path, owner: str) -> tuple[Workspace, DemoSession]:
    home.mkdir(parents=True, exist_ok=True)
    restrict_dir(home)
    session = DemoSession(token=secrets.token_hex(16),
                          simulated_principals=(SIMULATED_APPROVER,))
    marker = {"schema": MARKER_SCHEMA, "token": session.token,
              "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
              "note": "Created by replyops demo. Fictional fixtures and a simulated approver; "
                      "outside the demo this home is read-only. Safe to delete."}
    (home / MARKER).write_text(json.dumps(marker, indent=2), encoding="utf-8")
    config = home / "config"
    config.mkdir(exist_ok=True)
    for name, document in demo_config(owner).items():
        (config / f"{name}.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
    return Workspace(home, config, demo=session), session


def config_for_home(home: Path) -> Path | None:
    """For the normal CLI: a demo home's own config (the home is read-only there)."""
    return home / "config" if read_marker(home) is not None else None


# ---- output ---------------------------------------------------------------------------------
def display(path: Path) -> str:
    """Repository-relative form of a path (never a drive, user or checkout folder)."""
    repo = LAB_ROOT.parents[1]
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return "<demo-home>"


def lab_relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(LAB_ROOT.resolve()).as_posix()
    except ValueError:
        return "<demo-home>"


class Narrator:
    def __init__(self, out: Callable[[str], None], step: bool, home_arg: str):
        self.out, self.step_mode, self.home_arg = out, step, home_arg
        self.count = 0

    def cmd(self, rest: str, profile: str = PROFILE) -> str:
        return f"uv run replyops --profile {profile} --home {self.home_arg} {rest}"

    def step(self, title: str, why: str, gate: str) -> None:
        if self.count and self.step_mode and sys.stdin is not None and sys.stdin.isatty():
            input("\n[Enter] for the next step ")
        self.count += 1
        self.out("")
        self.out(RULE)
        self.out(f"Step {self.count}: {title}")
        self.out(RULE)
        self.out(f"Why:  {why}")
        self.out(f"Gate: {gate}")

    def run(self, command: str, who: str = "you") -> None:
        self.out(f"  [{who}] $ {command}")

    def result(self, text: str) -> None:
        self.out(f"      -> {text}")

    def refused(self, exc: ReplyOpsError, expected: str) -> None:
        mark = "refused as expected" if exc.code == expected else f"UNEXPECTED (wanted {expected})"
        self.out(f"      -> {exc.code}: {mark}")
        if exc.code != expected:
            raise exc


def expect_refusal(n: Narrator, expected: str, call: Callable[[], Any]) -> None:
    try:
        call()
    except ReplyOpsError as exc:
        n.refused(exc, expected)
        return
    raise DemoError("DEMO_GATE_DID_NOT_HOLD", f"Expected {expected}, but the action succeeded.")


# ---- the walkthrough ------------------------------------------------------------------------
def run_demo(*, home_value: str | None = None, keep: bool = False, step: bool = False,
             export_path: str | Path | None = None, mapping_path: str | Path | None = None,
             out: Callable[[str], None] = print) -> dict[str, Any]:
    """Run the scripted walkthrough; returns the handles it created (for tests)."""
    from hermes_plugin.store import open_store

    export = load_fixture(export_path or FIXTURES / EXPORT)
    mapping = FieldMapping.from_dict(json.loads(load_fixture(mapping_path or FIXTURES / MAPPING)))
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    home = resolve_home(home_value, stamp)
    prepare_home(home)
    owner = identity.os_principal()  # you: the OS login, exactly as in the normal CLI
    approver = SIMULATED_APPROVER  # exists only here, inside this call
    ws, _ = create_home(home, owner)
    store = open_store(home / "state" / f"{PROFILE}.db")
    n = Narrator(out, step, lab_relative(home))
    handles: dict[str, Any] = {"home": home}
    try:
        _walkthrough(n, ws, store, owner, approver, export, mapping, handles)
        _follow_up(n, home, keep, handles)
    finally:
        store.conn.close()
        ws.close()
        if not keep:
            shutil.rmtree(home, ignore_errors=True)
    return handles


def _walkthrough(n: Narrator, ws: Workspace, store: Any, owner: str, approver: str,
                 export: bytes, mapping: FieldMapping, h: dict[str, Any]) -> None:
    out = n.out
    out("ReplyOps demo: one person, a simulated second operator, fictional fixtures only.")
    out(f"Demo home: {display(h['home'])} (fresh, git-ignored; its own config and registry)")
    out(f"You act as your OS login. '{approver}' is simulated by this runner only: every")
    out("action it takes is audited simulated=1 and marked demo_simulated_approval.")
    out("Commands below run from workshops/090-prompt-evolution-lab. They are the equivalents for")
    out("reference: on a demo home the normal CLI only allows list, status, show, history,")
    out("gates and purge. Nothing is sent; the LM is the offline fake LM.")

    # a. import -> real, quarantined: production drafting allowed, learning paths refused
    n.step("Import the fictional export without a declaration",
           "Input is real unless its importer explicitly declares it synthetic. Production "
           "drafting may use real mail; every learning path stays synthetic-only.",
           "default-real classification; production mode vs learning paths "
           "(REAL_INPUT_QUARANTINED, REAL_DRAFT_CORRECTION)")
    n.run(n.cmd(f"import fixtures/{EXPORT} --mapping fixtures/{MAPPING}"))
    imp = service.import_file(ws, principal=owner, account_id=ACCOUNT, data=export,
                              mapping=mapping)
    h["import"], h["file_digest"] = imp["dataset_id"], imp["file_digest"]
    n.result(f"{imp['dataset_id']}: input_class={imp['input_class']} "
             f"class_source={imp['class_source']} stage={imp['stage']} "
             f"records={imp['record_count']} blocking={','.join(imp['blocking_codes'])}")
    out("  Draft a reply from it (production mode; the draft stays unsent for your review):")
    n.run(n.cmd(f"draft {imp['dataset_id']} --thread <demo-001@mailbox.replyops.test>"))
    real = drafting.draft_reply(ws, store, principal=owner, account_id=ACCOUNT,
                                dataset_id=imp["dataset_id"],
                                thread_id="<demo-001@mailbox.replyops.test>")
    h["real_job"] = real["job_id"]
    n.result(f"{real['job_id']}: status={real['status']} input_class={real['input_class']} "
             f"mode={real['mode']} (fake LM, network="
             f"{str(real['draft']['writer'].get('network')).lower()}; body not shown here)")
    out("  The same real data on the learning path:")
    n.run(n.cmd(f"replay {imp['dataset_id']}"))
    expect_refusal(n, "REAL_INPUT_QUARANTINED", lambda: replay.replay(
        ws, principal=owner, account_id=ACCOUNT, dataset_id=imp["dataset_id"]))
    n.run(n.cmd(f"correct {real['job_id']} --draft-hash <hash> --text-file <file> "
                "--reason-code tone --declare synthetic --confirm-digest <sha256> "
                "--provenance fixtures/demo-provenance.json"))
    note = b"Use a shorter greeting."
    expect_refusal(n, "REAL_DRAFT_CORRECTION", lambda: corrections.submit_correction(
        ws, store, principal=owner, account_id=ACCOUNT, job_id=real["job_id"],
        draft_hash=real["draft"]["artifact_hash"], data=note, reason_code="tone",
        declare="synthetic", confirm_digest=sha256_bytes(note)))
    cases = conversion.learning_cases(ws, ACCOUNT)
    n.result(f"learning_cases for the account: {len(cases)} (real imports and production "
             "drafts are never learning material)")

    # b. try to break it
    n.step("Try to break it",
           "Renaming a file, a second operator's word, or an unlocked account cannot make "
           "real input pass as synthetic learning material.",
           "classification ignores names; only the importer declares; conversion lock")
    out("  1) Same bytes saved as synthetic.csv (the file name is never read):")
    n.run("Copy-Item fixtures/demo-export.csv synthetic.csv; "
          + n.cmd("import synthetic.csv --mapping fixtures/demo-mapping.json"))
    again = service.import_file(ws, principal=owner, account_id=ACCOUNT, data=export,
                                mapping=mapping)
    n.result(f"{again['dataset_id']} (same dataset, created={str(again['created']).lower()}): "
             f"input_class={again['input_class']} stage={again['stage']}")
    out("  2) The second operator declares your import synthetic:")
    n.run(n.cmd(f"declare {imp['dataset_id']} --class synthetic --confirm-digest "
                "<file_digest>"), who=approver)
    expect_refusal(n, "DECLARATION_NOT_BY_IMPORTER", lambda: service.declare_import(
        ws, principal=approver, account_id=ACCOUNT, import_id=imp["dataset_id"],
        declared_class="synthetic", confirm_digest=imp["file_digest"]))
    out("  3) The second operator approves the real import directly:")
    n.run(n.cmd(f"approve {imp['dataset_id']} --confirm-digest <records_digest>"),
          who=approver)
    expect_refusal(n, "REAL_INPUT_QUARANTINED", lambda: service.approve_import(
        ws, principal=approver, account_id=ACCOUNT, import_id=imp["dataset_id"],
        confirm_digest=imp["records_digest"]))
    out(f"  4) Convert real input on an account not marked fictional_demo ({LOCKED_ACCOUNT}):")
    locked = service.import_file(ws, principal=owner, account_id=LOCKED_ACCOUNT, data=export,
                                 mapping=mapping)
    n.run(n.cmd(f"split {locked['dataset_id']}", profile=LOCKED_PROFILE))
    expect_refusal(n, "REAL_CONVERSION_LOCKED", lambda: conversion.assign_split(
        ws, principal=owner, account_id=LOCKED_ACCOUNT, import_id=locked["dataset_id"]))

    # c. split -> convert -> gates -> approval
    n.step("Split, convert and gate the development scope",
           "Real input becomes usable only as a separate, generated synthetic dataset.",
           "family split before generation; template + Faker; every gate on every attempt")
    n.run(n.cmd(f"split {imp['dataset_id']}"))
    split = conversion.assign_split(ws, principal=owner, account_id=ACCOUNT,
                                    import_id=imp["dataset_id"])
    counts = split["counts"]
    n.result(f"{split['family_count']} source families: train={counts['train']} "
             f"validation={counts['validation']} test={counts['test']} "
             f"quarantined={counts['quarantined']} (opaque fam-<hmac> handles, immutable)")
    n.run(n.cmd(f"convert {imp['dataset_id']} --scope development"))
    conv = conversion.convert(ws, principal=owner, account_id=ACCOUNT,
                              import_id=imp["dataset_id"], scope="development")
    h["conversion"], h["converted"] = conv["conversion_id"], conv["output_dataset_id"]
    fam = conv["families"]
    n.result(f"{conv['conversion_id']} -> {conv['output_dataset_id']}: status={conv['status']} "
             f"accepted={fam['accepted']}/{fam['in_scope']} complete="
             f"{str(conv['complete']).lower()} splits={conv['splits']}")
    out("  The sealed test family is not touched: it needs a separate sealed_test run by a")
    out("  different operator.")
    n.run(n.cmd(f"gates {conv['conversion_id']}"))
    status = conversion.conversion_status(ws, principal=owner, account_id=ACCOUNT,
                                          conversion_id=conv["conversion_id"])
    for gate, stats in status["gates"].items():
        codes = ",".join(f"{c}={k}" for c, k in sorted(stats["codes"].items())) or "none"
        n.result(f"gate {gate:<17} checked={stats['checked']} failed={stats['failed']} "
                 f"codes={codes}")
    budget = status["budget"]
    n.result(f"budget: attempts {budget['attempts_used']}/{budget['attempt_budget']}, "
             f"generator LM calls {budget['generator_lm_calls']}, ledger entries "
             f"{len(status['budget_ledger'])}")
    out("  Try to approve your own conversion:")
    n.run(n.cmd(f"approve-conversion {conv['conversion_id']} --confirm-digest "
                "<records_digest>"))
    expect_refusal(n, "SELF_APPROVAL", lambda: conversion.approve_conversion(
        ws, principal=owner, account_id=ACCOUNT, conversion_id=conv["conversion_id"],
        confirm_digest=conv["records_digest"]))
    n.run(n.cmd(f"approve-conversion {conv['conversion_id']} --confirm-digest "
                "<records_digest>"), who=approver)
    approved = conversion.approve_conversion(
        ws, principal=approver, account_id=ACCOUNT, conversion_id=conv["conversion_id"],
        confirm_digest=conv["records_digest"])
    snap = approved["snapshot"]
    n.result(f"every gate re-run, then snapshot {snap['snapshot_id']}: "
             f"{snap['message_count']} messages, {snap['thread_count']} threads, "
             f"integrity={snap['integrity']}, demo_simulated_approval="
             f"{str(approved.get('demo_simulated_approval', False)).lower()}")

    # d. draft -> revise -> review -> edit invalidates
    n.step("Draft, revise and review on the converted dataset",
           "Drafting reads only approved synthetic snapshots; an approval is bound to one "
           "exact revision.",
           "point-in-time context; hash-bound review (STALE_REVISION, approval_valid)")
    snapshot = ws.load_snapshot(ACCOUNT, snap["snapshot_id"])
    cases = [json.loads(x) for x in conversion.load_snapshot_extra(
        ws, snapshot, "cases.jsonl", "cases_digest").decode("utf-8").splitlines() if x]
    case = sorted(cases, key=lambda c: (c["split"] != "train", c["case_id"]))[0]
    thread, target = case["thread_id"], case["target_message_id"]
    n.run(n.cmd(f"draft {h['converted']} --thread {thread} --message {target}"))
    draft = drafting.draft_reply(ws, store, principal=owner, account_id=ACCOUNT,
                                 dataset_id=h["converted"], thread_id=thread,
                                 message_id=target)
    job = draft["job_id"]
    h["job"] = job
    r1 = draft["draft"]["artifact_hash"]
    body = store.latest_draft(job)["body"]
    n.result(f"{job}: status={draft['status']} revision 1 hash {r1[:16]}... "
             f"(fake LM, network={str(draft['draft']['writer'].get('network')).lower()})")
    out("      Fake-LM draft (fictional placeholder text):")
    for line in body.splitlines():
        out(f"      | {line}")
    n.run(n.cmd(f"revise {job} --expected-hash <rev1-hash> --body-file <file>"))
    rev2 = drafting.revise_draft(ws, store, principal=owner, account_id=ACCOUNT, job_id=job,
                                 expected_hash=r1, body=body + "\n\nBest regards from the demo.",
                                 reason="demo edit")
    r2 = rev2["draft"]["artifact_hash"]
    n.result(f"revision 2 hash {r2[:16]}... status={rev2['status']}")
    n.run(n.cmd(f"review {job} --draft-hash <rev2-hash> --decision approve"), who=approver)
    review = drafting.review_draft(ws, store, principal=approver, account_id=ACCOUNT,
                                   job_id=job, presented_hash=r2, decision="approve")
    n.result(f"status={review['job']['status']} approval_valid="
             f"{str(review['job']['approval_valid']).lower()} (bound to {r2[:16]}...) "
             f"demo_simulated_approval="
             f"{str(review.get('demo_simulated_approval', False)).lower()}")
    out("  Edit the approved draft:")
    n.run(n.cmd(f"revise {job} --expected-hash <rev2-hash> --body-file <file>"))
    rev3 = drafting.revise_draft(ws, store, principal=owner, account_id=ACCOUNT, job_id=job,
                                 expected_hash=r2, body=body + "\n\nEdited after approval.",
                                 reason="demo edit after approval")
    n.result(f"revision 3: status={rev3['status']} approval_valid="
             f"{str(rev3['approval_valid']).lower()} review.applies_to_latest="
             f"{str(rev3['review']['applies_to_latest']).lower()}")
    out("  Re-use the old approval for the old hash:")
    n.run(n.cmd(f"review {job} --draft-hash <rev2-hash> --decision approve"), who=approver)
    expect_refusal(n, "STALE_REVISION", lambda: drafting.review_draft(
        ws, store, principal=approver, account_id=ACCOUNT, job_id=job, presented_hash=r2,
        decision="approve"))

    # e. replay
    n.step("Point-in-time replay of the approved converted dataset",
           "Each case is drafted from the context before its cutoff; hidden reference replies "
           "are read only afterwards.",
           "cutoff + hindsight-leak check (HINDSIGHT_LEAK); sealed test needs --sealed-evaluation")
    n.run(n.cmd(f"replay {h['converted']}"))
    report = replay.replay(ws, principal=owner, account_id=ACCOUNT, dataset_id=h["converted"])
    h["replay"] = report["replay_id"]
    c = report["counts"]
    n.result(f"{report['replay_id']}: mode={report['mode']} splits={','.join(report['splits'])} "
             f"cases={c['cases']} families={c['families']}")
    n.result(f"leakage_free={str(report['leakage_free']).lower()} hidden_text_in_prompt="
             f"{c['hidden_text_in_prompt']} excluded_after_cutoff={c['excluded_after_cutoff']} "
             f"sealed_test_exposure={str(report['sealed_test_exposure']).lower()}")
    n.result(f"mean reference token F1={report['metrics']['mean_reference_token_f1']} "
             f"prohibited_claims={report['metrics']['prohibited_claims']} (fake LM: a pipeline "
             "check, not draft quality)")
    simulated = ws.conn.execute(
        "SELECT COUNT(*) FROM audit WHERE simulated = 1").fetchone()[0]
    h["simulated_audit"] = simulated
    out(f"  Audit: {simulated} entries by the simulated approver, each recorded simulated=1.")


def _follow_up(n: Narrator, home: Path, keep: bool, h: dict[str, Any]) -> None:
    out = n.out
    n.step("Explore it yourself",
           "The demo home stays read-only for the normal CLI: you can inspect it and purge, "
           "but not import, approve, draft or trust its simulated approvals.",
           "DEMO_HOME_READ_ONLY, SIMULATED_PRINCIPAL, SIMULATED_APPROVAL_UNTRUSTED")
    if keep:
        out(f"Demo home kept: {display(home)}")
    else:
        out(f"Demo home removed: {display(home)}. Re-run with --keep to explore it; then:")
    out("From workshops/090-prompt-evolution-lab:")
    for command in (n.cmd("list"), n.cmd(f"status {h['converted']}"),
                    n.cmd(f"gates {h['conversion']}"), n.cmd(f"history {h['job']}"),
                    n.cmd(f"show {h['job']}"),
                    n.cmd(f"purge {h['import']} --confirm-digest {h['file_digest']}")):
        out(f"  {command}")
    out("The purge deletes the real import and cascades to its split, conversion, converted")
    out("snapshot and replay report, and blanks the production draft of the real import;")
    out("history then shows snapshot_integrity SNAPSHOT_MISSING.")
    out("Outside the demo approval_valid is always false for the simulated approval.")
    out(f"Delete the demo home: Remove-Item -Recurse -Force {n.home_arg}   (POSIX: rm -rf)")


def main(argv: list[str] | None = None, out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(
        prog="replyops demo",
        description="Scripted single-user walkthrough with a simulated second operator, in a "
                    "fresh demo home under artifacts/demo/ (fictional fixtures only).")
    parser.add_argument("--home", help="Demo home: a name under artifacts/demo/ (default: "
                        "run-<timestamp>) or an earlier demo home to reset")
    parser.add_argument("--keep", action="store_true",
                        help="Keep the demo home afterwards to explore it (default: delete)")
    parser.add_argument("--step", action="store_true",
                        help="Pause for Enter between steps (interactive terminals only)")
    parser.add_argument("--export", help=f"Input export (only fixtures/{EXPORT} is accepted)")
    parser.add_argument("--mapping", help=f"Field mapping (only fixtures/{MAPPING} is accepted)")
    args = parser.parse_args(argv)
    try:
        run_demo(home_value=args.home, keep=args.keep, step=args.step,
                 export_path=args.export, mapping_path=args.mapping, out=out)
    except ReplyOpsError as exc:
        out(json.dumps({"ok": False, "error": exc.code, "message": str(exc)}, indent=2))
        return 2
    return 0
