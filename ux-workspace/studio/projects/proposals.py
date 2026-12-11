"""OpenCode proposal driver in the projects service (contracts §17, §9, §16; T-C11).

Flow (one proposal = one OpenCode ``serve`` process, research R19/H6)::

    POST projects/<id>/proposals {base_revision, prompt}
      base != head -> 409 stale_base (nothing created); broker authorization for ``opencode`` not
      active -> 409 live_not_authorized; broker unreachable -> 503 broker_unavailable.
      Else: record the proposal (prompt hash only), copy the base revision's committed tree into
      ``agent-workspace/<proposal_id>/`` (``.aetherworks/brief.json`` read-only), 202 running.
    background run
      broker: issue a token for the active authorization with ``use_id`` = the proposal id ->
      supervisor: start one serve process with cwd = that workspace and that token -> poll until
      the session ends, the authorization is no longer active (revoke), the learner discards, or
      the timeout -> supervisor: stop -> broker: end the use (token dead, in-flight calls cut),
      read the use record (call count, upstream, ``system_into_user`` applied/configured,
      disclosed when applied) -> ``ready`` with the allowlisted diff, or ``failed`` with a
      sanitized ``error_code``. No fallback of any kind.
    GET proposals/<id>
      status, base, stale (head moved), changed_files (allowlisted only), outside_allowlist
      (reported, never kept; includes the protected brief), unified diff, agent, mode, usage.
    POST proposals/<id>/keep {base_revision}
      head moved -> 409 stale_base. Else commit the allowlisted proposal files plus the ledger's
      brief (written by this service, never by the agent) as a new revision authored
      "opencode via Studio", push, snapshot, record (author ``opencode-keep``). The work tree is
      updated only if it had no unsaved edits; otherwise the next save is a 409 ``stale_base``
      (the fresh comparison), see ``stale_worktree``.
    POST proposals/<id>/discard
      stops a running process, deletes the workspace; the learner work tree is never touched.

The broker is reached only through ``BrokerClient`` (admin port, this service's token for the
broker) and the supervisor only through ``AgentClient``. Stdlib only.
"""

from __future__ import annotations

import difflib
import hashlib
import http.client
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import project_ledger as PL
from forge_client import ForgeError, ForgeUnavailable
from gitops import GitError

from projects import (
    BRIEF_PATH,
    LEARNER_ORG,
    MAX_DIFF_BYTES,
    STARTER_ORG,
    ProjectsService,
    Reject,
    _read_regular,
    _rmtree,
    _strict,
    scan_worktree,
)

PROPOSAL_ID_RE = re.compile(r"^prp-[0-9a-f]{12}$")
AUTH_ID_RE = re.compile(r"^lau-[0-9a-f]{12}$")
UPSTREAM_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BROKER_MODEL_URL = "http://broker:4100/v1"   # the broker model port; the only model route
SHA_RE = PL.SHA_RE
MAX_PROMPT_CHARS = 4000
AGENT_NAME = "opencode"
KEEP_AUTHOR = {"GIT_AUTHOR_NAME": "opencode via Studio",
               "GIT_AUTHOR_EMAIL": "opencode-via-studio@forge.invalid"}
DATA_SCOPE = ("learner_copy_files", "brief_and_criteria", "learner_prompt")  # contracts §16
SYSTEM_INTO_USER_NOTE = (
    "The owner's model proxy drops system messages, so the broker moved OpenCode's system prompt "
    "into the first user message of its requests.")


# ---- clients ---------------------------------------------------------------------------------

class ServiceUnavailable(Exception):
    """The callee could not be reached (or this service's token for it is missing)."""


class _JsonClient:
    def __init__(self, url: str, token_file: Path, timeout: float) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "http" or not parsed.hostname or parsed.path not in ("", "/"):
            raise ValueError("service url must be http://host:port")
        self.host, self.port, self.timeout = parsed.hostname, parsed.port or 80, timeout
        self.token_file = token_file

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise ServiceUnavailable("token") from None
        headers = {"X-Studio-Service-Token": token}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            data = resp.read(1024 * 1024)
        except OSError:
            raise ServiceUnavailable("connect") from None
        finally:
            conn.close()
        try:
            return resp.status, json.loads(data) if data else None
        except ValueError:
            return resp.status, None


