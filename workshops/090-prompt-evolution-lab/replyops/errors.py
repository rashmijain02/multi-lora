# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Typed errors with stable reason codes; messages never echo private content."""

from __future__ import annotations

from typing import Any


class ReplyOpsError(Exception):
    """An expected refusal. ``code`` is stable; ``details`` holds non-sensitive metadata."""

    code = "REPLYOPS_ERROR"

    def __init__(self, code: str | None, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        if code:
            self.code = code
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": str(self), **self.details}


class PermissionDenied(ReplyOpsError):
    code = "PERMISSION_DENIED"


class ImportRejected(ReplyOpsError):
    """The whole import was rejected; ``details['problems']`` lists record/field/code only."""

    code = "IMPORT_REJECTED"
