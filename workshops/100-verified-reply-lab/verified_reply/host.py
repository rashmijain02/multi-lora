"""The trusted verifier host: binds identity, evidence, policy, verification, and rendering.

The persona is taken only from the bearer token. Plans are untrusted input; the host
loads the case and the active approved policy itself, records results in its own ledger,
and issues verified-draft envelopes that are rechecked against current state on use.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .backends import BACKENDS
from .contracts import Case, Decision, ReplyPlan, digest, require_id, text_digest
from .ledger import Ledger, new_id
from .policy import PolicyStore
from .renderer import RENDERER_VERSION, RenderError, load_templates, render
from .verifier import verify

PRINCIPALS_SCHEMA = "principals/1"
ENVELOPE_SCHEMA = "verified-draft-envelope/1"
OPERATION = "review_draft"
SCOPE_STATEMENT = (
    "For this exact restricted plan and rendered draft, under this approved formal policy "
    "and trusted snapshot, the configured verifier found no violation of the enumerated "
    "invariants. Human review and current execution authorization remain required."
)
_HEX64 = frozenset("0123456789abcdef")
_INTAKE_KEY = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,127}$")


class AuthError(Exception):
    """Missing or unknown bearer token."""


class NotFound(Exception):
    """The record does not exist or belongs to another persona."""


class Refused(Exception):
    """The request is well formed but the host will not perform it."""


def _valid_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX64


class Principals:
    def __init__(self, token_hashes: dict[str, str]) -> None:
        for token_hash, persona in token_hashes.items():
            if not _valid_hash(token_hash):
                raise ValueError("Principal token hashes must be lowercase sha256 hex.")
            require_id(persona, "principal persona")
        self._entries = tuple(token_hashes.items())

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @classmethod
    def from_file(cls, path: Path) -> Principals:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema") != PRINCIPALS_SCHEMA:
            raise ValueError(f"Principals file must use schema {PRINCIPALS_SCHEMA!r}.")
        entries = raw.get("principals")
        if not isinstance(entries, list):
            raise ValueError("Principals file needs a principals list.")
        hashes: dict[str, str] = {}
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"token_sha256", "persona"}:
                raise ValueError("Each principal needs exactly token_sha256 and persona.")
            hashes[entry["token_sha256"]] = entry["persona"]
        return cls(hashes)

    @staticmethod
    def write_file(path: Path, entries: Mapping[str, str] | Iterable[Mapping[str, str]]) -> None:
        """Write a principals file from {token_sha256: persona} or a list of entry dicts."""
        if isinstance(entries, Mapping):
            pairs = list(entries.items())
        else:
            pairs = [(entry["token_sha256"], entry["persona"]) for entry in entries]
        Principals(dict(pairs))
        document = {"schema": PRINCIPALS_SCHEMA,
                    "principals": [{"token_sha256": h, "persona": p} for h, p in pairs]}
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def persona_for(self, token: str | None) -> str:
        if not isinstance(token, str) or not token:
            raise AuthError("Missing bearer token.")
        candidate = self.hash_token(token)
        match = None
        for token_hash, persona in self._entries:
            if hmac.compare_digest(candidate, token_hash):
                match = persona
        if match is None:
            raise AuthError("Unknown bearer token.")
        return match


def _iso(timestamp: float) -> str:
    moment = datetime.fromtimestamp(int(timestamp), UTC)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _z3_version() -> str | None:
    try:
        import z3
    except ImportError:
        return None
    return z3.get_version_string()


class VerifierHost:
    def __init__(
        self,
        *,
        policy_store: PolicyStore,
        case_dir: Path,
        principals: Principals,
        ledger: Ledger,
        default_backend: str = "z3",
        envelope_ttl_seconds: int = 3600,
        clock: Callable[[], float] = time.time,
        z3_timeout_ms: int = 2000,
        intake: Any = None,
        intake_owners: Mapping[str, str] | None = None,
    ) -> None:
        if default_backend not in BACKENDS:
            raise ValueError(f"Unknown backend {default_backend!r}.")
        self.policy_store = policy_store
        self.case_dir = Path(case_dir)
        self.principals = principals
        self.ledger = ledger
        self.default_backend = default_backend
        self.envelope_ttl_seconds = envelope_ttl_seconds
        self.clock = clock
        self.z3_timeout_ms = z3_timeout_ms
        # Part A: an IntakeDelivery (or None when the gate is not configured on this host).
        self.intake = intake
        self.intake_owners = dict(intake_owners or {})

    def _backend(self, name: str | None) -> Any:
        name = self.default_backend if name is None else name
        if not isinstance(name, str) or name not in BACKENDS:
            raise ValueError(f"Unknown backend {name!r}; choose one of {sorted(BACKENDS)}.")
        if name == "z3":
            return BACKENDS["z3"](timeout_ms=self.z3_timeout_ms)
        return BACKENDS[name]()

    def _case(self, persona: str, case_id: Any) -> Case:
        case_id = require_id(case_id, "case_id")
        path = self.case_dir / f"{case_id}.json"
        if not path.is_file():
            raise NotFound("Case not found.")
        case = Case.load(path)
        if case.id != case_id or case.persona != persona:
            raise NotFound("Case not found.")
        return case

    def case_view(self, token: str | None, case_id: str) -> dict[str, Any]:
        persona = self.principals.persona_for(token)
        return self._case(persona, case_id).model_view()

    def verify(
        self, token: str | None, plan_raw: dict, backend: str | None = None
    ) -> dict[str, Any]:
        persona = self.principals.persona_for(token)
        plan = ReplyPlan.from_dict(plan_raw)
        engine = self._backend(backend)
        case = self._case(persona, plan.case_id)
        bundle = self.policy_store.active_bundle(persona)
        result = verify(plan, case, bundle, engine).to_dict()
        verification_id = self.ledger.add_verification(
            persona=persona, case_id=case.id, plan=plan.to_dict(), result=result
        )
        return {"verification_id": verification_id, **result}

    def _owned(self, record: dict | None, persona: str) -> dict:
        if record is None or record.get("persona") != persona:
            raise NotFound("Not found.")
        return record

    def render(self, token: str | None, verification_id: str) -> dict[str, Any]:
        persona = self.principals.persona_for(token)
        if not isinstance(verification_id, str):
            raise ValueError("verification_id must be a string.")
        record = self._owned(self.ledger.get_verification(verification_id), persona)
        result = record["result"]
        if result.get("decision") != Decision.VERIFIED.value:
            raise Refused(f"Only VERIFIED plans can be rendered, not {result.get('decision')}.")
        bundle = self.policy_store.active_bundle(persona)
        if bundle.digest != result.get("policy_digest"):
            raise Refused("The active policy changed since verification; verify again.")
        try:
            case = self._case(persona, record["case_id"])
        except NotFound:
            raise Refused("The case evidence changed since verification; verify again.") from None
        if case.snapshot_digest != result.get("snapshot_digest"):
            raise Refused("The case evidence changed since verification; verify again.")
        plan = ReplyPlan.from_dict(record["plan"])
        if plan.digest != result.get("plan_digest"):
            raise Refused("The recorded plan does not match its verification.")
        templates = load_templates(self.policy_store.templates_path(persona))
        draft = render(templates, plan, case)

        now = self.clock()
        backend_name = result.get("backend")
        envelope: dict[str, Any] = {
            "schema": ENVELOPE_SCHEMA,
            "envelope_id": new_id("env"),
            "verification_id": record["id"],
            "persona": persona,
            "account": case.account,
            "case_id": case.id,
            "operation": OPERATION,
            "draft_hash": text_digest(draft),
            "plan_digest": plan.digest,
            "snapshot_digest": case.snapshot_digest,
            "policy_digest": bundle.digest,
            "policy_ref": bundle.ref,
            "templates_digest": templates.digest,
            "renderer": RENDERER_VERSION,
            "verifier": {"backend": backend_name,
                         "z3_version": _z3_version() if backend_name == "z3" else None},
            "created_at": _iso(now),
            "expires_at": _iso(now + self.envelope_ttl_seconds),
            "scope": SCOPE_STATEMENT,
        }
        envelope["envelope_digest"] = digest(envelope)
        self.ledger.add_envelope(envelope)
        return {"envelope_id": envelope["envelope_id"], "draft": draft, "envelope": envelope,
                "scope": SCOPE_STATEMENT}

    def check(
        self, token: str | None, envelope_id: str, draft: str, operation: str = OPERATION
    ) -> dict[str, Any]:
        persona = self.principals.persona_for(token)
        if not isinstance(envelope_id, str):
            raise ValueError("envelope_id must be a string.")
        if not isinstance(draft, str) or not isinstance(operation, str):
            raise ValueError("draft and operation must be strings.")
        envelope = self._owned(self.ledger.get_envelope(envelope_id), persona)

        reasons: list[str] = []
        if text_digest(draft) != envelope["draft_hash"]:
            reasons.append("draft_modified")
        if operation != envelope["operation"]:
            reasons.append("operation_mismatch")
        expires = datetime.fromisoformat(envelope["expires_at"]).timestamp()
        if self.clock() >= expires:
            reasons.append("expired")
        if self.policy_store.active_bundle(persona).digest != envelope["policy_digest"]:
            reasons.append("policy_changed")
        try:
            templates_digest = load_templates(self.policy_store.templates_path(persona)).digest
        except RenderError:
            templates_digest = None
        if templates_digest != envelope["templates_digest"]:
            reasons.append("templates_changed")
        try:
            snapshot_digest = self._case(persona, envelope["case_id"]).snapshot_digest
        except (NotFound, ValueError):
            snapshot_digest = None
        if snapshot_digest != envelope["snapshot_digest"]:
            reasons.append("evidence_changed")
        return {"valid": not reasons, "reasons": reasons, "envelope_id": envelope_id}

    def _intake_owner(self, token: str | None) -> str:
        persona = self.principals.persona_for(token)
        if self.intake is None:
            raise Refused("The intake gate is not configured on this host.")
        return self.intake_owners.get(persona, persona)

    def intake_next(self, token: str | None) -> dict[str, Any]:
        """The next admitted message for the token's mailbox owner, logged before it is returned.

        The owner is ``intake_owners[persona]`` or, by default, the persona id itself (the mini
        owners ``priya``, ``lucas``, ``daniel``, ``marcus``, ``jordan-lee``).
        """
        owner = self._intake_owner(token)
        payload = self.intake.next(owner)
        if payload is None:
            return {"delivered": False, "message": None}
        return {"delivered": True, **payload}

    def intake_message(self, token: str | None, key: str) -> dict[str, Any]:
        """A message already delivered to this owner and still admitted; otherwise NotFound."""
        owner = self._intake_owner(token)
        if not isinstance(key, str) or not _INTAKE_KEY.match(key):
            raise NotFound("Not found.")
        try:
            return self.intake.message(owner, key)
        except LookupError:
            raise NotFound("Not found.") from None

    def status(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "renderer": RENDERER_VERSION,
            "default_backend": self.default_backend,
            "backends": sorted(BACKENDS),
            "z3_version": _z3_version(),
        }
