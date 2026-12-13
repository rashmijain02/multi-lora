# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# Sourced (never executed) by the wrappers in this folder; prints nothing.
#
# * umask 0077 for Hermes: an operator's Hermes home is private (Hermes refuses group-writable
#   profile folders). ReplyOps' worker switches itself to umask 0007 for the set-group-ID
#   ReplyOps home (replyops.paths.shared_umask), so the other operators can use what it writes.
# * An operator account (anyone but root and the hermes service user) gets its own Hermes
#   home under its Linux home; Hermes keeps install state and secrets owner-only, so homes
#   are never shared between OS accounts. The ReplyOps registry and job ledger are shared.
# * The LiteLLM key comes from the compose secret (from the operator's shell environment at
#   `docker compose up`), exported into this process only and only when present.
umask 0077
case "$(id -un)" in
    root|hermes) ;;
    *) HERMES_HOME="$HOME/.hermes"; export HERMES_HOME ;;
esac
if [ -z "${LITELLM_MASTER_KEY:-}" ] && [ -s /run/secrets/litellm_master_key ]; then
    LITELLM_MASTER_KEY="$(cat /run/secrets/litellm_master_key)"
    export LITELLM_MASTER_KEY
fi
