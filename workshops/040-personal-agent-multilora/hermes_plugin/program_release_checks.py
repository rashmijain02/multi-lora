# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk. Licensed under the MIT license in
# workshops/090-prompt-evolution-lab/LICENSE; it does not relicense the rest of this workshop.
"""Extra release checks for the ``dspy_program`` component kind (ReplyOps Phase 4).

A DSPy program is released as its own component kind, never disguised as a skill. On top of
the generic checks in :mod:`hermes_plugin.releases` (immutable manifest, component and report
checksums, passing evaluation, approver is not the creator), promoting a release that
contains a ``dspy_program`` needs an **independent ReplyOps evaluation report**:

* schema ``replyops.evaluation_report/1`` with decision ``retain`` and ``passed: true``;
* the report's candidate program digest equals the component's ``program_digest``, and the
  component file's checksum is that digest;
* the report's evaluator is neither the candidate's creator (the optimizer operator) nor
  absent, and the approver is not the creator.

Nothing here is model-callable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .paths import safe_child

EVALUATION_SCHEMA = "replyops.evaluation_report/1"
PROGRAM_FIELDS = ("path", "program_id", "version", "program_digest")


def _error(message: str) -> Exception:
    from .releases import ReleaseError

    return ReleaseError(message)


def check_program_component(component: dict[str, Any]) -> None:
    """At candidate creation: required fields, and the file checksum is the program digest."""
    missing = [f for f in PROGRAM_FIELDS if not component.get(f)]
    if missing:
        raise _error(f"dspy_program component lacks {', '.join(missing)}.")
    if component["sha"] != "sha256:" + component["program_digest"]:
        raise _error("dspy_program file does not match its program digest.")


def check_program_evaluation(root: Path, manifest: dict[str, Any], approver: str) -> None:
    """At promotion: the bound report is an independent, retained ReplyOps evaluation of this
    exact program."""
    component = manifest["components"]["dspy_program"]
    check_program_component(component)
    path = safe_child(root, *Path(manifest["evaluation"]["report"]).parts)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise _error("The program evaluation report is unreadable.") from None
    if report.get("schema") != EVALUATION_SCHEMA:
        raise _error("A dspy_program release needs a ReplyOps evaluation report.")
    if report.get("decision") != "retain" or report.get("passed") is not True:
        raise _error("Evaluation did not pass; promotion refused.")
    if (report.get("candidate") or {}).get("program_digest") != component["program_digest"]:
        raise _error("The evaluation report is for a different program.")
    evaluator = report.get("evaluator")
    if not evaluator or evaluator == manifest["created_by"]:
        raise _error("The evaluation was not independent of the candidate's creator.")
    if approver == manifest["created_by"]:
        raise _error("The candidate's creator cannot approve its own release.")
