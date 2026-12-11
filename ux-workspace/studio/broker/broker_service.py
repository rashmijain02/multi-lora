"""Studio model broker: the only path from agents to a model (contracts §9, §16; research R18).

Two listeners, one process:

* **admin** ``:8783`` on ``studio-internal``: per-caller inbound service tokens
  (``<secret_dir>/<caller>/inbound-token-<caller>``, see ``control/service_auth.py``); each caller
  may use only its scoped endpoints (403 otherwise, 401 for an unknown token)::

    GET  /v1/status                                  control   readiness {service, ready, code}
    GET  /v1/live/status                             control   upstream id, aliases, caps, usage
    POST /v1/live/authorizations                     control   grant (Idempotency-Key)
    GET  /v1/live/authorizations/<lau>               control, projects, runner
    POST /v1/live/authorizations/<lau>/revoke        control   immediate; cuts in-flight calls
    POST /v1/live/authorizations/<lau>/tokens        projects (opencode, prp-*), runner (hermes,
                                                     run-*)   per-use token, returned once
    GET  /v1/live/agents/<agent>                     control; projects: opencode; runner: hermes
    GET  /v1/live/uses/<use_id>                      control; projects: prp-*; runner: run-*
    POST /v1/live/uses/<use_id>/end                  projects: prp-*; runner: run-*  (cuts too)

* **model** ``:4100`` on ``model-net`` (agents): ``POST /v1/chat/completions`` and ``GET
  /v1/models`` (the authorized alias only, answered locally) with ``Authorization: Bearer
  <per-use token>``. Anything else is 404/405.

**Upstreams are fixed in this file** (owner decision 2026-12-06); ``broker.json`` selects the
active one and maps aliases to (upstream, model); the browser never chooses either:

=================  ==================================  ======================  ===============
id                 base URL                            key source (ro mount)   health path
=================  ==================================  ======================  ===============
``owner-litellm``  ``http://host.docker.internal:4000`` env file, master-key line ``/health/liveliness``
``lab-vllm``       ``http://10.0.0.25:8000``            key file (one line)     ``/health``
=================  ==================================  ======================  ===============

``owner-litellm`` is for the owner's manual testing only: with ``STUDIO_BROKER_AUTOMATION=1``
(acceptance/automation) the broker refuses it before reading its key or contacting it. Only the
active upstream's key is read, once, at startup, and held in memory (``Secret``); it is never
logged, stored, or returned. Forwarded per upstream: ``POST /v1/chat/completions``, ``GET
/v1/models``, ``GET <health path>`` — every LiteLLM admin route is unreachable.

Per call: the token must map to an active authorization; ``model`` must equal its alias, which
must still be allowlisted on the authorization's upstream; caps (requests, tokens, concurrent)
-> 429; body <= 1 MiB. The body is rebuilt from an allowlist of OpenAI chat fields (so
``api_base``, ``base_url``, ``api_key``, ``extra_headers``, ``user_config``, ``metadata``,
``mock_response``, ... never reach the upstream), ``model`` is mapped to the upstream model,
``max_tokens`` is clamped, and streams ask for usage. The agent's headers are never forwarded;
``Authorization`` is the upstream key. Per-alias ``system_into_user`` (models behind the owner's
proxy ignore the system message, verified by the owner 2026-12-06) moves system content to the
start of the first user message; every call record says whether it was applied and which
upstream served it. Responses are redacted of the key; upstream headers are dropped; upstream
errors become ``502 provider_error``. Logs and ledger hold metadata only.

Configuration (environment; no upstream URL or key path is configurable)::

    STUDIO_BROKER_STATE_DB       broker-state/broker.sqlite3
    STUDIO_BROKER_SECRET_DIR     own inbound tokens (broker-secret)
    STUDIO_BROKER_POLICY         broker.json (Compose secret, read-only)
    STUDIO_BROKER_AUTOMATION     "1" refuses owner-litellm
    STUDIO_BROKER_ADMIN_HOST/_PORT, STUDIO_BROKER_MODEL_HOST/_PORT   (0.0.0.0:8783, 0.0.0.0:4100)
    STUDIO_BROKER_UPSTREAM_TIMEOUT   seconds per socket operation (300)
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import queue
import re
import socket
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "control"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import authorizations as AZ
import service_auth as SA

MAX_BODY_BYTES = 1024 * 1024
MAX_ADMIN_BODY = 16 * 1024
MAX_UPSTREAM_BODY = 16 * 1024 * 1024
KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
USE_RE = re.compile(r"^(?:run|prp)-[0-9a-f]{12}$")
ALIAS_RE = AZ.ALIAS_RE
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
KEY_SHAPED = re.compile(r"(?i)^(?:sk|pk|rk)-[A-Za-z0-9_-]{4,}$")
LITELLM_KEY_VAR = "LITELLM_MASTER" + "_KEY"
AUTOMATION_REFUSED = "owner-litellm"
CALLER_AGENT = {"runner": "hermes", "projects": "opencode"}
CALLER_USE_PREFIX = {"runner": "run-", "projects": "prp-"}

# OpenAI chat-completions fields the broker forwards; everything else is dropped.
FORWARD_FIELDS = frozenset({
    "model", "messages", "stream", "stream_options", "temperature", "top_p", "max_tokens",
    "max_completion_tokens", "stop", "presence_penalty", "frequency_penalty", "logit_bias",
    "tools", "tool_choice", "parallel_tool_calls", "response_format", "seed",
    "reasoning_effort", "logprobs", "top_logprobs",
})


# ---- upstreams, policy, keys -----------------------------------------------------------------

@dataclass(frozen=True)
class Upstream:
    id: str
    base_url: str
    health_path: str
    key_kind: str            # "env_file" (LITELLM master-key line) | "key_file" (one line)
    key_path: Path

    def allowed(self) -> frozenset[tuple[str, str]]:
        return frozenset({("POST", "/v1/chat/completions"), ("GET", "/v1/models"),
                          ("GET", self.health_path)})


UPSTREAMS: dict[str, Upstream] = {
    "owner-litellm": Upstream("owner-litellm", "http://host.docker.internal:4000",
                              "/health/liveliness", "env_file",
                              Path("/run/studio/litellm/owner.env")),
    "lab-vllm": Upstream("lab-vllm", "http://10.0.0.25:8000", "/health", "key_file",
                         Path("/run/studio/vllm/key")),
}
DEFAULT_SYSTEM_INTO_USER = {"owner-litellm": True, "lab-vllm": False}
CAP_LIMITS = {"requests": (1, 100_000), "tokens": (1, 100_000_000), "concurrent": (1, 16),
              "max_tokens_per_request": (1, 1_000_000),
              "authorization_ttl_minutes": (1, 1440), "use_token_ttl_minutes": (1, 1440)}
CAP_REQUIRED = ("requests", "tokens", "concurrent")
CAP_DEFAULTS = {"authorization_ttl_minutes": 240, "use_token_ttl_minutes": 60}


class Secret:
    """A key held in memory only; never shown by repr/str/format."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    @property
    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(<redacted>)"

    __str__ = __repr__

    def __format__(self, _spec: str) -> str:
        return "<redacted>"


