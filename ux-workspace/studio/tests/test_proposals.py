"""OpenCode proposal tests against a fake OpenCode server and the real broker (T-C06; contracts
§17, §9, §16).

No network: the OpenCode binary is ``fake_opencode.py`` (the 2.3.2 serve routes the supervisor
uses), the broker is the real ``broker_service.py`` (``live_broker.LiveBroker``: real admin API,
real model port, real ledger) in front of a loopback fake ``lab-vllm`` upstream, and Forgejo is
the fake from ``test_projects`` with real bare Git repositories. The supervisor
(``opencode/supervisor.py``) runs in-process and really spawns one ``serve`` process per
proposal. The supervisor-only tests put a plain loopback recorder on the model port instead, to
see the headers the agent sends.

Run from the repository root:
    workshops/040-personal-agent-multilora/.venv/Scripts/python.exe -m pytest ux-workspace/studio/tests -q -k proposal
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

STUDIO = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for _p in (STUDIO / "projects", STUDIO / "control", STUDIO / "opencode", TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import project_service
import proposals as PR
import service_auth as SA
import supervisor as SUP
from live_broker import SIU_ALIAS, UPSTREAM, LiveBroker
from studio_testlib import FakeUpstream, Running, request
from test_projects import NEW_HEADING, Env

import projects as P

FAKE_OPENCODE = TESTS / "fake_opencode.py"
TEMPLATE = STUDIO / "opencode" / "opencode.json"
ALIAS = SIU_ALIAS
AGENT_HEADING = b'<h1 id="review-heading">Agent heading</h1>'


# ---- fixtures --------------------------------------------------------------------------------

class Agents:
    """The real supervisor around fake OpenCode; its model port is the real broker (``live``)
    or, for the supervisor-only tests, a plain recorder."""

    def __init__(self, tmp: Path, live: bool) -> None:
        self.broker = LiveBroker(tmp / "broker") if live else None
        self.recorder = None if live else FakeUpstream()
        self.workspace_root = tmp / "agent-workspace"
        self.workspace_root.mkdir(parents=True)
        self.sconfig = SUP.SupervisorConfig(
            workspace_root=self.workspace_root, state_root=tmp / "opencode-state",
            secret_dir=tmp / "opencode-secret", template=TEMPLATE,
            command=(sys.executable, str(FAKE_OPENCODE)), broker_model_url=self.model_url,
            expected_version="2.3.2-fake", ready_timeout=20.0)
        self.supervisor = SUP.Supervisor(self.sconfig)
        self.supervisor.startup()
        tokens = SA.InboundTokens("opencode", SA.token_files("opencode", self.sconfig.secret_dir))
        tokens.ensure()
        self.sup_tokens = {c: p.read_text(encoding="utf-8") for c, p in tokens.files.items()}
        self.sup_token_file = tokens.files["projects"]
        self.running = Running(SUP.make_server(self.supervisor, tokens, "127.0.0.1", 0))
        self.authorization_id: str | None = None

    @property
    def model_url(self) -> str:
        if self.broker is not None:
            return self.broker.model_url
        assert self.recorder is not None
        return f"{self.recorder.url}/v1"

    def grant(self, project_id: str | None = None) -> str:
        assert self.broker is not None
        self.authorization_id = self.broker.grant("opencode", ALIAS,
                                                  project_id)["authorization_id"]
        return self.authorization_id

    def revoke(self) -> None:
        assert self.broker is not None and self.authorization_id is not None
        self.broker.revoke(self.authorization_id)

    def model_calls(self) -> list[dict[str, Any]]:
        """Upstream chat calls (live) or the recorder's chat requests (supervisor tests)."""
        if self.broker is not None:
            return self.broker.model.chats
        assert self.recorder is not None
        return [c for c in self.recorder.calls if c["path"] == "/v1/chat/completions"]

    def sup(self, method: str, path: str, body: Any = None,
            token: str | None = None) -> tuple[int, Any]:
        headers = {SA.SERVICE_TOKEN_HEADER: token or self.sup_tokens["projects"]}
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, payload, _ = request(self.running.port, method, path, headers=headers, body=body)
        return status, payload

    def close(self) -> None:
        self.running.stop()
        self.supervisor.shutdown()
        if self.broker is not None:
            self.broker.close()
        if self.recorder is not None:
            self.recorder.stop()