class BrokerClient(_JsonClient):
    """Broker admin port (``broker:8783``), caller ``projects`` (contracts §9, §16).

    Routes (agent ``opencode``, uses ``prp-*`` only; the broker refuses anything else)::

        GET  /v1/live/agents/opencode                -> {agent, active: Auth | null}
        GET  /v1/live/authorizations/<lau>           -> Auth {state, model_alias, upstream, ...}
        POST /v1/live/authorizations/<lau>/tokens {use_id, project_id}
                                                     -> 201 {token, use_id, model_alias, ...}
        GET  /v1/live/uses/<proposal_id>             -> {upstream, system_into_user: {configured,
                                                         applied_calls, calls}, items, ...}
        POST /v1/live/uses/<proposal_id>/end         ends the proposal's tokens, cuts calls

    The agent reaches the model at ``model_url`` (the broker model port) with the per-proposal
    token; the browser never chooses either.
    """

    def __init__(self, url: str, token_file: Path, timeout: float = 10.0,
                 model_url: str = BROKER_MODEL_URL) -> None:
        super().__init__(url, token_file, timeout)
        self.model_url = model_url

    def active(self, agent: str = AGENT_NAME) -> dict[str, Any] | None:
        """The agent's active authorization, or None. Unreachable/garbled -> ServiceUnavailable."""
        status, payload = self.call("GET", f"/v1/live/agents/{agent}")
        if status != 200 or not isinstance(payload, dict) or payload.get("agent") != agent:
            raise ServiceUnavailable("agent")
        active = payload.get("active")
        if active is None:
            return None
        if not isinstance(active, dict) or not AUTH_ID_RE.match(
                str(active.get("authorization_id"))):
            raise ServiceUnavailable("agent")
        return active

    def authorization_state(self, authorization_id: str) -> str:
        """``active``/``revoked``/``expired``/``exhausted``; ``unknown`` if the broker lost it."""
        if not AUTH_ID_RE.match(authorization_id):
            return "unknown"
        status, payload = self.call("GET", f"/v1/live/authorizations/{authorization_id}")
        if status == 404:
            return "unknown"
        if status != 200 or not isinstance(payload, dict):
            raise ServiceUnavailable("authorization")
        state = payload.get("state")
        return state if isinstance(state, str) else "unknown"

    def issue_token(self, authorization_id: str, proposal_id: str,
                    project_id: str | None = None) -> dict[str, Any] | None:
        """``{token, model_alias, expires_at, ...}`` or None when the broker refuses."""
        body: dict[str, Any] = {"use_id": proposal_id}
        if project_id is not None:
            body["project_id"] = project_id
        status, payload = self.call(
            "POST", f"/v1/live/authorizations/{authorization_id}/tokens", body)
        if status != 201 or not isinstance(payload, dict) \
                or not isinstance(payload.get("token"), str) \
                or not isinstance(payload.get("model_alias"), str) \
                or payload.get("use_id") != proposal_id \
                or payload.get("authorization_id") != authorization_id:
            return None
        return payload

    def end_use(self, proposal_id: str) -> bool:
        if not PROPOSAL_ID_RE.match(proposal_id):
            return False
        try:
            status, _ = self.call("POST", f"/v1/live/uses/{proposal_id}/end", {})
        except ServiceUnavailable:
            return False
        return status == 200

    def use(self, proposal_id: str) -> dict[str, Any] | None:
        if not PROPOSAL_ID_RE.match(proposal_id):
            return None
        try:
            status, payload = self.call("GET", f"/v1/live/uses/{proposal_id}")
        except ServiceUnavailable:
            return None
        return payload if status == 200 and isinstance(payload, dict) else None