@dataclass(frozen=True)
class Alias:
    name: str
    upstream: str
    model: str
    system_into_user: bool


@dataclass(frozen=True)
class Policy:
    active_upstream: str
    aliases: dict[str, Alias]
    caps: dict[str, int]

    def active_aliases(self) -> dict[str, Alias]:
        return {n: a for n, a in sorted(self.aliases.items())
                if a.upstream == self.active_upstream}


def _name(value: str) -> str:
    return "<redacted>" if KEY_SHAPED.match(value) else value


def validate_policy(data: Any, upstream_ids: tuple[str, ...] = tuple(UPSTREAMS)) -> list[str]:
    """Problems with a broker.json document (never quoting a value)."""
    if not isinstance(data, dict):
        return ["broker_json: must be an object"]
    problems = []
    for key in sorted(set(data) - {"schema", "active_upstream", "aliases", "caps"}):
        problems.append(f"{_name(str(key))}: unknown_field")
    if data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        problems.append("schema: must be 1")
    active = data.get("active_upstream")
    if active not in upstream_ids:
        problems.append(f"active_upstream: must be one of {', '.join(upstream_ids)}")
    aliases = data.get("aliases")
    if not isinstance(aliases, dict) or not aliases:
        problems.append("aliases: must be a non-empty object")
        aliases = {}
    for name, spec in aliases.items():
        where = f"aliases.{_name(str(name))}"
        if not isinstance(name, str) or not ALIAS_RE.match(name):
            problems.append("aliases: invalid alias name")
        if isinstance(name, str) and KEY_SHAPED.match(name):
            problems.append(f"{where}: key-shaped value refused")
        if not isinstance(spec, dict):
            problems.append(f"{where}: must be an object")
            continue
        for key in sorted(set(spec) - {"upstream", "model", "system_into_user"}):
            problems.append(f"{where}.{_name(str(key))}: unknown_field")
        if spec.get("upstream") not in upstream_ids:
            problems.append(f"{where}.upstream: unknown upstream")
        model = spec.get("model")
        if not isinstance(model, str) or not MODEL_RE.match(model):
            problems.append(f"{where}.model: invalid")
        elif KEY_SHAPED.match(model):
            problems.append(f"{where}.model: key-shaped value refused")
        if not isinstance(spec.get("system_into_user"), bool):
            problems.append(f"{where}.system_into_user: must be true or false")
    if aliases and active in upstream_ids and not any(
            isinstance(s, dict) and s.get("upstream") == active for s in aliases.values()):
        problems.append("aliases: none for the active upstream")
    caps = data.get("caps")
    if not isinstance(caps, dict):
        problems.append("caps: must be an object")
        caps = {}
    for key in sorted(set(caps) - set(CAP_LIMITS)):
        problems.append(f"caps.{_name(str(key))}: unknown_field")
    for key, (lo, hi) in CAP_LIMITS.items():
        if key not in caps:
            if key in CAP_REQUIRED:
                problems.append(f"caps.{key}: required")
            continue
        value = caps[key]
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            problems.append(f"caps.{key}: must be an integer {lo}..{hi}")
    return problems


