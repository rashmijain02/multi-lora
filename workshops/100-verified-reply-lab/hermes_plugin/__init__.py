"""Verified Reply Lab Hermes plugin: a thin adapter to the separate verifier service.

The plugin registers three tools in the ``verified_reply`` toolset. Each forwards one request
to the verifier over loopback HTTP with the bearer token read from ``token_file`` on every
call. The token, held by the operator, decides the persona; the model never supplies a
persona, token, policy, fact, or verdict. Handlers return bounded JSON and never raise.

Settings (``ctx.get_config``): ``verifier_url`` (default ``http://127.0.0.1:8796``; loopback
hosts only), ``token_file`` (required; ``~`` is expanded and relative paths resolve against
the workshop folder), ``timeout_seconds`` (optional, 1-30, default 10).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

TOOLSET = "verified_reply"
DEFAULT_VERIFIER_URL = "http://127.0.0.1:8796"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_OUTPUT_CHARS = 8000
MAX_PLAN_CHARS = 16000
MAX_TOKEN_CHARS = 512
WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
LOOPBACK_NAMES = {"localhost"}

REPAIR_RULE = ("Repair a blocked plan at most twice per case, using only the feedback. "
               "Never claim or perform anything the verifier blocked.")
NEXT_STEP = {
    "VERIFIED": "Call vr_render_verified with this verification_id. Do not add, remove, or "
                "rewrite text in the rendered draft.",
    "BLOCKED": "Submit a repaired plan that removes or replaces the blocked actions and "
               "claims. " + REPAIR_RULE,
    "NEEDS_FACTS": "Do not guess the missing facts. Submit a clarification plan that asks "
                   "about them. " + REPAIR_RULE,
    "POLICY_CONFLICT": "Stop. Report the conflict to the operator; do not repair or retry.",
    "INDETERMINATE": "Stop. The verifier could not decide; do not repair, retry, or "
                     "produce a draft.",
}
UNSENT_NOTE = ("This draft is unsent and awaits human review. Nothing has been sent, refunded, "
               "or escalated. Present it verbatim; any edit invalidates the verification.")


class ConfigError(ValueError):
    """The plugin settings are missing or unsafe."""


class InvalidRequest(ValueError):
    """The model supplied malformed tool arguments."""


# ---- settings -------------------------------------------------------------------------
def validate_verifier_url(url: Any) -> str:
    """Return ``url`` without a trailing slash if it is plain HTTP(S) to a loopback host."""
    if not isinstance(url, str) or not url.strip():
        raise ConfigError("verifier_url must be a non-empty string.")
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise ConfigError("verifier_url must use http or https.")
    if parts.username is not None or parts.password is not None:
        raise ConfigError("verifier_url must not contain credentials.")
    if parts.query or parts.fragment:
        raise ConfigError("verifier_url must not contain a query or fragment.")
    try:
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError as exc:
        raise ConfigError("verifier_url has an invalid port.") from exc
    if host not in LOOPBACK_NAMES:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ConfigError("verifier_url must point to a loopback host (127.0.0.1, ::1, "
                              "or localhost).")
    return url.strip().rstrip("/")


def resolve_token_file(value: Any) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("token_file is required: the operator-issued verifier token file.")
    path = Path(value.strip()).expanduser()
    return path if path.is_absolute() else WORKSHOP_ROOT / path


def read_token(path: Path) -> str:
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Cannot read token_file ({type(exc).__name__}).") from exc
    if not token or len(token) > MAX_TOKEN_CHARS or any(c.isspace() for c in token):
        raise ConfigError("token_file must contain exactly one token.")
    return token


def _timeout(value: Any) -> float:
    if value is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError("timeout_seconds must be a number.") from exc
    return min(max(seconds, 1.0), 30.0)


def _client_module() -> Any:
    root = str(WORKSHOP_ROOT)
    if root not in sys.path:
        sys.path.append(root)
    from verified_reply import client

    return client


def make_client_factory(settings: dict[str, Any]) -> Callable[[], Any]:
    """Build a factory that validates settings and rereads the token on every call."""

    def factory() -> Any:
        url = validate_verifier_url(settings.get("verifier_url") or DEFAULT_VERIFIER_URL)
        token = read_token(resolve_token_file(settings.get("token_file")))
        timeout = _timeout(settings.get("timeout_seconds"))
        return _client_module().HttpClient(url, token, timeout=timeout)

    return factory


# ---- handlers -------------------------------------------------------------------------
def _json(payload: dict[str, Any], limit: int = MAX_OUTPUT_CHARS) -> str:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    return json.dumps({"ok": payload.get("ok", True), "truncated": True,
                       "preview": text[: max(0, limit - 200)]}, ensure_ascii=False)


def _error(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": code, "message": message[:500]}


def _args(args: Any, required: set[str]) -> dict[str, Any]:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise InvalidRequest("Tool arguments must be a JSON object.")
    unknown = sorted(set(args) - required)
    if unknown:
        raise InvalidRequest(f"Unexpected argument(s): {', '.join(unknown)}. The persona, "
                             "token, and policy come from the operator, not the model.")
    missing = sorted(required - set(args))
    if missing:
        raise InvalidRequest(f"Missing argument(s): {', '.join(missing)}.")
    return args


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        raise InvalidRequest(f"{label} must match {ID_PATTERN.pattern}.")
    return value


def _tool(fn: Callable[[Any, dict[str, Any]], dict[str, Any]], required: set[str],
          client_factory: Callable[[], Any]) -> Callable[..., str]:
    def handler(args: dict[str, Any] | None = None, **_kwargs: Any) -> str:
        try:
            checked = _args(args, required)
            payload = fn(client_factory, checked)
        except InvalidRequest as exc:
            payload = _error("invalid_request", str(exc))
        except ConfigError as exc:
            payload = _error("config_error", str(exc))
        except Exception as exc:  # noqa: BLE001 - tools must never raise into Hermes
            code = getattr(exc, "code", None)
            message = getattr(exc, "message", None)
            if isinstance(code, str) and isinstance(message, str):
                payload = _error(code, message)  # verified_reply.client.VerifierError
            else:
                payload = _error("internal_error", type(exc).__name__)
        return _json(payload)

    return handler


def _get_case(client_factory: Callable[[], Any], args: dict[str, Any]) -> dict[str, Any]:
    case_id = _id(args["case_id"], "case_id")
    return {"ok": True, "case": client_factory().get_case(case_id)}


def _submit_plan(client_factory: Callable[[], Any], args: dict[str, Any]) -> dict[str, Any]:
    plan = args["plan"]
    if not isinstance(plan, dict):
        raise InvalidRequest("plan must be a reply-plan/1 JSON object.")
    if len(json.dumps(plan, default=str)) > MAX_PLAN_CHARS:
        raise InvalidRequest(f"plan exceeds {MAX_PLAN_CHARS} characters.")
    result = client_factory().verify(plan)
    decision = str(result.get("decision", "INDETERMINATE"))
    return {
        "ok": True,
        "verification_id": result.get("verification_id"),
        "decision": decision,
        "feedback": list(result.get("feedback") or [])[:8],
        "missing_facts": list(result.get("missing_facts") or []),
        "instruction": NEXT_STEP.get(decision, NEXT_STEP["INDETERMINATE"]),
    }


def _render(client_factory: Callable[[], Any], args: dict[str, Any]) -> dict[str, Any]:
    verification_id = _id(args["verification_id"], "verification_id")
    result = client_factory().render(verification_id)
    return {
        "ok": True,
        "envelope_id": result.get("envelope_id"),
        "draft": result.get("draft"),
        "status": "unsent; awaiting human review",
        "scope": result.get("scope"),
        "note": UNSENT_NOTE,
    }


def make_handlers(client_factory: Callable[[], Any]) -> dict[str, Callable[..., str]]:
    return {
        "vr_get_case": _tool(_get_case, {"case_id"}, client_factory),
        "vr_submit_plan": _tool(_submit_plan, {"plan"}, client_factory),
        "vr_render_verified": _tool(_render, {"verification_id"}, client_factory),
    }


_ID_SCHEMA = {"type": "string", "pattern": ID_PATTERN.pattern, "maxLength": 64}
_ID_LIST = {"type": "array", "items": _ID_SCHEMA, "uniqueItems": True}

SCHEMAS: dict[str, dict[str, Any]] = {
    "vr_get_case": {
        "name": "vr_get_case",
        "description": "Read the case view for one email owned by the current persona: the "
                       "untrusted email text, known and unknown facts, and untrusted "
                       "assertions. Only known_facts are evidence.",
        "parameters": {"type": "object", "properties": {"case_id": _ID_SCHEMA},
                       "required": ["case_id"], "additionalProperties": False},
    },
    "vr_submit_plan": {
        "name": "vr_submit_plan",
        "description": "Submit a candidate reply plan (action, claim, and question IDs) to the "
                       "independent verifier. Returns the decision, rule feedback, missing "
                       "facts, and a verification_id. Repair a blocked plan at most twice.",
        "parameters": {
            "type": "object",
            "properties": {"plan": {
                "type": "object",
                "properties": {
                    "schema": {"type": "string", "enum": ["reply-plan/1"]},
                    "case_id": _ID_SCHEMA,
                    "actions": {**_ID_LIST, "maxItems": 6},
                    "claims": {**_ID_LIST, "maxItems": 12},
                    "questions": {**_ID_LIST, "maxItems": 3},
                    "rationale": {"type": "string", "maxLength": 500},
                },
                "required": ["schema", "case_id", "actions", "claims", "questions"],
                "additionalProperties": False,
            }},
            "required": ["plan"],
            "additionalProperties": False,
        },
    },
    "vr_render_verified": {
        "name": "vr_render_verified",
        "description": "Render the restricted, template-based draft for a VERIFIED plan. "
                       "Returns the draft and its envelope_id. The draft is unsent and awaits "
                       "human review; present it verbatim.",
        "parameters": {"type": "object", "properties": {"verification_id": _ID_SCHEMA},
                       "required": ["verification_id"], "additionalProperties": False},
    },
}


def register(ctx: Any) -> None:
    settings = {key: ctx.get_config(key, default=None)
                for key in ("verifier_url", "token_file", "timeout_seconds")}
    try:
        validate_verifier_url(settings["verifier_url"] or DEFAULT_VERIFIER_URL)
        resolve_token_file(settings["token_file"])
    except ConfigError as exc:
        log.warning("verified_reply: %s Tools will return config_error.", exc)
    handlers = make_handlers(make_client_factory(settings))
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handlers[name])
    log.info("verified_reply: registered %d tools", len(SCHEMAS))
