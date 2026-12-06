# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""ReplyOps phases 1-3: governed import, declaration, conversion, drafting and replay.

Every import is classified ``real`` unless its authorized importing operator explicitly
declares it synthetic. Real/default imports stay quarantined in a private local store and can
never be drafted in Phase 1. Declared-synthetic imports pass validation and an independent
operator approval before an immutable synthetic snapshot exists for downstream use.

Phase 2 drafts approved synthetic threads with a two-stage DSPy program and an offline fake LM
(``dspy_program``, the only module that imports DSPy, lazily), keeps every revision, binds
reviews to exact revision hashes, quarantines default-real corrections, and purges quarantined
real data on request.

Phase 3 converts quarantined real imports (and corrections) into separate synthetic datasets:
source-family splits before generation, allowlisted scenario specs, a template + Faker generator
(no LM), mandatory identifier/Presidio/copying/distinctiveness/split gates, a budget ledger, and
second-operator approval (``conversion``); and replays approved converted threads at their
cutoffs with hidden reference replies (``replay``). Faker and Presidio are imported lazily too.

Apart from those lazy imports the package is standard-library only. It makes no network calls
and never sends mail.
"""

__version__ = "0.1.0"