def use_evidence(use: dict[str, Any] | None) -> dict[str, Any] | None:
    """Proposal record fields from the broker's use record, or None when it is missing/garbled.

    ``usage.model_requests`` is the call count; ``system_into_user`` is true only when the broker
    applied it to at least one call; ``system_into_user_configured`` is the alias setting;
    ``upstream`` is the broker upstream id that served the proposal.
    """
    if use is None:
        return None
    siu, upstream, items = use.get("system_into_user"), use.get("upstream"), use.get("items")
    counts = (use.get("prompt_tokens"), use.get("completion_tokens"))
    if not isinstance(siu, dict) or not isinstance(items, list) \
            or not isinstance(siu.get("configured"), bool) \
            or not all(_count(v) for v in (siu.get("calls"), siu.get("applied_calls"), *counts)) \
            or not isinstance(upstream, str) or not UPSTREAM_RE.match(upstream):
        return None
    return {"usage": {"model_requests": siu["calls"], "prompt_tokens": counts[0],
                      "completion_tokens": counts[1]},
            "system_into_user": siu["applied_calls"] > 0,
            "system_into_user_configured": siu["configured"], "upstream": upstream}


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class AgentClient(_JsonClient):
    """OpenCode supervisor (``opencode:8786`` on agent-net), caller ``projects``."""

    def __init__(self, url: str, token_file: Path, timeout: float = 60.0) -> None:
        super().__init__(url, token_file, timeout)

    def start(self, proposal_id: str, body: dict[str, Any]) -> tuple[int, Any]:
        return self.call("POST", f"/v1/proposals/{proposal_id}/start", body)

    def state(self, proposal_id: str) -> tuple[int, Any]:
        return self.call("GET", f"/v1/proposals/{proposal_id}")

    def stop(self, proposal_id: str) -> bool:
        try:
            status, _ = self.call("POST", f"/v1/proposals/{proposal_id}/stop", {})
        except ServiceUnavailable:
            return False
        return status == 200


# ---- service ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class ProposalConfig:
    workspace_root: Path
    run_timeout: float = 600.0
    poll_interval: float = 1.0
    auth_check_every: int = 5          # polls between broker authorization checks (revoke)