class ProposalEnv(Env):
    """``test_projects.Env`` plus the proposal driver wired to ``Agents`` (live broker)."""

    def __init__(self, tmp: Path, agents: Agents) -> None:
        self.agents = agents
        super().__init__(tmp)

    @property
    def broker(self) -> LiveBroker:
        assert self.agents.broker is not None
        return self.agents.broker

    def start(self) -> None:
        tokens = SA.InboundTokens("projects", SA.token_files("projects", self.secret_dir))
        tokens.ensure()
        self.tokens = {c: p.read_text(encoding="utf-8") for c, p in tokens.files.items()}
        self.service = P.ProjectsService(
            config=self.pconfig, forge=P.ForgeClient(self.fconfig), notifier=self.notifier,
            chown=lambda path, uid, gid: self.chowned.append((path, uid, gid)))
        self.service.startup()
        broker = self.broker
        self.proposals = PR.ProposalService(
            projects=self.service,
            broker=PR.BrokerClient(broker.admin_url, broker.token_file("projects"),
                                   model_url=broker.model_url),
            agent=PR.AgentClient(f"http://127.0.0.1:{self.agents.running.port}",
                                 self.agents.sup_token_file),
            config=PR.ProposalConfig(workspace_root=self.agents.workspace_root,
                                     run_timeout=30.0, poll_interval=0.05, auth_check_every=2))
        self.proposals.startup()
        server = project_service.make_server(self.service, tokens, "127.0.0.1", 0,
                                             proposals=self.proposals)
        self.running = Running(server, self.service)

    def stop_service(self) -> None:
        if self.running:
            self.proposals.shutdown()
        super().stop_service()

    # -- proposal helpers --
    def propose(self, project_id: str, base: str, prompt: str = "change the heading",
                key: str | None = None) -> tuple[int, Any]:
        status, payload, _ = self.call("POST", f"/v1/projects/{project_id}/proposals",
                                       {"base_revision": base, "prompt": prompt}, key=key)
        return status, payload

    def proposal(self, proposal_id: str) -> dict[str, Any]:
        status, payload, _ = self.call("GET", f"/v1/proposals/{proposal_id}")
        assert status == 200, payload
        return payload

    def wait(self, proposal_id: str, *states: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            payload = self.proposal(proposal_id)
            if payload["status"] in states:
                return payload
            assert time.monotonic() < deadline, payload
            time.sleep(0.05)

    def wait_model_call(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while not self.agents.model_calls():
            assert time.monotonic() < deadline
            time.sleep(0.05)

    def head(self, project_id: str) -> str:
        return self.service.db.copy(project_id)["head_revision"]

    def tree_bytes(self, root: Path) -> dict[str, bytes]:
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def agents(tmp_path: Path) -> Iterator[Agents]:
    a = Agents(tmp_path / "agents", live=False)
    yield a
    a.close()


@pytest.fixture
def penv(tmp_path: Path) -> Iterator[ProposalEnv]:
    """Projects service + proposal driver + real broker, with an active opencode grant."""
    agents = Agents(tmp_path / "agents", live=True)
    agents.grant()
    (tmp_path / "projects").mkdir()
    e = ProposalEnv(tmp_path / "projects", agents)
    yield e
    e.close()
    agents.close()


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)
        if not handle:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# ---- OpenCode config (T-C10) ------------------------------------------------------------------

def test_opencode_config_is_update_disabled_and_broker_only() -> None:
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    assert template["update"] == "disable"
    assert template["share"] == "disabled"
    assert list(template["providers"]) == ["studio-broker"]
    assert template["providers"]["studio-broker"]["settings"] == {
        "baseURL": "http://broker:4100/v1"}
    assert template["providers"]["studio-broker"]["env"] == ["STUDIO_BROKER_TOKEN"]
    assert template["websearch"] is False and template["plugins"] == []
    assert "mcp" not in template or not template["mcp"].get("servers")
    rules = template["permissions"]
    assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"}
    denied = {(r["action"], r["resource"]) for r in rules if r["effect"] == "deny"}
    assert ("edit", ".aetherworks/*") in denied and ("edit", ".git/*") in denied
    assert not any(r["effect"] == "ask" for r in rules)  # nobody answers in serve mode
    allowed = {r["action"] for r in rules if r["effect"] == "allow"}
    assert allowed <= {"read", "edit", "glob", "grep"}

    rendered = SUP.render_config(template, alias=ALIAS, model_url="http://broker:4100/v1")
    assert rendered["model"] == f"studio-broker/{ALIAS}"
    assert list(rendered["providers"]["studio-broker"]["models"]) == [ALIAS]
    assert "apiKey" not in json.dumps(rendered)  # the token travels only in the env
    assert set(rendered["providers"]["studio-broker"]["settings"]) == {"baseURL"}
    with pytest.raises(ValueError):
        SUP.render_config(template, alias="bad#alias", model_url="http://broker:4100/v1")


# ---- supervisor: one serve process per proposal (T-C10) ---------------------------------------

def _workspace(agents: Agents, proposal_id: str) -> Path:
    ws = agents.workspace_root / proposal_id
    ws.mkdir()
    (ws / "index.html").write_bytes(b'<h1 id="review-heading">Review panel</h1>\n')
    return ws


def test_supervisor_one_serve_per_proposal(agents: Agents) -> None:
    pids, homes = {}, {}
    for n, pid in enumerate(("prp-00000000000a", "prp-00000000000b")):
        ws = _workspace(agents, pid)
        status, payload = agents.sup("POST", f"/v1/proposals/{pid}/start", {
            "broker_token": f"brk-token-{n}-abcdefgh", "model_alias": ALIAS,
            "model_url": agents.model_url, "prompt": "change the heading"})
        assert status == 201, payload
        assert payload["version"] == "2.3.2-fake" and payload["session_id"].startswith("ses_")
        pids[pid] = payload["pid"]
        homes[pid] = agents.sconfig.state_root / pid
        assert homes[pid].is_dir()
        deadline = time.monotonic() + 20
        while (st := agents.sup("GET", f"/v1/proposals/{pid}")[1])["state"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert st["state"] == "succeeded", st
        assert AGENT_HEADING in (ws / "index.html").read_bytes()
    assert len(set(pids.values())) == 2  # one process each
    calls = agents.model_calls()
    assert [c["headers"]["Authorization"] for c in calls] == [
        "Bearer brk-token-0-abcdefgh", "Bearer brk-token-1-abcdefgh"]
    for call, pid in zip(calls, pids, strict=True):
        ws = (agents.workspace_root / pid).resolve()
        assert Path(call["headers"]["X-Fake-Cwd"]).resolve() == ws
        assert Path(call["headers"]["X-Fake-Location"]).resolve() == ws
    for pid, os_pid in pids.items():
        status, payload = agents.sup("POST", f"/v1/proposals/{pid}/stop", {})
        assert status == 200 and payload["stopped"] is True
        deadline = time.monotonic() + 10
        while _alive(os_pid):
            assert time.monotonic() < deadline, "serve process survived stop"
            time.sleep(0.05)
        assert not homes[pid].exists()  # per-proposal home/config removed
        assert agents.sup("GET", f"/v1/proposals/{pid}")[1]["state"] == "stopped"


def test_supervisor_refuses_unsafe_starts(agents: Agents) -> None:
    _workspace(agents, "prp-00000000000c")
    base = {"broker_token": "brk-token-abcdefgh", "model_alias": ALIAS,
            "model_url": agents.model_url, "prompt": "p"}
    status, payload = agents.sup("POST", "/v1/proposals/prp-00000000000c/start",
                                 {**base, "model_url": "http://example.invalid/v1"})
    assert (status, payload["error"]) == (400, "model_url_not_allowed")
    status, payload = agents.sup("POST", "/v1/proposals/prp-00000000000d/start", base)
    assert (status, payload["error"]) == (404, "workspace_missing")
    status, payload = agents.sup("POST", "/v1/proposals/prp-00000000000c/start",
                                 {**base, "extra": 1})
    assert (status, payload["error"]) == (400, "unknown_field")
    status, _ = agents.sup("POST", "/v1/proposals/prp-00000000000c/start", base,
                           token="not-the-projects-token-at-all")
    assert status == 401
    status, _ = agents.sup("POST", "/v1/proposals/..%2Fx/start", base)
    assert status == 404
    assert agents.model_calls() == []


# ---- projects service: proposal flow (T-C06 / T-C11) ------------------------------------------

def test_proposal_ready_with_allowlisted_diff(penv: ProposalEnv) -> None:
    copy = penv.create()
    other = penv.create("Copy B")
    pid_, head = copy["project_id"], copy["head_revision"]
    before = penv.tree_bytes(penv.worktree(pid_))
    status, payload = penv.propose(pid_, head, "Change the review heading to Agent heading")
    assert status == 202, payload
    assert payload["status"] == "running" and payload["proposal_id"].startswith("prp-")
    proposal = penv.wait(payload["proposal_id"], "ready", "failed")
    assert proposal["status"] == "ready", proposal
    assert proposal["base_revision"] == head and proposal["stale"] is False
    assert proposal["changed_files"] == ["index.html"]
    assert proposal["outside_allowlist"] == []
    added = [ln for ln in proposal["diff"].splitlines() if ln.startswith("+")]
    assert any('<h1 id="review-heading">Agent heading</h1>' in ln for ln in added)
    assert proposal["agent"] == {"name": "opencode", "version": "2.3.2-fake",
                                 "model_alias": ALIAS}
    assert proposal["mode"] == "live"
    assert proposal["disclosure"]["system_into_user"] is True       # applied to the call
    assert proposal["disclosure"]["system_into_user_configured"] is True
    assert proposal["disclosure"]["upstream"] == UPSTREAM
    assert proposal["disclosure"]["note"] == PR.SYSTEM_INTO_USER_NOTE
    assert proposal["usage"] == {"model_requests": 1, "prompt_tokens": 11,
                                 "completion_tokens": 7}
    # broker: the agent's active authorization read, one token for this proposal (its use),
    # the use ended after the run; the use record is the evidence above
    prp = payload["proposal_id"]
    lau = penv.agents.authorization_id
    polls = ("GET", f"/v1/live/authorizations/{lau}")  # the revoke watch, timing-dependent
    assert [c for c in penv.broker.admin_paths("projects") if c != polls] == [
        ("GET", "/v1/live/agents/opencode"),
        ("POST", f"/v1/live/authorizations/{lau}/tokens"),
        ("POST", f"/v1/live/uses/{prp}/end"),
        ("GET", f"/v1/live/uses/{prp}")]
    use = penv.broker.use(prp)
    assert (use["use_kind"], use["agent"], use["authorization_id"], use["upstream"]) == (
        "proposal", "opencode", lau, UPSTREAM)
    assert use["active_token"] is False and len(use["items"]) == 1
    # the upstream saw the alias's model with the system message moved into the user message;
    # the serve process is stopped
    (call,) = penv.agents.model_calls()
    assert call["model"] == "org/model-siu"
    assert [m["role"] for m in call["messages"]] == ["user"]
    assert penv.agents.supervisor.active() == []
    # nothing else moved
    assert penv.head(pid_) == head
    assert penv.tree_bytes(penv.worktree(pid_)) == before
    assert penv.head(other["project_id"]) == other["head_revision"]
    # the ledger record carries mode and disclosure, never the prompt text
    row = penv.rows("SELECT * FROM proposals WHERE proposal_id = ?",
                    (payload["proposal_id"],))[0]
    assert row["mode"] == "live" and row["agent"] == "opencode"
    dumped = json.dumps(penv.rows("SELECT * FROM proposal_events"))
    assert "Agent heading" not in json.dumps(row) and "Change the review" not in dumped
    assert '"token"' not in dumped and '"broker_token"' not in dumped


def test_create_requires_head_base_and_valid_body(penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    penv.edit_heading(pid_)
    status, saved = penv.save(pid_, head)
    assert status == 201
    status, payload = penv.propose(pid_, head)
    assert (status, payload["error"]) == (409, "stale_base")
    assert payload["head_revision"] == saved["revision"]
    status, payload = penv.propose(pid_, saved["revision"], "x" * 4001)
    assert (status, payload["error"]) == (400, "invalid_prompt")
    status, payload, _ = penv.call("POST", f"/v1/projects/{pid_}/proposals",
                                   {"base_revision": saved["revision"], "prompt": "p",
                                    "model": "other"})
    assert (status, payload["error"]) == (400, "unknown_field")
    assert penv.broker.use_rows() == 0 and penv.broker.admin_paths("projects") == []
    assert penv.rows("SELECT * FROM proposals") == []


def test_not_authorized_or_broker_down_fails_without_fallback(penv: ProposalEnv) -> None:
    copy = penv.create()
    penv.agents.revoke()
    status, payload = penv.propose(copy["project_id"], copy["head_revision"])
    assert (status, payload["error"]) == (409, "live_not_authorized")
    # an authorization bound to another project does not cover this one
    penv.agents.grant(project_id="prj-0123456789ab")
    status, payload = penv.propose(copy["project_id"], copy["head_revision"])
    assert (status, payload["error"]) == (409, "live_not_authorized")
    assert penv.broker.use_rows() == 0
    penv.broker.close()
    status, payload = penv.propose(copy["project_id"], copy["head_revision"])
    assert (status, payload["error"]) == (503, "broker_unavailable")
    assert penv.rows("SELECT * FROM proposals") == []
    assert penv.agents.model_calls() == [] and penv.agents.supervisor.active() == []
    assert list(penv.agents.workspace_root.iterdir()) == []


def test_outside_allowlist_and_protected_files_are_reported_never_kept(
        penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    status, payload = penv.propose(pid_, head, "[[fake:outside]] change the heading")
    assert status == 202
    proposal = penv.wait(payload["proposal_id"], "ready", "failed")
    assert proposal["status"] == "ready", proposal
    assert proposal["changed_files"] == ["index.html"]
    outside = {(o["path"], o["problem"]) for o in proposal["outside_allowlist"]}
    assert (".aetherworks/brief.json", "protected") in outside
    assert ("notes.txt", "not_allowlisted") in outside
    assert (".git", "git_entry") in outside
    assert "notes.txt" not in proposal["diff"] and "rewritten" not in proposal["diff"]
    status, kept, _ = penv.call("POST", f"/v1/proposals/{payload['proposal_id']}/keep",
                                {"base_revision": head})
    assert status == 201, kept
    repo = penv.service._repo(pid_)
    files = repo.read_tree(kept["revision"])
    assert "notes.txt" not in files and not any(p.startswith(".git") for p in files)
    assert files[P.BRIEF_PATH] == repo.read_tree(head)[P.BRIEF_PATH]  # written by projects
    assert AGENT_HEADING in files["index.html"]


def test_keep_creates_revision_and_updates_clean_worktree(penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    status, payload = penv.propose(pid_, head)
    prp = payload["proposal_id"]
    penv.wait(prp, "ready")
    status, kept, _ = penv.call("POST", f"/v1/proposals/{prp}/keep", {"base_revision": head})
    assert status == 201, kept
    rev = kept["revision"]
    assert kept["parent"] == head and kept["worktree_updated"] is True
    assert penv.head(pid_) == rev
    assert penv.fake.head("learners", pid_) == rev
    revs = penv.call("GET", f"/v1/projects/{pid_}")[1]["revisions"]
    assert revs[0]["sha"] == rev and revs[0]["author"] == "opencode-keep"
    author = penv.service._repo(pid_).text("log", "-1", "--format=%an", rev)
    assert author == "opencode via Studio"
    snapshot = penv.pconfig.snapshot_root / pid_ / rev / "index.html"
    assert AGENT_HEADING in snapshot.read_bytes()
    assert AGENT_HEADING in (penv.worktree(pid_) / "index.html").read_bytes()
    assert not (penv.agents.workspace_root / prp).exists()
    proposal = penv.proposal(prp)
    assert proposal["status"] == "kept" and proposal["kept_revision"] == rev
    status, again, _ = penv.call("POST", f"/v1/proposals/{prp}/keep", {"base_revision": rev})
    assert (status, again["error"]) == (409, "proposal_not_ready")
    detail = penv.call("GET", f"/v1/projects/{pid_}")[1]
    assert detail["working"]["dirty"] is False and detail["working"]["stale_base"] is False


def test_keep_with_unsaved_edits_marks_stale_base(penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    prp = penv.propose(pid_, head)[1]["proposal_id"]
    penv.wait(prp, "ready")
    penv.edit_heading(pid_)  # unsaved learner edit
    learner = penv.tree_bytes(penv.worktree(pid_))
    status, kept, _ = penv.call("POST", f"/v1/proposals/{prp}/keep", {"base_revision": head})
    assert status == 201 and kept["worktree_updated"] is False
    assert penv.tree_bytes(penv.worktree(pid_)) == learner  # never overwritten
    detail = penv.call("GET", f"/v1/projects/{pid_}")[1]
    assert detail["working"]["stale_base"] is True
    status, payload = penv.save(pid_, kept["revision"])
    assert (status, payload["error"]) == (409, "stale_base")
    assert payload["head_revision"] == kept["revision"]
    assert payload["changed_since"] == ["index.html"]
    assert penv.head(pid_) == kept["revision"]  # nothing written
    status, saved = penv.save(pid_, kept["revision"])  # after the fresh comparison
    assert status == 201, saved
    assert penv.call("GET", f"/v1/projects/{pid_}")[1]["working"]["stale_base"] is False


def test_stale_keep_is_409_and_writes_nothing(penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    prp = penv.propose(pid_, head)[1]["proposal_id"]
    penv.wait(prp, "ready")
    penv.edit_heading(pid_, NEW_HEADING)
    status, saved = penv.save(pid_, head)  # manual save in between
    assert status == 201
    revisions = penv.rows("SELECT sha FROM revisions WHERE project_id = ?", (pid_,))
    assert penv.proposal(prp)["stale"] is True
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/keep", {"base_revision": head})
    assert (status, payload["error"]) == (409, "stale_base")
    assert payload["head_revision"] == saved["revision"]
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/keep",
                                   {"base_revision": saved["revision"]})
    assert (status, payload["error"]) == (409, "stale_base")  # proposal base is not head
    assert penv.rows("SELECT sha FROM revisions WHERE project_id = ?", (pid_,)) == revisions
    assert penv.head(pid_) == saved["revision"]
    assert penv.fake.head("learners", pid_) == saved["revision"]
    assert penv.proposal(prp)["status"] == "ready"


def test_discard_leaves_learner_work_tree_intact(penv: ProposalEnv) -> None:
    copy = penv.create()
    other = penv.create("Copy B")
    pid_, head = copy["project_id"], copy["head_revision"]
    penv.edit_heading(pid_, b'<h1 id="review-heading">Unsaved learner text</h1>')
    before = penv.tree_bytes(penv.worktree(pid_))
    other_before = penv.tree_bytes(penv.worktree(other["project_id"]))
    prp = penv.propose(pid_, head)[1]["proposal_id"]
    penv.wait(prp, "ready")
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/discard", {})
    assert status == 200 and payload["status"] == "discarded"
    assert not (penv.agents.workspace_root / prp).exists()
    assert penv.tree_bytes(penv.worktree(pid_)) == before
    assert penv.tree_bytes(penv.worktree(other["project_id"])) == other_before
    assert penv.head(pid_) == head
    assert penv.proposal(prp)["status"] == "discarded"
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/keep", {"base_revision": head})
    assert (status, payload["error"]) == (409, "proposal_not_ready")


def test_discard_cancels_a_running_proposal(penv: ProposalEnv) -> None:
    copy = penv.create()
    prp = penv.propose(copy["project_id"], copy["head_revision"],
                       "[[fake:hang]] wait")[1]["proposal_id"]
    deadline = time.monotonic() + 20
    while not penv.agents.model_calls():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert penv.agents.supervisor.active() == [prp]
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/discard", {})
    assert status == 200 and payload["status"] == "discarded"
    penv.proposals.wait_idle(10)
    assert penv.agents.supervisor.active() == []
    assert penv.proposal(prp)["status"] == "discarded"
    assert not (penv.agents.workspace_root / prp).exists()
    assert ("POST", f"/v1/live/uses/{prp}/end") in penv.broker.admin_paths("projects")
    assert penv.broker.use(prp)["active_token"] is False


def test_end_to_end_grant_proposal_evidence_then_revoke_mid_run(penv: ProposalEnv) -> None:
    """Grant -> proposal (ready, use evidence) -> second proposal -> revoke mid-run -> failed."""
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    lau = penv.agents.authorization_id
    first = penv.propose(pid_, head)[1]["proposal_id"]
    ready = penv.wait(first, "ready", "failed")
    assert ready["status"] == "ready", ready
    evidence = penv.broker.use(first)
    assert (evidence["authorization_id"], evidence["upstream"], evidence["active_token"]) == (
        lau, UPSTREAM, False)
    assert ready["usage"]["model_requests"] == len(evidence["items"]) == 1
    assert ready["disclosure"]["system_into_user"] is (
        evidence["system_into_user"]["applied_calls"] > 0)

    second = penv.propose(pid_, head, "[[fake:hang]] wait")[1]["proposal_id"]
    deadline = time.monotonic() + 20
    while len(penv.agents.model_calls()) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert penv.agents.supervisor.active() == [second]
    penv.agents.revoke()  # the browser's revoke
    proposal = penv.wait(second, "failed", "ready")
    assert proposal["status"] == "failed" and proposal["error_code"] == "authorization_revoked"
    assert proposal["diff"] is None and proposal["changed_files"] == []
    assert penv.agents.supervisor.active() == []
    use = penv.broker.use(second)
    assert use["active_token"] is False and use["authorization_id"] == lau
    assert proposal["usage"]["model_requests"] == len(use["items"]) == 1
    assert proposal["disclosure"]["upstream"] == UPSTREAM
    # a new proposal on the revoked authorization is refused before anything is created
    status, payload = penv.propose(pid_, head)
    assert (status, payload["error"]) == (409, "live_not_authorized")
    assert len(penv.rows("SELECT * FROM proposals")) == 2


def test_provider_failure_fails_without_fallback(penv: ProposalEnv) -> None:
    copy = penv.create()
    penv.broker.model.status = 500  # the broker answers 502 provider_error
    prp = penv.propose(copy["project_id"], copy["head_revision"])[1]["proposal_id"]
    proposal = penv.wait(prp, "failed", "ready")
    assert proposal["status"] == "failed" and proposal["error_code"] == "agent_failed"
    assert proposal["changed_files"] == [] and proposal["diff"] is None
    status, payload, _ = penv.call("POST", f"/v1/proposals/{prp}/keep",
                                   {"base_revision": copy["head_revision"]})
    assert (status, payload["error"]) == (409, "proposal_not_ready")
    assert penv.agents.supervisor.active() == []
    assert [i["error_code"] for i in penv.broker.use(prp)["items"]] == ["upstream_500"]


def test_restart_marks_running_proposal_failed(penv: ProposalEnv) -> None:
    copy = penv.create()
    prp = penv.propose(copy["project_id"], copy["head_revision"],
                       "[[fake:hang]] wait")[1]["proposal_id"]
    penv.wait_model_call()
    penv.restart()
    proposal = penv.proposal(prp)
    assert proposal["status"] == "failed" and proposal["error_code"] == "interrupted"
    assert penv.agents.supervisor.active() == []
    assert penv.broker.use(prp)["active_token"] is False  # the restart ended the use


def test_proposal_scopes_and_ledger_append_only(penv: ProposalEnv) -> None:
    copy = penv.create()
    pid_, head = copy["project_id"], copy["head_revision"]
    status, _, _ = penv.call("POST", f"/v1/projects/{pid_}/proposals",
                             {"base_revision": head, "prompt": "p"}, caller="evaluator")
    assert status == 403
    prp = penv.propose(pid_, head)[1]["proposal_id"]
    penv.wait(prp, "ready")
    status, _, _ = penv.call("GET", f"/v1/proposals/{prp}", caller="connector")
    assert status == 403
    status, payload, _ = penv.call("GET", "/v1/proposals/prp-000000000000")
    assert (status, payload["error"]) == (404, "unknown_proposal")
    conn = penv.service.db.conn
    for sql in ("UPDATE proposals SET mode = 'live'", "DELETE FROM proposals",
                "UPDATE proposal_events SET status = 'kept'", "DELETE FROM proposal_events"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert SA.in_scope("opencode", "projects", "POST", f"/v1/proposals/{prp}/start")
    assert not SA.in_scope("opencode", "control", "POST", f"/v1/proposals/{prp}/start")
