# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""ReplyOps Phase 1: governed file import, explicit input declaration, and fake drafting.

Every import is classified ``real`` unless its authorized importing operator explicitly
declares it synthetic. Real/default imports stay quarantined in a private local store and can
never be drafted in Phase 1. Declared-synthetic imports pass validation and an independent
operator approval before an immutable synthetic snapshot exists for downstream use.

The package is standard-library only, makes no network calls, and never sends mail.
"""

__version__ = "0.1.0"
