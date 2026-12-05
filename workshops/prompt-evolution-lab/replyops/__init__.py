# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""ReplyOps phases 1-2: governed import, explicit declaration, and offline drafting/review.

Every import is classified ``real`` unless its authorized importing operator explicitly
declares it synthetic. Real/default imports stay quarantined in a private local store and can
never be drafted in Phase 1. Declared-synthetic imports pass validation and an independent
operator approval before an immutable synthetic snapshot exists for downstream use.

Phase 2 drafts approved synthetic threads with a two-stage DSPy program and an offline fake LM
(``dspy_program``, the only module that imports DSPy, lazily), keeps every revision, binds
reviews to exact revision hashes, quarantines default-real corrections, and purges quarantined
real data on request.

Apart from that lazy DSPy import the package is standard-library only. It makes no network
calls and never sends mail.
"""

__version__ = "0.1.0"
