# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Operator-only ReplyOps commands (never model-callable).

Inside Hermes (PersonaDesk plugin setting ``replyops: true``) these run as
``hermes -p <profile> replyops <command>``; the account comes from the active profile and the
operator is the local OS account listed in ``config/operators.json``. The standalone console
script ``replyops --profile <profile> <command>`` runs the same handlers for tests and labs.

Commands: ``digest``, ``import``, ``declare``, ``approve``, ``list``, ``status``,
``fake-draft``, ``show``, ``review``. Nothing here sends mail or calls a model.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import drafter, service
from .accounts import require_id
from .errors import ReplyOpsError
from .mapping import load_mapping
from .paths import replyops_home
from .records import sha256_bytes
from .registry import Workspace


@dataclass
class CommandContext:
    profile: str | None
    principal: str
    workspace_factory: Callable[[], Workspace]
    store_factory: Callable[[], Any]
    out: Callable[[str], None] = print


def setup_parser(parser: argparse.ArgumentParser) -> None:
    subs = parser.add_subparsers(dest="ro_command")
    digest = subs.add_parser("digest", help="Print a file's SHA-256 (to confirm a declaration)")
    digest.add_argument("file")

    imp = subs.add_parser("import", help="Import CSV/JSON/JSONL; default classification: real")
    imp.add_argument("file")
    imp.add_argument("--mapping", required=True, help="Field mapping manifest (JSON)")
    imp.add_argument("--declare", help="Explicit declaration: real or synthetic")
    imp.add_argument("--confirm-digest", help="SHA-256 of the file, required with --declare")
    imp.add_argument("--provenance", help="Provenance manifest (JSON), required for synthetic")

    dec = subs.add_parser("declare", help="Declare an undeclared import real or synthetic")
    dec.add_argument("dataset")
    dec.add_argument("--class", dest="declared_class", required=True)
    dec.add_argument("--confirm-digest", required=True)
    dec.add_argument("--provenance")

    app = subs.add_parser("approve", help="Approve a validated synthetic import (not your own)")
    app.add_argument("dataset")
    app.add_argument("--confirm-digest", required=True, help="The import's records_digest")

    subs.add_parser("list", help="List this account's datasets (metadata only)")
    status = subs.add_parser("status", help="Show one dataset (metadata only)")
    status.add_argument("dataset")

    fake = subs.add_parser("fake-draft", help="Offline fake draft for an approved synthetic thread")
    fake.add_argument("dataset")
    fake.add_argument("--thread", required=True)

    show = subs.add_parser("show", help="Show a ReplyOps job's draft for operator review")
    show.add_argument("job")

    review = subs.add_parser("review", help="Approve or reject the exact draft revision")
    review.add_argument("job")
    review.add_argument("--draft-hash", required=True)
    review.add_argument("--decision", choices=["approve", "reject"], required=True)
    review.add_argument("--reason")


def _emit(cc: CommandContext, payload: Any) -> None:
    cc.out(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _json_file(path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Provenance is not valid JSON (line {exc.lineno}).") from None
    return value


def dispatch(cc: CommandContext, args: argparse.Namespace) -> int:
    try:
        return _dispatch(cc, args)
    except ReplyOpsError as exc:
        _emit(cc, exc.as_dict())
        return 2
    except (ValueError, KeyError, OSError) as exc:
        _emit(cc, {"ok": False, "error": type(exc).__name__, "message": str(exc)})
        return 2


def _dispatch(cc: CommandContext, args: argparse.Namespace) -> int:
    command = getattr(args, "ro_command", None)
    if command is None:
        cc.out("Usage: replyops {digest,import,declare,approve,list,status,fake-draft,show,"
               "review} ...")
        return 1
    ws = cc.workspace_factory()
    try:
        account = ws.accounts.for_profile(cc.profile)
        account_id = account.account_id
        if command == "digest":
            _emit(cc, {"ok": True, "sha256": sha256_bytes(Path(args.file).read_bytes())})
            return 0
        if command == "import":
            result = service.import_file(
                ws, principal=cc.principal, account_id=account_id,
                data=Path(args.file).read_bytes(), mapping=load_mapping(Path(args.mapping)),
                declare=args.declare, confirm_digest=args.confirm_digest,
                provenance=_json_file(args.provenance))
        elif command == "declare":
            result = service.declare_import(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                declared_class=args.declared_class, confirm_digest=args.confirm_digest,
                provenance=_json_file(args.provenance))
        elif command == "approve":
            result = service.approve_import(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                confirm_digest=args.confirm_digest)
        elif command == "list":
            result = service.list_datasets(ws, principal=cc.principal, account_id=account_id)
        elif command == "status":
            ws.authorize(cc.principal, account_id, "status", args.dataset)
            result = service.dataset_view(ws, ws.get_import(args.dataset, account_id))
        else:
            ws.authorize(cc.principal, account_id, command, getattr(args, "job", None))
            store = cc.store_factory()
            if command == "fake-draft":
                result = drafter.draft_thread(
                    ws, store, principal=cc.principal, account_id=account_id,
                    dataset_id=args.dataset, thread_id=args.thread)
            elif command == "show":
                job = drafter.owned_job(store, args.job, account_id)
                draft = store.latest_draft(job["job_id"])
                result = {"job": drafter.job_receipt(store, job),
                          "draft": None if draft is None else {
                              k: draft[k] for k in ("draft_id", "revision", "body", "evidence",
                                                    "uncertainties", "blocked_actions",
                                                    "writer", "artifact_hash")}}
            elif command == "review":
                drafter.owned_job(store, args.job, account_id)
                review = store.record_review(
                    job_id=args.job, reviewer=cc.principal, presented_hash=args.draft_hash,
                    decision=args.decision, edited_text=None, reason=args.reason,
                    learning_consent=False)
                ws.audit(cc.principal, account_id, "review", args.job, args.decision)
                result = {"ok": True, "review_id": review["review_id"],
                          "job": drafter.job_receipt(store, store.get_job(args.job)),
                          "note": "Reviewed as an unsent sandbox draft; nothing was sent."}
            else:
                raise ValueError(f"Unknown command {command}")
        _emit(cc, result)
        return 0
    finally:
        ws.close()


def main(argv: list[str] | None = None) -> int:
    """Standalone entry point (no Hermes): ``replyops --profile ro-demo import ...``."""
    parser = argparse.ArgumentParser(prog="replyops", description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True, help="Account profile (as in hermes -p)")
    parser.add_argument("--home", help="Runtime home (default: REPLYOPS_HOME or artifacts/)")
    parser.add_argument("--state-db", help="Job ledger SQLite (default: <home>/state/<profile>.db)")
    setup_parser(parser)
    args = parser.parse_args(argv)
    profile = require_id(args.profile, "profile")

    def workspace() -> Workspace:
        return Workspace.open(args.home)

    def store():
        from hermes_plugin.store import open_store  # PersonaDesk's ledger (path dependency)

        db = Path(args.state_db) if args.state_db else (
            replyops_home(args.home) / "state" / f"{profile}.db")
        return open_store(db)

    cc = CommandContext(profile=profile, principal=getpass.getuser(),
                        workspace_factory=workspace, store_factory=store)
    return dispatch(cc, args)


if __name__ == "__main__":
    sys.exit(main())