def _clean_prompt(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_PROMPT_CHARS \
            or not value.strip() or any(not (c.isprintable() or c in "\n\t") for c in value):
        raise Reject(400, "invalid_prompt")
    return value


def unified_diff(old: dict[str, bytes], new: dict[str, bytes], paths: list[str]) -> str:
    chunks: list[str] = []
    for path in paths:
        a, b = old.get(path), new.get(path)
        try:
            a_text = a.decode("utf-8").splitlines(keepends=True) if a is not None else []
            b_text = b.decode("utf-8").splitlines(keepends=True) if b is not None else []
        except UnicodeDecodeError:
            chunks.append(f"Binary files a/{path} and b/{path} differ\n")
            continue
        lines = difflib.unified_diff(a_text, b_text,
                                     fromfile=f"a/{path}" if a is not None else "/dev/null",
                                     tofile=f"b/{path}" if b is not None else "/dev/null")
        chunks.append("".join(line if line.endswith("\n") else line + "\n\\ No newline at end"
                              " of file\n" for line in lines))
    return "".join(chunks)


class ProposalService:
    def __init__(self, projects: ProjectsService, broker: BrokerClient | None,
                 agent: AgentClient | None, config: ProposalConfig) -> None:
        self.projects, self.broker, self.agent, self.config = projects, broker, agent, config
        self._threads: dict[str, threading.Thread] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.RLock()

    @property
    def db(self) -> PL.ProjectLedger:
        return self.projects.db

    @property
    def configured(self) -> bool:
        return self.broker is not None and self.agent is not None

    # -- lifecycle --
    def startup(self) -> None:
        """A proposal still ``running`` from a previous process cannot be resumed: fail it."""
        self.config.workspace_root.mkdir(parents=True, exist_ok=True)
        for proposal_id in self.db.proposals_in("running"):
            if self.agent is not None:
                self.agent.stop(proposal_id)
            if self.broker is not None:  # its token stops working, in-flight calls are cut
                self.broker.end_use(proposal_id)
            self._append(proposal_id, "failed", {"error_code": "interrupted"})

    def shutdown(self) -> None:
        for event in list(self._cancel.values()):
            event.set()
        self.wait_idle(15)

    def wait_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        for thread in list(self._threads.values()):
            thread.join(max(0.0, deadline - time.monotonic()))
        return not any(t.is_alive() for t in self._threads.values())

    def _append(self, proposal_id: str, status: str, detail: dict[str, Any]) -> bool:
        try:
            self.db.append_proposal_event(proposal_id, status, detail)
        except PL.LedgerError:
            return False
        return True

    def status(self) -> dict[str, Any]:
        return {"configured": self.configured, "agent": AGENT_NAME,
                "running": len(self.db.proposals_in("running"))}

    # -- create --
    def create(self, project_id: str, body: object) -> tuple[int, dict[str, Any]]:
        req = _strict(body, {"base_revision", "prompt"})
        base = req["base_revision"]
        if not isinstance(base, str) or not SHA_RE.match(base):
            raise Reject(400, "invalid_base_revision")
        prompt = _clean_prompt(req["prompt"])
        svc = self.projects
        with svc._lock:
            copy = svc._copy(project_id)
            head = copy["head_revision"]
            if base != head:
                raise Reject(409, "stale_base", head_revision=head,
                             changed_since=self._changed_since(project_id, base, head))
            if not self.configured:
                raise Reject(503, "live_not_configured")
            if self.db.proposals_in("running", project_id):
                raise Reject(409, "proposal_running")
            try:
                auth = self.broker.active()  # type: ignore[union-attr]
            except ServiceUnavailable:
                raise Reject(503, "broker_unavailable") from None
            if auth is None:
                raise Reject(409, "live_not_authorized", authorization="none")
            if auth.get("state") != "active" or auth.get("project_id") not in (None, project_id):
                raise Reject(409, "live_not_authorized", authorization="other_project")
            authorization_id = auth["authorization_id"]
            proposal_id = "prp-" + secrets.token_hex(6)
            workspace = self.config.workspace_root / proposal_id
            files = svc._repo(project_id).read_tree(base)
            try:
                self._write_workspace(workspace, files)
                self.db.create_proposal(
                    proposal_id=proposal_id, project_id=project_id, base_revision=base,
                    prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    prompt_chars=len(prompt),
                    detail={"data_scope": list(DATA_SCOPE), "authorization_id": authorization_id})
            except BaseException:
                _rmtree(workspace)
                raise
            brief = self.db.head_brief(project_id)
            cancel = threading.Event()
            thread = threading.Thread(
                target=self._run, name=f"proposal-{proposal_id}", daemon=True,
                args=(proposal_id, self._agent_prompt(prompt, brief, svc.spec.allowlist), cancel,
                      authorization_id, project_id))
            with self._lock:
                self._cancel[proposal_id] = cancel
                self._threads[proposal_id] = thread
            thread.start()
            return 202, {"proposal_id": proposal_id, "project_id": project_id,
                         "base_revision": base, "status": "running"}

    @staticmethod
    def _agent_prompt(prompt: str, brief: dict[str, Any], allowlist: list[str]) -> str:
        """The learner prompt plus the disclosed brief/criteria and the editable files."""
        criteria = "\n".join(f"- {c}" for c in brief["criteria"])
        return (f"{prompt}\n\n---\nProject brief:\n{brief['brief']}\n\nCriteria:\n{criteria}\n\n"
                f"Edit only these files in the current directory: {', '.join(allowlist)}. "
                f"Do not modify {BRIEF_PATH} or anything under .git.")

    def _write_workspace(self, workspace: Path, files: dict[str, bytes]) -> None:
        """The committed tree of the base revision; the brief is read-only for the agent."""
        workspace.mkdir(parents=False)
        os.chmod(workspace, 0o2775)
        for rel, data in sorted(files.items()):
            target = workspace / rel
            for parent in reversed(target.relative_to(workspace).parents):
                directory = workspace / parent
                if not directory.exists():
                    directory.mkdir()
                    os.chmod(directory, 0o2775)
            target.write_bytes(data)
            os.chmod(target, 0o664)
        brief = workspace / BRIEF_PATH
        if brief.exists():
            os.chmod(brief, 0o444)
            os.chmod(brief.parent, 0o2555)

    def _changed_since(self, project_id: str, base: str, head: str) -> list[str]:
        if not self.db.revision(project_id, base):
            return []
        return self.projects._repo(project_id).changed_paths(base, head)

    # -- background run --
    def _run(self, proposal_id: str, agent_prompt: str, cancel: threading.Event,
             authorization_id: str, project_id: str) -> None:
        detail: dict[str, Any] = {}
        error = None
        broker = self.broker
        try:
            try:
                issued = broker.issue_token(  # type: ignore[union-attr]
                    authorization_id, proposal_id, project_id)
            except ServiceUnavailable:
                issued, error = None, "broker_unavailable"
            if issued is None:
                error = error or "live_not_authorized"
                return
            detail = {"model_alias": issued["model_alias"],
                      "token_expires_at": issued.get("expires_at")}
            self._append(proposal_id, "running", detail)  # persisted: restart ends the use
            try:
                status, started = self.agent.start(proposal_id, {  # type: ignore[union-attr]
                    "broker_token": issued["token"], "model_alias": issued["model_alias"],
                    "model_url": broker.model_url, "prompt": agent_prompt})  # type: ignore
            except ServiceUnavailable:
                status, started = 0, None
            if status != 201 or not isinstance(started, dict):
                error = "agent_unavailable" if status in (0, 503) else "agent_start_failed"
                return
            detail = {"agent_version": started.get("version"),
                      "opencode_session_id": started.get("session_id")}
            self._append(proposal_id, "running", detail)
            detail = {}
            error = self._poll(proposal_id, cancel, authorization_id)
        except Exception:  # noqa: BLE001 - a sanitized failure, never a silent success
            error = "proposal_error"
        finally:
            if self.agent is not None:
                self.agent.stop(proposal_id)
            if broker is not None:
                # Completion, failure, revoke or discard: end the use (its token stops working,
                # in-flight calls are cut), then record what the broker saw for it.
                broker.end_use(proposal_id)
                evidence = use_evidence(broker.use(proposal_id))
                if evidence is not None:
                    detail.update(evidence)
            if not cancel.is_set():
                self._finish(proposal_id, error, detail)
            with self._lock:
                self._cancel.pop(proposal_id, None)
                self._threads.pop(proposal_id, None)

    def _poll(self, proposal_id: str, cancel: threading.Event,
              authorization_id: str) -> str | None:
        deadline = time.monotonic() + self.config.run_timeout
        polls = 0
        while not cancel.wait(self.config.poll_interval):
            polls += 1
            try:
                status, payload = self.agent.state(proposal_id)  # type: ignore[union-attr]
            except ServiceUnavailable:
                return "agent_unavailable"
            state = (payload or {}).get("state") if status == 200 else None
            if state == "succeeded":
                return None
            if state in ("failed", "interrupted", "exited", "stopped", "lifetime_exceeded"):
                return "agent_failed"
            if polls % max(1, self.config.auth_check_every) == 0:
                try:
                    auth = self.broker.authorization_state(  # type: ignore[union-attr]
                        authorization_id)
                except ServiceUnavailable:
                    return "broker_unavailable"
                if auth != "active":
                    return "authorization_revoked"
            if time.monotonic() > deadline:
                return "timeout"
        return "cancelled"

    def _finish(self, proposal_id: str, error: str | None, detail: dict[str, Any]) -> None:
        row = self.db.proposal(proposal_id)
        if row is None:
            return
        if error is None:
            scan = self._scan(row)
            ready = {**detail, "changed_files": scan["changed_files"],
                     "outside_allowlist": scan["outside_allowlist"]}
            if self._append(proposal_id, "ready", ready):
                return
        self._append(proposal_id, "failed", {**detail, "error_code": error or "proposal_error"})

    # -- diff --
    def _workspace(self, proposal_id: str) -> Path:
        return self.config.workspace_root / proposal_id

    def _scan(self, row: dict[str, Any]) -> dict[str, Any]:
        """Workspace vs base revision: allowlisted changes, everything else reported."""
        project_id, base = row["project_id"], row["base_revision"]
        starter = self.db.starter(self.projects.spec.starter_id)
        assert starter is not None
        allowlist = starter["file_allowlist"]
        workspace = self._workspace(row["proposal_id"])
        files, problems = scan_worktree(workspace, allowlist)
        base_files = self.projects._repo(project_id).read_tree(base)
        base_brief = base_files.pop(BRIEF_PATH, None)
        outside = [dict(p) for p in problems]
        brief_now = _read_regular(workspace / BRIEF_PATH, 64 * 1024) \
            if (workspace / BRIEF_PATH).is_file() else None
        if brief_now != base_brief:
            outside.insert(0, {"path": BRIEF_PATH, "problem": "protected"})
        changed = sorted(p for p in set(files) | set(base_files)
                         if p in allowlist and files.get(p) != base_files.get(p))
        return {"files": files, "base_files": base_files, "changed_files": changed,
                "outside_allowlist": outside}

    # -- read --
    def get(self, proposal_id: str) -> dict[str, Any]:
        row = self.db.proposal(proposal_id) if PROPOSAL_ID_RE.match(proposal_id) else None
        if row is None:
            raise Reject(404, "unknown_proposal")
        copy = self.db.copy(row["project_id"], include_deleted=True)
        head = copy["head_revision"] if copy and not copy["deleted_at"] else None
        detail = row["detail"]
        status = row["status"]
        diff, truncated = None, False
        changed = detail.get("changed_files", []) if status in ("ready", "kept") else []
        if status == "ready" and self._workspace(proposal_id).is_dir():
            scan = self._scan(row)
            changed = scan["changed_files"]
            diff = unified_diff(scan["base_files"], scan["files"], changed)
        elif status == "kept" and detail.get("kept_revision"):
            starter = self.db.starter(self.projects.spec.starter_id)
            diff = self.projects._repo(row["project_id"]).diff(
                row["base_revision"], detail["kept_revision"], starter["file_allowlist"])
        if diff is not None and len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
            diff = diff.encode("utf-8")[:MAX_DIFF_BYTES].decode("utf-8", "ignore")
            truncated = True
        alias = detail.get("model_alias")
        applied = detail.get("system_into_user")
        return {
            "proposal_id": proposal_id, "project_id": row["project_id"], "status": status,
            "base_revision": row["base_revision"], "head_revision": head,
            "stale": head is not None and head != row["base_revision"],
            "changed_files": changed,
            "outside_allowlist": detail.get("outside_allowlist", []) if status != "failed" else [],
            "diff": diff, "truncated": truncated,
            "agent": {"name": AGENT_NAME, "version": detail.get("agent_version"),
                      "model_alias": alias},
            "mode": row["mode"],
            "disclosure": {"mode": row["mode"], "route": "broker", "model_alias": alias,
                           "data_scope": detail.get("data_scope", list(DATA_SCOPE)),
                           "upstream": detail.get("upstream"),
                           "system_into_user": applied,
                           "system_into_user_configured":
                               detail.get("system_into_user_configured"),
                           "note": SYSTEM_INTO_USER_NOTE if applied is True else None},
            "usage": detail.get("usage"),
            "error_code": detail.get("error_code") if status == "failed" else None,
            "kept_revision": detail.get("kept_revision"),
            "worktree_updated": detail.get("worktree_updated"),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    # -- keep --
    def keep(self, proposal_id: str, body: object) -> tuple[int, dict[str, Any]]:
        req = _strict(body, {"base_revision"})
        base = req["base_revision"]
        if not isinstance(base, str) or not SHA_RE.match(base):
            raise Reject(400, "invalid_base_revision")
        svc = self.projects
        with svc._lock:
            row = self.db.proposal(proposal_id) if PROPOSAL_ID_RE.match(proposal_id) else None
            if row is None:
                raise Reject(404, "unknown_proposal")
            if row["status"] != "ready":
                raise Reject(409, "proposal_not_ready", proposal_status=row["status"])
            project_id = row["project_id"]
            copy = svc._copy(project_id)
            head = copy["head_revision"]
            if base != head or row["base_revision"] != head:  # compare-and-keep: no write
                raise Reject(409, "stale_base", head_revision=head,
                             changed_since=self._changed_since(project_id, row["base_revision"],
                                                               head))
            scan = self._scan(row)
            if not scan["changed_files"]:
                raise Reject(409, "nothing_to_keep")
            files = dict(scan["base_files"])
            for path in scan["changed_files"]:
                if path in scan["files"]:
                    files[path] = scan["files"][path]
                else:
                    files.pop(path, None)
            dirty = svc.working_state(copy)["dirty"]
            repo = svc._repo(project_id)
            try:
                forge_head = svc.forge.wait_branch_head(LEARNER_ORG, project_id, head,
                                                        timeout=5.0)
                starter_head = svc.forge.branch_head(STARTER_ORG, copy["starter_id"])
            except ForgeUnavailable:
                raise Reject(503, "forge_unavailable") from None
            except ForgeError:
                raise Reject(502, "forge_error") from None
            if forge_head != head:
                raise Reject(409, "forge_head_mismatch", head_revision=head)
            head_tree = repo.read_tree(head)
            files[BRIEF_PATH] = head_tree[BRIEF_PATH]  # the ledger's brief, never the agent's
            _, tree = repo.commit_files(files, parent=head,
                                        message=f"Keep proposal {proposal_id}")
            sha = repo.text("commit-tree", tree, "-p", head, "-m",
                            f"Keep proposal {proposal_id} (opencode via Studio)",
                            extra_env=KEEP_AUTHOR, action="commit-tree")
            try:
                repo.push(svc.forge.git_remote(LEARNER_ORG, project_id), sha, "refs/heads/main",
                          svc.forge.git_auth_env())
            except GitError:
                raise Reject(502, "push_failed") from None
            repo.update_ref("refs/heads/main", sha)
            snapshot = svc._write_snapshot(project_id, sha, files)
            brief_snapshot = self.db.revision(project_id, head)["brief_snapshot_id"]  # type: ignore
            self.db.add_revision(
                project_id=project_id, expected_head=head, new_brief=None,
                revision={"sha": sha, "parent_sha": head, "tree_sha": tree,
                          "brief_snapshot_id": brief_snapshot,
                          "starter_head_at_save": starter_head, "author": "opencode-keep",
                          "snapshot_path": snapshot})
            if not dirty:
                for path in scan["changed_files"]:
                    if path in files:
                        svc._write_worktree_file(project_id, path, files[path])
                    else:
                        (svc._worktree(project_id) / path).unlink(missing_ok=True)
            self._append(proposal_id, "kept", {
                "kept_revision": sha, "base_revision": head, "worktree_updated": not dirty,
                "changed_files": scan["changed_files"],
                "outside_allowlist": scan["outside_allowlist"]})
            _rmtree(self._workspace(proposal_id))
            return 201, {"proposal_id": proposal_id, "revision": sha, "parent": head,
                         "worktree_updated": not dirty}

    # -- discard / cancel --
    def discard(self, proposal_id: str, body: object) -> tuple[int, dict[str, Any]]:
        _strict(body, set())
        with self.projects._lock:
            row = self.db.proposal(proposal_id) if PROPOSAL_ID_RE.match(proposal_id) else None
            if row is None:
                raise Reject(404, "unknown_proposal")
            if row["status"] not in ("running", "ready", "failed"):
                raise Reject(409, "proposal_not_open", proposal_status=row["status"])
            self._stop_run(proposal_id)
            self._append(proposal_id, "discarded", {"discarded_from": row["status"]})
            _rmtree(self._workspace(proposal_id))
            return 200, {"proposal_id": proposal_id, "status": "discarded"}

    def _stop_run(self, proposal_id: str) -> None:
        with self._lock:
            cancel = self._cancel.get(proposal_id)
            thread = self._threads.get(proposal_id)
        if cancel is not None:
            cancel.set()
        if self.agent is not None:
            self.agent.stop(proposal_id)
        if thread is not None:
            thread.join(15)

    def on_project_deleted(self, project_id: str) -> int:
        """Called after a confirmed project deletion: close and remove its open proposals."""
        closed = 0
        for status in ("running", "ready", "failed"):
            for proposal_id in self.db.proposals_in(status, project_id):
                self._stop_run(proposal_id)
                if self._append(proposal_id, "discarded", {"discarded_from": status,
                                                           "reason": "project_deleted"}):
                    closed += 1
                _rmtree(self._workspace(proposal_id))
        return closed

    def open_count(self, project_id: str) -> int:
        return sum(len(self.db.proposals_in(s, project_id)) for s in ("running", "ready",
                                                                        "failed"))

    # -- work tree staleness after a keep (contracts §17 ``working.stale_base``) --
    def stale_worktree(self, project_id: str) -> dict[str, Any] | None:
        return self.db.stale_worktree(project_id)

    def check_save(self, project_id: str) -> None:
        """First save after a keep that could not update a dirty work tree: 409 with the
        comparison (files the kept proposal changed); acknowledged, so the next save proceeds."""
        stale = self.db.stale_worktree(project_id)
        copy = self.db.copy(project_id)
        if stale is None or copy is None:
            return
        self.db.ack_stale_worktree(project_id, stale["kept_revision"])
        raise Reject(409, "stale_base", head_revision=copy["head_revision"],
                     changed_since=stale["changed_files"], reason="proposal_kept",
                     proposal_id=stale["proposal_id"])