def load_policy(path: Path, upstream_ids: tuple[str, ...] = tuple(UPSTREAMS),
                ) -> tuple[Policy | None, list[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, ["broker_json: missing"]
    except (OSError, UnicodeDecodeError):
        return None, ["broker_json: unreadable"]
    except ValueError:
        return None, ["broker_json: not valid JSON"]
    problems = validate_policy(data, upstream_ids)
    if problems:
        return None, problems
    aliases = {n: Alias(n, s["upstream"], s["model"], s["system_into_user"])
               for n, s in data["aliases"].items()}
    caps = {**CAP_DEFAULTS, **data["caps"]}
    return Policy(data["active_upstream"], aliases, caps), []


def parse_env_key(text: str) -> str | None:
    """The value of the ``LITELLM_MASTER_KEY=`` line of a dotenv text, else None."""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        name, sep, value = line.partition("=")
        if not sep or name.strip() != LITELLM_KEY_VAR:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        if value and not any(c.isspace() for c in value):
            return value
    return None


def parse_key_file(text: str) -> str | None:
    """A key file holds exactly one non-empty token line."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) != 1 or any(c.isspace() for c in lines[0]):
        return None
    return lines[0]


def read_key(upstream: Upstream, path: Path | None = None) -> tuple[Secret | None, str]:
    """(key, status) with status ``present`` | ``missing`` | ``file_missing`` | ``unreadable``.

    The status never contains the path or the value.
    """
    target = path or upstream.key_path
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "file_missing"
    except (OSError, UnicodeDecodeError):
        return None, "unreadable"
    value = parse_env_key(text) if upstream.key_kind == "env_file" else parse_key_file(text)
    return (Secret(value), "present") if value else (None, "missing")


# ---- body handling ---------------------------------------------------------------------------

def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") == "text"
                         and isinstance(p.get("text"), str))
    return ""


def system_into_user(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Move every system message's text to the start of the first user message."""
    system = [m for m in messages if m.get("role") == "system"]
    if not system:
        return messages, False
    text = "\n\n".join(t for t in (_text_of(m.get("content")) for m in system) if t)
    rest = [dict(m) for m in messages if m.get("role") != "system"]
    for m in rest:
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, list):
                m["content"] = [{"type": "text", "text": text}, *content]
            else:
                body = content if isinstance(content, str) else ""
                m["content"] = f"{text}\n\n{body}" if body else text
            return rest, True
    return [{"role": "user", "content": text}, *rest], True


def sanitize_body(body: dict[str, Any], alias: Alias, max_tokens: int | None,
                  ) -> tuple[dict[str, Any], bool, list[str]]:
    """(upstream body, system_into_user applied, names of dropped fields)."""
    stripped = sorted(k for k in body if k not in FORWARD_FIELDS)
    out = {k: v for k, v in body.items() if k in FORWARD_FIELDS}
    out["model"] = alias.model
    applied = False
    if alias.system_into_user:
        out["messages"], applied = system_into_user(out["messages"])
    if max_tokens is not None:
        for key in ("max_tokens", "max_completion_tokens"):
            value = out.get(key)
            too_big = not isinstance(value, int) or isinstance(value, bool) or value > max_tokens
            if too_big and (key == "max_tokens" or key in out):
                out[key] = max_tokens
    if out.get("stream") is True:
        out["stream_options"] = {"include_usage": True}
    else:
        out.pop("stream_options", None)
    return out, applied, stripped


class Redactor:
    """Replaces the key in a byte stream, holding back only a possible key prefix."""

    def __init__(self, secret: Secret | None) -> None:
        self.key = secret.value.encode("utf-8") if secret else b""
        self.pending = b""

    def feed(self, chunk: bytes) -> bytes:
        if not self.key:
            return chunk
        buf = (self.pending + chunk).replace(self.key, b"[redacted]")
        hold = 0
        for i in range(min(len(buf), len(self.key) - 1), 0, -1):
            if self.key.startswith(buf[-i:]):
                hold = i
                break
        self.pending = buf[len(buf) - hold:] if hold else b""
        return buf[:len(buf) - hold] if hold else buf

    def flush(self) -> bytes:
        out, self.pending = self.pending, b""
        return out


def _usage(obj: Any) -> tuple[int, int] | None:
    if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
        u = obj["usage"]
        p, c = u.get("prompt_tokens"), u.get("completion_tokens")
        if isinstance(p, int) and isinstance(c, int):
            return p, c
    return None


class SSEUsage:
    """Finds the usage object in an SSE stream without keeping the content."""

    def __init__(self) -> None:
        self.partial = b""
        self.usage: tuple[int, int] | None = None

    def feed(self, chunk: bytes) -> None:
        lines = (self.partial + chunk).split(b"\n")
        self.partial = lines.pop()[-65536:]
        for line in lines:
            if line.startswith(b"data:") and b'"usage"' in line:
                try:
                    found = _usage(json.loads(line[5:].strip()))
                except ValueError:
                    continue
                if found:
                    self.usage = found


# ---- service ---------------------------------------------------------------------------------

class UpstreamRefused(Exception):
    """A request outside the fixed upstream table; nothing was sent."""


class Reject(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


@dataclass
class BrokerConfig:
    state_db: Path
    secret_dir: Path
    policy_file: Path
    upstreams: dict[str, Upstream] = field(default_factory=lambda: dict(UPSTREAMS))
    automation: bool = False
    admin_host: str = "0.0.0.0"
    admin_port: int = 8783
    model_host: str = "0.0.0.0"
    model_port: int = 4100
    upstream_timeout: float = 300.0
    probe_timeout: float = 5.0
    status_ttl: float = 30.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> BrokerConfig:
        env = dict(os.environ if env is None else env)
        return cls(
            state_db=Path(env.get("STUDIO_BROKER_STATE_DB",
                                  "/var/lib/studio/broker-state/broker.sqlite3")),
            secret_dir=Path(env.get("STUDIO_BROKER_SECRET_DIR", "/run/studio/broker-secret")),
            policy_file=Path(env.get("STUDIO_BROKER_POLICY", "/run/secrets/broker.json")),
            automation=env.get("STUDIO_BROKER_AUTOMATION") == "1",
            admin_host=env.get("STUDIO_BROKER_ADMIN_HOST", "0.0.0.0"),
            admin_port=int(env.get("STUDIO_BROKER_ADMIN_PORT", "8783")),
            model_host=env.get("STUDIO_BROKER_MODEL_HOST", "0.0.0.0"),
            model_port=int(env.get("STUDIO_BROKER_MODEL_PORT", "4100")),
            upstream_timeout=float(env.get("STUDIO_BROKER_UPSTREAM_TIMEOUT", "300")),
        )


class InFlight:
    def __init__(self, authorization_id: str, use_id: str) -> None:
        self.authorization_id, self.use_id = authorization_id, use_id
        self.cancelled = threading.Event()
        self.reason: str | None = None
        # The upstream socket itself: http.client drops ``conn.sock`` once a close-delimited
        # response is handed over, so revoke keeps its own reference to shut it down.
        self.sock: socket.socket | None = None

    def cancel(self, reason: str) -> None:
        if self.reason is None:
            self.reason = reason
        self.cancelled.set()
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def log(line: str) -> None:
    """Metadata-only log line (looked up at call time so tests can capture it)."""
    sys.stderr.write(f"broker {line}\n")


class BrokerService:
    def __init__(self, config: BrokerConfig, now: Callable[[], datetime] | None = None) -> None:
        self.config = config
        self.ledger = AZ.AuthLedger(config.state_db, now=now)
        self.tokens = SA.InboundTokens("broker", SA.token_files("broker", config.secret_dir))
        self.policy: Policy | None = None
        self.problem: str | None = "live_not_configured"
        self._key: Secret | None = None
        self._inflight: dict[str, set[InFlight]] = {}
        self._flight_lock = threading.Lock()
        self._probe: tuple[float, dict[str, Any]] | None = None
        self._probe_lock = threading.Lock()

    # ---- startup ----------------------------------------------------------------------------
    def startup(self) -> None:
        self.tokens.ensure()
        self._key, self.policy, self.problem = None, None, None
        self._probe = None
        policy, problems = load_policy(self.config.policy_file, tuple(self.config.upstreams))
        if policy is None:
            self.problem = "live_not_configured"
            log(f"config problem=live_not_configured policy_problems={len(problems)}")
            return
        self.policy = policy
        if self.config.automation and policy.active_upstream == AUTOMATION_REFUSED:
            self.problem = "owner_upstream_not_for_automation"
            log("config problem=owner_upstream_not_for_automation")
            return
        key, status = read_key(self.config.upstreams[policy.active_upstream])
        if key is None:
            self.problem = "live_not_configured"
            log(f"config upstream={policy.active_upstream} key={status}")
            return
        self._key = key
        log(f"config upstream={policy.active_upstream} key=present "
            f"aliases={len(policy.active_aliases())}")

    @property
    def configured(self) -> bool:
        return self.problem is None and self.policy is not None and self._key is not None

    def identify(self, supplied: str) -> str | None:
        return self.tokens.identify(supplied)

    # ---- upstream (fixed table only) --------------------------------------------------------
    def upstream_request(self, upstream_id: str, method: str, path: str,
                         body: bytes | None = None, *, with_key: bool = True,
                         timeout: float | None = None, inflight: InFlight | None = None,
                         ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        upstream = self.config.upstreams.get(upstream_id)
        if (upstream is None or self.policy is None
                or upstream_id != self.policy.active_upstream
                or (method, path) not in upstream.allowed()
                or (self.config.automation and upstream_id == AUTOMATION_REFUSED)):
            raise UpstreamRefused(f"{method} {path}")
        if with_key and self._key is None:
            raise UpstreamRefused("no key")
        parts = urllib.parse.urlsplit(upstream.base_url)
        conn_cls = (http.client.HTTPSConnection if parts.scheme == "https"
                    else http.client.HTTPConnection)
        conn = conn_cls(parts.hostname or "", parts.port,
                        timeout=timeout or self.config.upstream_timeout)
        headers = {"Accept": "application/json, text/event-stream"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if with_key and self._key is not None:
            headers["Authorization"] = f"Bearer {self._key.value}"
        try:
            if inflight is not None:
                conn.connect()
                inflight.sock = conn.sock
                if inflight.cancelled.is_set():
                    raise OSError("cancelled before sending")
            conn.request(method, path, body=body, headers=headers)
            return conn, conn.getresponse()
        except BaseException:
            conn.close()
            raise

    # ---- status -----------------------------------------------------------------------------
    def invalidate_status(self) -> None:
        with self._probe_lock:
            self._probe = None

    def probe(self) -> dict[str, Any]:
        with self._probe_lock:
            if self._probe and time.monotonic() - self._probe[0] < self.config.status_ttl:
                return self._probe[1]
        result: dict[str, Any] = {"reachable": False, "models": None, "key_rejected": False}
        if self.configured and self.policy is not None:
            active = self.config.upstreams[self.policy.active_upstream]
            t = self.config.probe_timeout
            try:
                conn, resp = self.upstream_request(active.id, "GET", active.health_path,
                                                   with_key=False, timeout=t)
                resp.read(4096)
                conn.close()
                result["reachable"] = resp.status == 200
                conn, resp = self.upstream_request(active.id, "GET", "/v1/models", timeout=t)
                raw = resp.read(MAX_UPSTREAM_BODY)
                conn.close()
                if resp.status in (401, 403):
                    result["key_rejected"] = True
                elif resp.status == 200:
                    data = json.loads(raw).get("data", [])
                    result["models"] = sorted({m.get("id") for m in data
                                               if isinstance(m, dict)
                                               and isinstance(m.get("id"), str)})
            except (OSError, http.client.HTTPException, ValueError, AttributeError):
                pass
        with self._probe_lock:
            self._probe = (time.monotonic(), result)
        return result

    def _auth_view(self, auth: dict[str, Any]) -> dict[str, Any]:
        alias = self.policy.aliases.get(auth["model_alias"]) if self.policy else None
        return {**auth, "system_into_user": bool(alias and alias.system_into_user)}

    def live_status(self) -> dict[str, Any]:
        policy = self.policy
        aliases = policy.active_aliases() if policy else {}
        probe = self.probe()
        models = probe["models"]
        missing = sorted(n for n, a in aliases.items() if models is not None
                         and a.model not in models)
        extra = models is not None and bool(set(models) - {a.model for a in aliases.values()})
        return {
            "upstream": policy.active_upstream if policy else None,
            "automation": self.config.automation,
            "key_configured": self._key is not None,
            "reachable": probe["reachable"],
            "aliases": sorted(aliases),
            "missing_aliases": missing,
            "extra_aliases_warning": extra,
            "system_into_user": {n: a.system_into_user for n, a in aliases.items()},
            "caps": dict(policy.caps) if policy else None,
            "code": self.status()["code"],
            "authorizations": [self._auth_view(a) for a in self.ledger.listing()],
        }

    def status(self) -> dict[str, Any]:
        problems = []
        if self.problem:
            problems.append(self.problem)
        else:
            probe = self.probe()
            if not probe["reachable"]:
                problems.append("upstream_unreachable")
            if probe["key_rejected"]:
                problems.append("upstream_key_rejected")
            models = probe["models"]
            if models is not None and self.policy and any(
                    a.model not in models for a in self.policy.active_aliases().values()):
                problems.append("alias_missing")
        return {"service": "broker", "ready": not problems,
                "code": problems[0] if problems else "ready", "problems": problems,
                "upstream": self.policy.active_upstream if self.policy else None}

    # ---- admin actions ----------------------------------------------------------------------
    def grant(self, caller: str, key: str, body: Any) -> tuple[int, dict[str, Any]]:
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        seen = self.ledger.idempotent(caller, key)
        if seen is not None:
            if seen[0] != digest:
                raise Reject(409, "idempotency_conflict")
            return seen[1], seen[2]
        if not isinstance(body, dict):
            raise Reject(400, "invalid_body")
        if set(body) - {"agent", "model_alias", "data_scope_ack", "project_id"}:
            raise Reject(400, "unknown_field")
        if not self.configured or self.policy is None:
            raise Reject(503, self.problem or "live_not_configured")
        requested = body.get("model_alias")
        alias = self.policy.active_aliases().get(requested) if isinstance(requested, str) \
            else None
        if body.get("agent") not in AZ.AGENTS:
            raise Reject(400, "unknown_agent")
        if alias is None:
            raise Reject(400, "alias_not_allowed")
        caps = self.policy.caps
        try:
            auth = self.ledger.grant(
                body["agent"], alias.name, body.get("data_scope_ack"),
                upstream=alias.upstream, project_id=body.get("project_id"),
                caps=AZ.Caps(caps["requests"], caps["tokens"], caps["concurrent"]),
                ttl_seconds=caps["authorization_ttl_minutes"] * 60)
        except AZ.AuthError as exc:
            raise Reject(exc.status, exc.code) from None
        payload = self._auth_view(auth)
        self.ledger.remember(caller, key, digest, 201, payload)
        log(f"admin grant auth={auth['authorization_id']} agent={auth['agent']} "
            f"alias={alias.name} upstream={alias.upstream}")
        return 201, payload

    def revoke(self, authorization_id: str) -> dict[str, Any]:
        try:
            auth = self.ledger.revoke(authorization_id)
        except AZ.AuthError as exc:
            raise Reject(exc.status, exc.code) from None
        cut = self._cancel(lambda f: f.authorization_id == authorization_id,
                           "authorization_revoked")
        log(f"admin revoke auth={authorization_id} cut={cut}")
        return self._auth_view(auth)

    def issue(self, caller: str, authorization_id: str, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise Reject(400, "invalid_body")
        if set(body) - {"use_id", "project_id"}:
            raise Reject(400, "unknown_field")
        auth = self.ledger.get(authorization_id)
        if auth is None:
            raise Reject(404, "unknown_authorization")
        if auth["agent"] != CALLER_AGENT.get(caller):
            raise Reject(403, "wrong_agent")
        use_id = body.get("use_id")
        if not isinstance(use_id, str) or not USE_RE.match(use_id) \
                or not use_id.startswith(CALLER_USE_PREFIX[caller]):
            raise Reject(400, "invalid_use")
        project_id = body.get("project_id")
        if project_id is not None and auth["project_id"] is not None \
                and project_id != auth["project_id"]:
            raise Reject(409, "project_mismatch")
        if not self.configured or self.policy is None:
            raise Reject(503, self.problem or "live_not_configured")
        alias = self.policy.active_aliases().get(auth["model_alias"])
        if alias is None or alias.upstream != auth["upstream"]:
            raise Reject(409, "alias_not_allowed")
        try:
            token, row = self.ledger.issue_token(
                authorization_id, AZ.USE_KIND_BY_PREFIX[use_id[:4]], use_id,
                ttl_seconds=self.policy.caps["use_token_ttl_minutes"] * 60)
        except AZ.AuthError as exc:
            raise Reject(exc.status, exc.code) from None
        # Re-issuing for the same use ends calls that still run on the previous token.
        log(f"admin token auth={authorization_id} use={use_id}")
        return {"token": token, "token_type": "bearer", **row}

    def agent_view(self, agent: str) -> dict[str, Any]:
        active = self.ledger.active_for(agent)
        return {"agent": agent, "active": self._auth_view(active) if active else None}

    def use_view(self, use_id: str) -> dict[str, Any] | None:
        summary = self.ledger.use_summary(use_id)
        if summary is None:
            return None
        auth = self.ledger.get(summary["authorization_id"]) or {}
        items = self.ledger.calls_for_use(use_id)
        alias = self.policy.aliases.get(auth.get("model_alias", "")) if self.policy else None
        return {
            "use_id": use_id, "use_kind": summary["use_kind"],
            "authorization_id": summary["authorization_id"], "agent": auth.get("agent"),
            "model_alias": auth.get("model_alias"), "upstream": auth.get("upstream"),
            "active_token": summary["active_token"],
            "prompt_tokens": sum(i["prompt_tokens"] for i in items),
            "completion_tokens": sum(i["completion_tokens"] for i in items),
            "system_into_user": {"configured": bool(alias and alias.system_into_user),
                                 "applied_calls": sum(1 for i in items
                                                      if i["system_into_user"]),
                                 "calls": len(items)},
            "items": items,
        }

    def end_use(self, use_id: str) -> dict[str, Any]:
        ended = self.ledger.end_use(use_id)
        cut = self._cancel(lambda f: f.use_id == use_id, "use_ended")
        log(f"admin end use={use_id} tokens={ended} cut={cut}")
        return {"use_id": use_id, "ended_tokens": ended}

    # ---- in-flight tracking -----------------------------------------------------------------
    def _enter(self, auth: dict[str, Any], use_id: str) -> InFlight:
        flight = InFlight(auth["authorization_id"], use_id)
        with self._flight_lock:
            current = self._inflight.setdefault(auth["authorization_id"], set())
            if len(current) >= auth["caps"]["concurrent"]:
                raise Reject(429, "concurrency_cap")
            current.add(flight)
        return flight

    def _leave(self, flight: InFlight) -> None:
        with self._flight_lock:
            self._inflight.get(flight.authorization_id, set()).discard(flight)

    def _cancel(self, match: Callable[[InFlight], bool], reason: str) -> int:
        with self._flight_lock:
            targets = [f for flights in self._inflight.values() for f in flights if match(f)]
        for f in targets:
            f.cancel(reason)
        return len(targets)

    # ---- model calls ------------------------------------------------------------------------
    def authorize_model_call(self, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            return self.ledger.resolve(token)
        except AZ.AuthError as exc:
            raise Reject(exc.status, exc.code) from None

    def models_for(self, auth: dict[str, Any]) -> dict[str, Any]:
        return {"object": "list", "data": [{"id": auth["model_alias"], "object": "model",
                                            "owned_by": "studio-broker"}]}

    def alias_for(self, auth: dict[str, Any], requested: Any) -> Alias:
        if not self.configured or self.policy is None:
            raise Reject(503, self.problem or "live_not_configured")
        alias = self.policy.active_aliases().get(requested) if isinstance(requested, str) \
            else None
        if alias is None or requested != auth["model_alias"] \
                or alias.upstream != auth["upstream"]:
            raise Reject(403, "model_not_authorized")
        return alias


def _pump(resp: http.client.HTTPResponse, flight: InFlight,
          poll: float = 0.05) -> Any:
    """Yield upstream chunks (b"" at EOF, None on error or cancel) without blocking on cancel.

    A reader thread does the blocking reads, so a revoke or use end cuts the agent's stream at
    once even where shutting a socket down from another thread does not wake a blocked read
    (Windows).
    """
    chunks: queue.Queue[bytes | None] = queue.Queue()

    def reader() -> None:
        try:
            while True:
                chunk = resp.read1(65536)
                chunks.put(chunk)
                if not chunk:
                    return
        except (OSError, ValueError, http.client.HTTPException):
            chunks.put(None)

    threading.Thread(target=reader, daemon=True).start()
    while True:
        if flight.cancelled.is_set():
            yield None
            return
        try:
            chunk = chunks.get(timeout=poll)
        except queue.Empty:
            continue
        if flight.cancelled.is_set():
            yield None
            return
        yield chunk
        if not chunk:
            return


# ---- HTTP: admin -----------------------------------------------------------------------------

_LAU = r"lau-[0-9a-f]{12}"


def _admin_route(path: str) -> tuple[str, str | None] | None:
    fixed = {"/v1/status": "status", "/v1/live/status": "live_status",
             "/v1/live/authorizations": "grant"}
    if path in fixed:
        return fixed[path], None
    for pattern, name in ((rf"/v1/live/authorizations/({_LAU})", "authorization"),
                          (rf"/v1/live/authorizations/({_LAU})/revoke", "revoke"),
                          (rf"/v1/live/authorizations/({_LAU})/tokens", "tokens"),
                          (r"/v1/live/agents/(opencode|hermes)", "agent"),
                          (r"/v1/live/uses/((?:run|prp)-[0-9a-f]{12})", "use"),
                          (r"/v1/live/uses/((?:run|prp)-[0-9a-f]{12})/end", "end")):
        m = re.fullmatch(pattern, path)
        if m:
            return name, m.group(1)
    return None


class _JsonHandler(BaseHTTPRequestHandler):
    service: BrokerService
    server_version = "studio-broker"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # never log request lines
        pass

    def _send(self, status: int, payload: Any, close: bool = False) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)


class AdminHandler(_JsonHandler):
    def _handle(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health" and method == "GET":
            self._send(200, {"ok": True})
            return
        if method not in ("GET", "POST"):
            self._send(405, {"error": "method_not_allowed"})
            return
        caller = self.service.identify(self.headers.get(SA.SERVICE_TOKEN_HEADER, ""))
        if caller is None:
            self._send(401, {"error": "invalid_service_token"})
            return
        if not SA.in_scope("broker", caller, method, path):
            log(f"admin {method} refused caller={caller} status=403")
            self._send(403, {"error": "forbidden"})
            return
        route = _admin_route(path)
        if route is None:
            self._send(404, {"error": "not_found"})
            return
        try:
            status, payload = self._dispatch(method, route[0], route[1] or "", caller)
        except Reject as exc:
            status, payload = exc.status, {"error": exc.error}
        self._send(status, payload)

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_ADMIN_BODY:
            raise Reject(413, "body_too_large")
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise Reject(400, "invalid_json") from None

    def _dispatch(self, method: str, name: str, arg: str,
                  caller: str) -> tuple[int, dict[str, Any]]:
        svc = self.service
        body = self._body() if method == "POST" else None
        if name == "status":
            return 200, svc.status()
        if name == "live_status":
            return 200, svc.live_status()
        if name == "grant":
            key = self.headers.get("Idempotency-Key")
            if not key:
                raise Reject(400, "idempotency_key_required")
            if not KEY_RE.match(key):
                raise Reject(400, "invalid_idempotency_key")
            return svc.grant(caller, key, body)
        if name == "authorization":
            auth = svc.ledger.get(arg)
            if auth is None:
                raise Reject(404, "unknown_authorization")
            return 200, svc._auth_view(auth)
        if name == "revoke":
            return 200, svc.revoke(arg)
        if name == "tokens":
            return 201, svc.issue(caller, arg, body)
        if name == "agent":
            return 200, svc.agent_view(arg)
        if name == "use":
            view = svc.use_view(arg)
            if view is None:
                raise Reject(404, "unknown_use")
            return 200, view
        if name == "end":
            return 200, svc.end_use(arg)
        raise Reject(404, "not_found")

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


# ---- HTTP: model -----------------------------------------------------------------------------

MODEL_ROUTES = {"/v1/chat/completions": "POST", "/v1/models": "GET"}


class ModelHandler(_JsonHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        expected = MODEL_ROUTES.get(path)
        if expected is None:
            self._send(404, {"error": "not_found"}, close=True)
            return
        if method != expected:
            self._send(405, {"error": "method_not_allowed"}, close=True)
            return
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header[:7].lower() == "bearer " else ""
        try:
            auth, use = self.service.authorize_model_call(token)
            if path == "/v1/models":
                self._send(200, self.service.models_for(auth))
            else:
                self._chat(auth, use)
        except Reject as exc:
            self._send(exc.status, {"error": exc.error}, close=True)

    def _read_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise Reject(400, "invalid_length") from None
        if length > MAX_BODY_BYTES:
            if length <= 8 * MAX_BODY_BYTES:  # drain so the agent can read the 413
                self.rfile.read(length)
            raise Reject(413, "body_too_large")
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw)
        except ValueError:
            raise Reject(400, "invalid_json") from None
        if not isinstance(body, dict):
            raise Reject(400, "invalid_body")
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages \
                or not all(isinstance(m, dict) for m in messages):
            raise Reject(400, "invalid_messages")
        return body

    def _chat(self, auth: dict[str, Any], use: dict[str, Any]) -> None:
        svc = self.service
        body = self._read_body()
        alias = svc.alias_for(auth, body.get("model"))
        flight = svc._enter(auth, use["use_id"])
        self._started, self._recorded = time.monotonic(), False
        self._auth_id = auth["authorization_id"]
        entry: dict[str, Any] = {"authorization_id": auth["authorization_id"],
                                 "use_id": use["use_id"], "alias": alias.name,
                                 "upstream": alias.upstream, "status": 0,
                                 "stream": body.get("stream") is True}
        try:
            try:
                svc.ledger.reserve_request(auth["authorization_id"])
            except AZ.AuthError as exc:
                raise Reject(exc.status, exc.code) from None
            payload, applied, stripped = sanitize_body(
                body, alias, svc.policy.caps.get("max_tokens_per_request")
                if svc.policy else None)
            entry.update(system_into_user=applied, stripped_fields=stripped)
            data = json.dumps(payload).encode("utf-8")
            self._forward(flight, alias, data, entry)
        finally:
            svc._leave(flight)
            self._finish(entry)

    def _finish(self, entry: dict[str, Any]) -> None:
        """Record the call once, before the agent can see the end of the response."""
        if self._recorded or not entry["status"]:
            return
        self._recorded = True
        svc = self.service
        entry["duration_ms"] = int((time.monotonic() - self._started) * 1000)
        svc.ledger.add_usage(self._auth_id, entry.get("prompt_tokens", 0),
                             entry.get("completion_tokens", 0))
        svc.ledger.record_call(entry)
        log("model chat status={status} auth={authorization_id} use={use_id} "
            "alias={alias} upstream={upstream} stream={s} siu={siu} ptok={p} "
            "ctok={c} usage={src} ms={duration_ms} err={err}".format(
                s=int(entry["stream"]), siu=int(bool(entry.get("system_into_user"))),
                p=entry.get("prompt_tokens", 0), c=entry.get("completion_tokens", 0),
                src=entry.get("usage_source") or "-",
                err=entry.get("error_code") or "-", **entry))

    def _forward(self, flight: InFlight, alias: Alias, data: bytes,
                 entry: dict[str, Any]) -> None:
        svc = self.service
        if flight.cancelled.is_set():
            entry.update(status=403, error_code=flight.reason)
            raise Reject(403, "not_authorized")
        try:
            conn, resp = svc.upstream_request(alias.upstream, "POST", "/v1/chat/completions",
                                              data, inflight=flight)
        except UpstreamRefused:
            entry.update(status=503, error_code="upstream_refused")
            raise Reject(503, "live_not_configured") from None
        except (OSError, http.client.HTTPException):
            code = flight.reason or "upstream_unreachable"
            entry.update(status=502, error_code=code)
            svc.invalidate_status()
            raise Reject(502, "provider_error") from None
        redactor = Redactor(svc._key)
        try:
            if resp.status != 200:
                resp.read(MAX_UPSTREAM_BODY)
                entry.update(status=502, error_code=f"upstream_{resp.status}",
                             prompt_tokens=0, completion_tokens=0)
                self._finish(entry)
                self._send(502, {"error": "provider_error", "upstream_status": resp.status},
                           close=True)
                return
            ctype = resp.getheader("Content-Type", "")
            if entry["stream"] and ctype.startswith("text/event-stream"):
                self._relay_stream(flight, resp, redactor, data, entry)
            else:
                self._relay_json(flight, resp, redactor, data, entry)
        finally:
            conn.close()

    def _estimate(self, request: bytes, response_bytes: int,
                  entry: dict[str, Any], usage: tuple[int, int] | None) -> None:
        if usage:
            entry.update(prompt_tokens=usage[0], completion_tokens=usage[1],
                         usage_source="upstream")
        else:
            entry.update(prompt_tokens=math.ceil(len(request) / 4),
                         completion_tokens=math.ceil(response_bytes / 4),
                         usage_source="estimated")

    def _relay_json(self, flight: InFlight, resp: http.client.HTTPResponse,
                    redactor: Redactor, request: bytes, entry: dict[str, Any]) -> None:
        parts: list[bytes] = []
        size, raw = 0, None
        for chunk in _pump(resp, flight):
            if chunk is None:
                break
            if not chunk:
                raw = b"".join(parts)
                break
            size += len(chunk)
            if size > MAX_UPSTREAM_BODY:
                break
            parts.append(chunk)
        if flight.cancelled.is_set() or raw is None:
            entry.update(status=502, error_code=flight.reason or "upstream_disconnected")
            self._estimate(request, 0, entry, None)
            self._finish(entry)
            self._send(403 if flight.reason else 502,
                       {"error": "not_authorized" if flight.reason else "provider_error"},
                       close=True)
            return
        try:
            usage = _usage(json.loads(raw))
        except ValueError:
            usage = None
        self._estimate(request, len(raw), entry, usage)
        out = redactor.feed(raw) + redactor.flush()
        entry["status"] = 200
        self._finish(entry)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(out)

    def _relay_stream(self, flight: InFlight, resp: http.client.HTTPResponse,
                      redactor: Redactor, request: bytes, entry: dict[str, Any]) -> None:
        entry["status"] = 200
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        sse, total, complete = SSEUsage(), 0, False
        try:
            for chunk in _pump(resp, flight):
                if chunk is None:
                    break
                if not chunk:
                    complete = not flight.cancelled.is_set()
                    break
                total += len(chunk)
                sse.feed(chunk)
                self._chunk(redactor.feed(chunk))
            if complete:
                self._chunk(redactor.flush())
                self._estimate(request, total, entry, sse.usage)
                self._finish(entry)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except OSError:
            complete = False  # the agent went away
        if not complete:
            entry["error_code"] = flight.reason or "stream_interrupted"
            self._estimate(request, total, entry, sse.usage)
            self._finish(entry)
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _chunk(self, data: bytes) -> None:
        if data:
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_OPTIONS(self) -> None:
        self._handle("OPTIONS")


def make_servers(service: BrokerService) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer]:
    cfg = service.config
    admin = ThreadingHTTPServer((cfg.admin_host, cfg.admin_port),
                                type("BoundAdmin", (AdminHandler,), {"service": service}))
    model = ThreadingHTTPServer((cfg.model_host, cfg.model_port),
                                type("BoundModel", (ModelHandler,), {"service": service}))
    return admin, model


def main() -> int:
    config = BrokerConfig.from_env()
    service = BrokerService(config)
    service.startup()
    admin, model = make_servers(service)
    threading.Thread(target=admin.serve_forever, daemon=True).start()
    log(f"listening admin={config.admin_port} model={config.model_port} "
        f"started={datetime.now(UTC).isoformat(timespec='seconds')}")
    try:
        model.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
