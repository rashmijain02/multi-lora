"""Contract tests for the projects service against a fake Forgejo (T-B03; contracts §10, §11, §14).

Fast: the Forgejo HTTP API is faked (``fake_forgejo.py``) but repositories are real bare Git
repositories reached over ``file://``, so commits, pushes and heads are real. The real pinned
Forgejo is exercised in ``test_forgejo_integration.py``.

Run from the repository root:
    workshops/040-personal-agent-multilora/.venv/Scripts/python.exe -m pytest ux-workspace/studio/tests -q -k projects
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

STUDIO = Path(__file__).resolve().parents[1]
for _p in (STUDIO / "projects", STUDIO / "control", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import project_ledger as PL
import project_service
import service_auth as SA
from fake_forgejo import FORGE_TOKEN, FakeForgejo, plain_git
from forge_client import ForgeClient, ForgeConfig
from gitops import GitError, Repo
from studio_testlib import Running, request

import projects as P

STARTER_DIR = STUDIO / "starters" / "review-panel"
NEW_HEADING = b'<h1 id="review-heading">Escalation review</h1>'
OLD_HEADING = b'<h1 id="review-heading">Review panel</h1>'


class RecordingNotifier:
    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.ok = True

    def notify_deleted(self, project_id: str) -> bool:
        self.deleted.append(project_id)
        return self.ok


class Env:
    """One projects service (HTTP, ephemeral port) wired to a fake Forgejo in tmp dirs."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.fake = FakeForgejo(tmp / "forge").start()
        secret = tmp / "forge-secret"
        secret.mkdir()
        (secret / "projects-token").write_text(FORGE_TOKEN, encoding="utf-8")
        self.pconfig = P.ProjectsConfig(
            state_db=tmp / "project-state" / "projects.sqlite3",
            git_root=tmp / "project-git", worktree_root=tmp / "learner-projects",
            snapshot_root=tmp / "revision-snapshots", worktree_owner=(1000, 1000))
        self.fconfig = ForgeConfig(base_url=self.fake.url, token_file=secret / "projects-token",
                                   git_base_url=self.fake.git_base_url)
        self.secret_dir = tmp / "projects-secret"
        self.chowned: list[tuple[str, int, int]] = []
        self.notifier = RecordingNotifier()
        self.now: datetime | None = None
        self.running: Running | None = None
        self.start()

    def start(self) -> None:
        tokens = SA.InboundTokens("projects", SA.token_files("projects", self.secret_dir))
        tokens.ensure()
        self.tokens = {c: p.read_text(encoding="utf-8") for c, p in tokens.files.items()}
        self.service = P.ProjectsService(
            config=self.pconfig, forge=ForgeClient(self.fconfig), notifier=self.notifier,
            chown=lambda path, uid, gid: self.chowned.append((path, uid, gid)),
            clock=lambda: self.now or datetime.now(UTC))
        self.service.startup()
        server = project_service.make_server(self.service, tokens, "127.0.0.1", 0)
        self.running = Running(server, self.service)

    def restart(self) -> None:
        self.stop_service()
        self.start()

    def stop_service(self) -> None:
        if self.running:
            self.running.stop()
            self.running = None
            self.service.db.close()

    def close(self) -> None:
        self.stop_service()
        self.fake.stop()

    # -- HTTP helpers --
    def call(self, method: str, path: str, body: Any = None, *, key: str | None = None,
             caller: str = "control") -> tuple[int, Any, dict[str, str]]:
        headers = {SA.SERVICE_TOKEN_HEADER: self.tokens[caller]}
        if method == "POST":
            headers["Content-Type"] = "application/json"
            headers["Idempotency-Key"] = key or f"key-{os.urandom(6).hex()}"
            if body is None:
                body = {}
        assert self.running is not None
        return request(self.running.port, method, path, headers=headers, body=body)

    def create(self, name: str = "Copy A", brief: str = "change the review heading",
               criteria: list[str] | None = None) -> dict[str, Any]:
        status, payload, _ = self.call("POST", "/v1/projects", {
            "starter_id": "review-panel", "display_name": name, "brief": brief,
            "criteria": criteria or ["the copy shows the new title; the starter does not"]})
        assert status == 201, payload
        return payload

    def worktree(self, project_id: str) -> Path:
        return self.pconfig.worktree_root / project_id

    def edit_heading(self, project_id: str, heading: bytes = NEW_HEADING) -> None:
        index = self.worktree(project_id) / "index.html"
        index.write_bytes(index.read_bytes().replace(OLD_HEADING, heading))

    def save(self, project_id: str, base: str, **extra: Any) -> tuple[int, Any]:
        status, payload, _ = self.call("POST", f"/v1/projects/{project_id}/revisions",
                                       {"base_revision": base, **extra})
        return status, payload

    def rows(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        return self.service.db._all(sql, args)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    e = Env(tmp_path)
    yield e
    e.close()


def starter_commit() -> str:
    return P.compute_starter_commit(STARTER_DIR)


# ---- starter seeding (T-B13) -----------------------------------------------------------------

def test_starter_seeded_archived_and_reproducible(env: Env) -> None:
    expected = starter_commit()
    assert env.fake.head("starters", "review-panel") == expected
    assert env.fake.repos[("starters", "review-panel")]["archived"] is True
    rules = env.fake.repos[("starters", "review-panel")]["protections"]
    assert rules["main"]["push_whitelist_usernames"] == ["studio-projects"]
    row = env.service.db.starter("review-panel")
    assert row["starter_commit"] == expected
    assert row["file_allowlist"] == ["LICENSE", "index.html", "panel.js", "starter.json",
                                     "styles.css"]
    snap = env.pconfig.snapshot_root / "starters" / "review-panel" / expected
    assert (snap / "index.html").read_bytes() == (STARTER_DIR / "index.html").read_bytes() \
        .replace(b"\r\n", b"\n")
    assert (snap / "starter.json").is_file()
    status, payload, _ = env.call("GET", "/v1/starters")
    assert status == 200
    assert payload == [{"starter_id": "review-panel", "title": "Review panel",
                        "starter_commit": expected, "files": row["file_allowlist"],
                        "forge_url": "http://127.0.0.1:8788/starters/review-panel"}]


def test_seeding_is_idempotent_across_restarts(env: Env) -> None:
    before = [c for c in env.fake.calls if c[0] != "GET"]
    env.restart()
    after = [c for c in env.fake.calls if c[0] != "GET"]
    assert after == before  # no create, protect, archive or push the second time
    assert env.service.status()["ready"] is True


def test_status_reports_starter_mismatch(tmp_path: Path) -> None:
    e = Env(tmp_path)
    try:
        commit = starter_commit()
        # Someone moved the (archived) starter head: the service must not touch it.
        gd = e.fake.git_dir("starters", "review-panel")
        tree = plain_git(f"--git-dir={gd}", "rev-parse", f"{commit}^{{tree}}")
        moved = plain_git(f"--git-dir={gd}", "commit-tree", tree, "-p", commit, "-m", "moved")
        plain_git(f"--git-dir={gd}", "update-ref", "refs/heads/main", moved)
        status = e.service.status()
        assert status["ready"] is False and status["code"] == "starter_changed"
        e.restart()
        assert e.fake.head("starters", "review-panel") == moved  # never overwritten
        code, payload, _ = e.call("POST", "/v1/projects", {
            "starter_id": "review-panel", "display_name": "X", "brief": "b", "criteria": ["c"]})
        assert (code, payload["error"]) == (503, "starter_mismatch")
        assert not [r for r in e.fake.repos if r[0] == "learners"]
    finally:
        e.close()


# ---- create copy (T-B15) -----------------------------------------------------------------------

def test_create_copy_provenance_brief_and_protection(env: Env) -> None:
    commit = starter_commit()
    copy = env.create()
    pid = copy["project_id"]
    assert P.PROJECT_ID_RE.match(pid)
    assert copy["repo"] == f"learners/{pid}" and copy["starter_id"] == "review-panel"
    assert copy["starter_commit"] == commit
    assert copy["brief"] == "change the review heading"
    assert copy["criteria"] == ["the copy shows the new title; the starter does not"]
    assert copy["forge_url"] == f"http://127.0.0.1:8788/learners/{pid}"
    r0 = copy["head_revision"]
    assert env.fake.head("learners", pid) == r0
    gd = env.fake.git_dir("learners", pid)
    assert plain_git(f"--git-dir={gd}", "rev-parse", f"{r0}^") == commit
    brief_doc = env.fake.file_at("learners", pid, r0, ".aetherworks/brief.json")
    assert json.loads(brief_doc) == {"brief": copy["brief"], "criteria": copy["criteria"]}
    assert brief_doc == P.brief_document(copy["brief"], copy["criteria"])
    rule = env.fake.repos[("learners", pid)]["protections"]["main"]
    assert rule["enable_push"] and rule["enable_push_whitelist"]
    assert rule["push_whitelist_usernames"] == ["studio-projects"] and rule["apply_to_admins"]
    # protected before the first push
    calls = [c for c in env.fake.calls if pid in c[1] and c[0] == "POST"]
    assert calls[0][1].endswith("/learners/repos") or "branch_protections" in calls[-1][1]
    [rev] = env.rows("SELECT * FROM revisions WHERE project_id = ?", (pid,))
    assert rev["author"] == "initial" and rev["parent_sha"] == commit
    assert rev["starter_head_at_save"] == commit
    snap = env.pconfig.snapshot_root / pid / r0
    assert (snap / "index.html").read_bytes() == env.fake.file_at("learners", pid, r0,
                                                                  "index.html")
    assert (snap / ".aetherworks" / "brief.json").read_bytes() == brief_doc
    wt = env.worktree(pid)
    assert sorted(p.name for p in wt.iterdir()) == [".aetherworks", "LICENSE", "index.html",
                                                    "panel.js", "starter.json", "styles.css"]
    assert env.fake.head("starters", "review-panel") == commit  # starter unchanged


def test_worktree_is_shared_with_the_ide_user(env: Env) -> None:
    copy = env.create()
    wt = env.worktree(copy["project_id"])
    chowned = {Path(p) for p, uid, gid in env.chowned if (uid, gid) == (1000, 1000)}
    expected = {wt, wt / ".aetherworks", wt / ".aetherworks" / "brief.json",
                *(wt / n for n in ("LICENSE", "index.html", "panel.js", "starter.json",
                                   "styles.css"))}
    assert expected <= chowned
    assert not any(str(env.pconfig.git_root) in p for p, _, _ in env.chowned)  # .git stays private
    if os.name != "nt":
        assert (wt.stat().st_mode & 0o2775) == 0o2775
        assert ((wt / "index.html").stat().st_mode & 0o664) == 0o664


@pytest.mark.parametrize("change, error", [
    ({"extra": 1}, "unknown_field"),
    ({"display_name": ""}, "invalid_display_name"),
    ({"display_name": "x" * 61}, "invalid_display_name"),
    ({"display_name": "bad\nname"}, "invalid_display_name"),
    ({"brief": "y" * 2001}, "invalid_brief"),
    ({"criteria": []}, "invalid_criteria"),
    ({"criteria": ["c"] * 11}, "invalid_criteria"),
    ({"criteria": ["z" * 301]}, "invalid_criteria"),
])
def test_create_copy_strict_schema(env: Env, change: dict, error: str) -> None:
    body = {"starter_id": "review-panel", "display_name": "Copy", "brief": "b",
            "criteria": ["c"]}
    body.update(change)
    status, payload, _ = env.call("POST", "/v1/projects", body)
    assert (status, payload["error"]) == (400, error)
    assert not [r for r in env.fake.repos if r[0] == "learners"]


def test_create_copy_unknown_starter_and_missing_field(env: Env) -> None:
    status, payload, _ = env.call("POST", "/v1/projects", {
        "starter_id": "nope", "display_name": "C", "brief": "b", "criteria": ["c"]})
    assert (status, payload["error"]) == (404, "unknown_starter")
    status, payload, _ = env.call("POST", "/v1/projects", {"starter_id": "review-panel"})
    assert (status, payload["error"]) == (400, "missing_field")


def test_forge_unavailable_creates_nothing(env: Env) -> None:
    env.fake.fail("POST", r"/api/v1/orgs/learners/repos", 500)
    status, payload, _ = env.call("POST", "/v1/projects", {
        "starter_id": "review-panel", "display_name": "C", "brief": "b", "criteria": ["c"]})
    assert status == 502 and payload["error"] == "forge_error"
    assert env.rows("SELECT * FROM copies") == []
    assert list(env.pconfig.worktree_root.iterdir()) == []
    env.fake.stop()
    status, payload, _ = env.call("POST", "/v1/projects", {
        "starter_id": "review-panel", "display_name": "C", "brief": "b", "criteria": ["c"]})
    assert (status, payload["error"]) == (503, "forge_unavailable")
    assert env.service.status()["code"] == "forge_unavailable"


# ---- save revision (T-B16) -------------------------------------------------------------------

def test_save_revision_records_only_after_push(env: Env) -> None:
    a = env.create("Copy A")
    b = env.create("Copy B", criteria=["a different criterion"])
    b_files = {p.name: p.read_bytes() for p in env.worktree(b["project_id"]).iterdir()
               if p.is_file()}
    pid, r0 = a["project_id"], a["head_revision"]
    env.edit_heading(pid)
    status, detail, _ = env.call("GET", f"/v1/projects/{pid}")
    assert detail["working"] == {"dirty": True, "base_revision": r0,
                                 "changed_files": ["index.html"], "problems": [],
                                 "stale_base": False}
    status, saved = env.save(pid, r0, message="New heading")
    assert status == 201, saved
    r1 = saved["revision"]
    assert saved["parent"] == r0 and len(r1) == 40
    assert saved["brief_hash"] == PL.brief_hash(a["brief"], a["criteria"])
    assert env.fake.head("learners", pid) == r1
    assert NEW_HEADING in env.fake.file_at("learners", pid, r1, "index.html")
    assert (env.pconfig.snapshot_root / pid / r1 / "index.html").read_bytes() == \
        env.fake.file_at("learners", pid, r1, "index.html")
    status, detail, _ = env.call("GET", f"/v1/projects/{pid}")
    assert detail["head_revision"] == r1 and detail["working"]["dirty"] is False
    assert [r["sha"] for r in detail["revisions"]] == [r1, r0]
    assert detail["revisions"][0]["author"] == "learner-save"
    # Copy B and the starter are untouched.
    assert env.fake.head("learners", b["project_id"]) == b["head_revision"]
    assert {p.name: p.read_bytes() for p in env.worktree(b["project_id"]).iterdir()
            if p.is_file()} == b_files
    assert env.fake.head("starters", "review-panel") == starter_commit()


def test_stale_base_is_409_and_writes_nothing(env: Env) -> None:
    copy = env.create()
    pid, r0 = copy["project_id"], copy["head_revision"]
    env.edit_heading(pid)
    _, saved = env.save(pid, r0)
    r1 = saved["revision"]
    env.edit_heading(pid, NEW_HEADING.replace(b"Escalation", b"Second"))
    before = env.rows("SELECT sha FROM revisions WHERE project_id = ?", (pid,))
    status, payload = env.save(pid, r0)
    assert status == 409
    assert payload == {"error": "stale_base", "head_revision": r1, "changed_since": ["index.html"]}
    assert env.fake.head("learners", pid) == r1
    assert env.rows("SELECT sha FROM revisions WHERE project_id = ?", (pid,)) == before
    status, payload = env.save(pid, "0" * 40)
    assert status == 409 and payload["changed_since"] == []


def test_unchanged_save_returns_head(env: Env) -> None:
    copy = env.create()
    status, payload = env.save(copy["project_id"], copy["head_revision"])
    assert (status, payload) == (200, {"revision": copy["head_revision"], "unchanged": True})


def test_brief_change_creates_revision_and_snapshot(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    status, saved = env.save(pid, copy["head_revision"], brief="new brief",
                             criteria=["one", "two"])
    assert status == 201
    assert saved["brief_hash"] == PL.brief_hash("new brief", ["one", "two"])
    doc = env.fake.file_at("learners", pid, saved["revision"], ".aetherworks/brief.json")
    assert doc == P.brief_document("new brief", ["one", "two"])
    assert (env.worktree(pid) / ".aetherworks" / "brief.json").read_bytes() == doc
    status, meta, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{saved['revision']}",
                               caller="evaluator")
    assert meta["brief"] == "new brief" and meta["criteria"] == ["one", "two"]
    status, meta0, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{copy['head_revision']}",
                                caller="evaluator")
    assert meta0["brief"] == copy["brief"]  # earlier snapshot unchanged


def test_learner_edit_of_brief_json_is_ignored(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    (env.worktree(pid) / ".aetherworks" / "brief.json").write_text('{"brief": "forged"}')
    status, payload = env.save(pid, copy["head_revision"])
    assert (status, payload["unchanged"]) == (200, True)


def _symlink(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")


@pytest.mark.parametrize("case", ["symlink", "git_dir", "outside_allowlist", "subdir",
                                  "too_large", "dot_git_file"])
def test_invalid_working_copy_is_422(env: Env, case: str) -> None:
    copy = env.create()
    pid, r0 = copy["project_id"], copy["head_revision"]
    wt = env.worktree(pid)
    env.edit_heading(pid)
    expected: dict[str, str]
    if case == "symlink":
        (wt / "styles.css").unlink()
        _symlink(wt / "index.html", wt / "styles.css")
        expected = {"path": "styles.css", "problem": "symlink"}
    elif case == "git_dir":
        (wt / ".git" / "hooks").mkdir(parents=True)
        (wt / ".git" / "hooks" / "post-commit").write_text("#!/bin/sh\ntouch pwned\n")
        expected = {"path": ".git", "problem": "git_entry"}
    elif case == "dot_git_file":
        (wt / ".git").write_text("gitdir: /elsewhere\n")
        expected = {"path": ".git", "problem": "git_entry"}
    elif case == "outside_allowlist":
        (wt / "evil.html").write_text("<script>1</script>")
        expected = {"path": "evil.html", "problem": "not_allowlisted"}
    elif case == "subdir":
        (wt / "assets").mkdir()
        (wt / "assets" / "x.css").write_text("x")
        expected = {"path": "assets/", "problem": "not_allowlisted"}
    else:
        (wt / "panel.js").write_bytes(b"/" * (P.MAX_FILE_BYTES + 1))
        expected = {"path": "panel.js", "problem": "file_too_large"}
    snapshot_before = sorted(p.name for p in (env.pconfig.snapshot_root / pid).iterdir())
    status, payload = env.save(pid, r0)
    assert status == 422 and payload["error"] == "invalid_working_copy"
    assert expected in payload["problems"]
    assert env.fake.head("learners", pid) == r0
    assert len(env.rows("SELECT sha FROM revisions WHERE project_id = ?", (pid,))) == 1
    assert sorted(p.name for p in (env.pconfig.snapshot_root / pid).iterdir()) == snapshot_before
    assert NEW_HEADING in (wt / "index.html").read_bytes()  # work tree left as the learner had it


def test_total_size_cap() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("a.html", "b.html"):
            (root / name).write_bytes(b"x" * 600)
        _files, problems = P.scan_worktree(root, ["a.html", "b.html"], max_total=1000)
        assert {"path": ".", "problem": "total_too_large"} in problems


def test_git_hooks_never_execute(env: Env, tmp_path: Path) -> None:
    copy = env.create()
    pid = copy["project_id"]
    marker = tmp_path / "hook-ran"
    hook = f"#!/bin/sh\necho ran > '{marker.as_posix()}'\n"
    private = env.pconfig.git_root / f"{pid}.git"
    evil_hooks = tmp_path / "evil-hooks"
    evil_hooks.mkdir()
    for hooks_dir in (private / "hooks", evil_hooks, env.pconfig.git_root / "hooks-empty"):
        hooks_dir.mkdir(exist_ok=True)
        for name in ("pre-commit", "post-commit", "pre-push", "reference-transaction",
                     "post-update", "pre-auto-gc"):
            (hooks_dir / name).write_text(hook, encoding="utf-8")
            os.chmod(hooks_dir / name, 0o755)
    # A planted repository config pointing at hooks must not win either.
    plain_git(f"--git-dir={private}", "config", "core.hooksPath", str(evil_hooks))
    env.service._git_env.prepare()  # the service empties its own hooks dir before use
    env.edit_heading(pid)
    status, saved = env.save(pid, copy["head_revision"])
    assert status == 201, saved
    # A learner-planted .git in the work tree is refused before any git command.
    wt = env.worktree(pid)
    (wt / ".git" / "hooks").mkdir(parents=True)
    (wt / ".git" / "hooks" / "post-commit").write_text(hook)
    env.edit_heading(pid, NEW_HEADING.replace(b"Escalation", b"Third"))
    status, _ = env.save(pid, saved["revision"])
    assert status == 422
    assert not marker.exists()


def test_push_failure_records_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    copy = env.create()
    pid, r0 = copy["project_id"], copy["head_revision"]
    env.edit_heading(pid)

    def refuse(self: Repo, *args: Any, **kwargs: Any) -> None:
        raise GitError("push", 1, "remote rejected")

    monkeypatch.setattr(Repo, "push", refuse)
    status, payload = env.save(pid, r0)
    assert (status, payload["error"]) == (502, "push_failed")
    assert env.fake.head("learners", pid) == r0
    assert len(env.rows("SELECT * FROM revisions WHERE project_id = ?", (pid,))) == 1
    assert len(list((env.pconfig.snapshot_root / pid).iterdir())) == 1
    assert env.service.db.copy(pid)["head_revision"] == r0


def test_forge_head_mismatch_is_refused(env: Env) -> None:
    copy = env.create()
    pid, r0 = copy["project_id"], copy["head_revision"]
    gd = env.fake.git_dir("learners", pid)
    tree = plain_git(f"--git-dir={gd}", "rev-parse", f"{r0}^{{tree}}")
    other = plain_git(f"--git-dir={gd}", "commit-tree", tree, "-p", r0, "-m", "outside")
    plain_git(f"--git-dir={gd}", "update-ref", "refs/heads/main", other)
    env.edit_heading(pid)
    status, payload = env.save(pid, r0)
    assert (status, payload["error"]) == (409, "forge_head_mismatch")
    assert env.fake.head("learners", pid) == other


def test_starter_head_is_frozen_per_revision(env: Env) -> None:
    commit = starter_commit()
    copy = env.create()
    pid = copy["project_id"]
    env.edit_heading(pid)
    _, r1 = env.save(pid, copy["head_revision"])
    gd = env.fake.git_dir("starters", "review-panel")
    tree = plain_git(f"--git-dir={gd}", "rev-parse", f"{commit}^{{tree}}")
    moved = plain_git(f"--git-dir={gd}", "commit-tree", tree, "-p", commit, "-m", "moved")
    plain_git(f"--git-dir={gd}", "update-ref", "refs/heads/main", moved)
    env.edit_heading(pid, NEW_HEADING.replace(b"Escalation", b"Again"))
    (env.worktree(pid) / "index.html").write_bytes(
        (env.worktree(pid) / "index.html").read_bytes().replace(b"Escalation review",
                                                                b"Again review"))
    _, r2 = env.save(pid, r1["revision"])
    _, m1, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r1['revision']}",
                        caller="evaluator")
    _, m2, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r2['revision']}",
                        caller="evaluator")
    assert m1["starter_head_at_save"] == commit and m2["starter_head_at_save"] == moved
    assert m1["starter_head"] == m2["starter_head"] == moved
    assert m1["starter_commit"] == m2["starter_commit"] == commit
    assert m1["is_head"] is False and m2["is_head"] is True
    assert m2["head_revision"] == r2["revision"]
    assert m2["snapshot"] == f"{pid}/{r2['revision']}"


def test_diff_and_preview(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    env.edit_heading(pid)
    _, saved = env.save(pid, copy["head_revision"])
    r1 = saved["revision"]
    status, diff, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r1}/diff?against=parent")
    assert status == 200 and diff["base"] == copy["head_revision"]
    added = [line for line in diff["diff"].splitlines() if line.startswith("+")]
    assert any(NEW_HEADING.decode() in line for line in added) and diff["truncated"] is False
    status, diff, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r1}/diff?against=starter")
    assert diff["base"] == starter_commit() and "brief.json" not in diff["diff"]
    status, payload, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r1}/diff?against=x")
    assert (status, payload["error"]) == (400, "invalid_against")
    status, payload, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{'a' * 40}/diff")
    assert (status, payload["error"]) == (404, "unknown_revision")
    status, payload, _ = env.call("GET", f"/v1/projects/{pid}/revisions/{r1}/preview")
    assert payload == {"preview_url": f"http://127.0.0.1:8790/r/{pid}/{r1}/index.html"}


def test_snapshot_is_atomic(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    real = Path.write_bytes

    def flaky(self: Path, data: bytes) -> int:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", flaky)
    with pytest.raises(OSError):
        env.service._write_snapshot("prj-000000000000", "b" * 40,
                                    {"index.html": b"1", "panel.js": b"2"})
    monkeypatch.setattr(Path, "write_bytes", real)
    root = env.pconfig.snapshot_root
    assert not (root / "prj-000000000000" / ("b" * 40)).exists()
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp-")]
    env.service._write_snapshot("prj-000000000000", "b" * 40, {"index.html": b"1"})
    assert (root / "prj-000000000000" / ("b" * 40) / "index.html").read_bytes() == b"1"


# ---- HTTP contract: tokens, idempotency, methods ---------------------------------------------

def test_service_tokens_and_scopes(env: Env) -> None:
    copy = env.create()
    pid, r0 = copy["project_id"], copy["head_revision"]
    assert env.call("GET", f"/v1/projects/{pid}/revisions/{r0}", caller="evaluator")[0] == 200
    assert env.call("GET", "/v1/starters/review-panel", caller="evaluator")[0] == 200
    assert env.call("GET", f"/v1/projects/{pid}", caller="evaluator")[0] == 403
    assert env.call("POST", "/v1/projects", {}, caller="evaluator")[0] == 403
    assert env.call("GET", f"/v1/projects/{pid}", caller="connector")[0] == 200
    assert env.call("GET", f"/v1/projects/{pid}/revisions/{r0}", caller="connector")[0] == 403
    port = env.running.port
    assert request(port, "GET", "/v1/status")[0] == 401
    assert request(port, "GET", "/v1/status",
                   headers={SA.SERVICE_TOKEN_HEADER: "x" * 40})[0] == 401
    assert request(port, "GET", "/health")[0] == 200
    for caller in ("control", "evaluator", "connector"):
        path = env.secret_dir / caller / f"inbound-token-{caller}"
        assert path.is_file()
        if os.name != "nt":
            assert (path.stat().st_mode & 0o777) == 0o400


def test_methods_and_strictness(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    assert env.call("PUT", f"/v1/projects/{pid}")[0] == 405
    assert env.call("DELETE", f"/v1/projects/{pid}")[0] == 405
    assert env.call("GET", "/v1/nope")[0] == 404
    assert env.call("GET", "/v1/projects/prj-000000000000")[0] == 404
    status, payload, _ = env.call("POST", f"/v1/projects/{pid}/revisions",
                                  {"base_revision": copy["head_revision"], "path": "/etc"})
    assert (status, payload["error"]) == (400, "unknown_field")
    headers = {SA.SERVICE_TOKEN_HEADER: env.tokens["control"], "Content-Type": "text/plain",
               "Idempotency-Key": "abcdefgh"}
    assert request(env.running.port, "POST", "/v1/projects", headers=headers, body="{}")[0] == 415
    headers["Content-Type"] = "application/json"
    headers["Idempotency-Key"] = "bad key!"
    assert request(env.running.port, "POST", "/v1/projects", headers=headers, body="{}")[0] == 400


def test_idempotency_replay_and_conflict(env: Env) -> None:
    body = {"starter_id": "review-panel", "display_name": "Once", "brief": "b",
            "criteria": ["c"]}
    s1, p1, _ = env.call("POST", "/v1/projects", body, key="create-once-1")
    s2, p2, _ = env.call("POST", "/v1/projects", body, key="create-once-1")
    assert s1 == s2 == 201 and p1 == p2
    assert len([r for r in env.fake.repos if r[0] == "learners"]) == 1
    s3, p3, _ = env.call("POST", "/v1/projects", {**body, "display_name": "Twice"},
                         key="create-once-1")
    assert (s3, p3["error"]) == (409, "idempotency_conflict")
    assert len(env.rows("SELECT * FROM copies")) == 1


def test_lists_and_forge_entry(env: Env) -> None:
    a, b = env.create("Copy A"), env.create("Copy B")
    _, payload, _ = env.call("GET", "/v1/projects")
    assert {p["project_id"] for p in payload["projects"]} == {a["project_id"], b["project_id"]}
    _, forge, _ = env.call("GET", "/v1/forge")
    assert forge["web_url"] == "http://127.0.0.1:8788" and forge["learner_user"] == "learner"
    assert set(forge["repos"]) == {"starters/review-panel", a["repo"], b["repo"]}
    assert "password" not in json.dumps(forge) and FORGE_TOKEN not in json.dumps(forge)
    _status, st, _ = env.call("GET", "/v1/status")
    assert st["ready"] is True and st["forge"]["starters_repo_count"] == 1


def test_nothing_secret_in_responses(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    for path in ("/v1/status", "/v1/starters", "/v1/forge", "/v1/projects", f"/v1/projects/{pid}"):
        _, payload, _ = env.call("GET", path)
        text = json.dumps(payload)
        assert FORGE_TOKEN not in text and str(env.tmp) not in text
        assert str(env.tmp).replace("\\", "/") not in text


# ---- deletion (T-B27) ------------------------------------------------------------------------

def test_export_offered_then_confirmed_delete(env: Env, tmp_path: Path) -> None:
    a, b = env.create("Copy A"), env.create("Copy B")
    pid = b["project_id"]
    env.edit_heading(pid)
    _, saved = env.save(pid, b["head_revision"])
    status, prev, _ = env.call("POST", f"/v1/projects/{pid}/delete-preview", {})
    assert status == 200
    assert prev["affected"] == {"repo": b["repo"], "working_copy": f"learner-projects/{pid}",
                                "snapshots": [saved["revision"], b["head_revision"]],
                                "proposals": 0, "runs_bound": None, "checks_bound": None}
    assert prev["export"] == {"offered": True, "required": False,
                              "path": f"projects/{pid}/export"}
    assert "evaluation records" in prev["retained"]
    # Export is offered, not required: take it once and check the bundle opens.
    status, raw, headers = _post_raw(env, f"/v1/projects/{pid}/export")
    assert status == 200 and headers["Content-Type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = set(archive.namelist())
        assert names == {f"{pid}.bundle", "briefs.json"}
        manifest = json.loads(archive.read("briefs.json"))
        bundle = tmp_path / "x.bundle"
        bundle.write_bytes(archive.read(f"{pid}.bundle"))
    assert [r["revision"] for r in manifest["revisions"]] == [b["head_revision"],
                                                              saved["revision"]]
    clone = tmp_path / "clone"
    plain_git("clone", "--quiet", str(bundle), str(clone))
    assert plain_git("rev-parse", "HEAD", cwd=clone) == saved["revision"]
    # Cancel = no confirm: nothing removed. Wrong token -> 409, nothing removed.
    status, payload, _ = env.call("POST", f"/v1/projects/{pid}/delete", {"confirm_token": "nope"})
    assert (status, payload["error"]) == (409, "invalid_confirm_token")
    status, payload, _ = env.call("POST", f"/v1/projects/{pid}/delete", {})
    assert (status, payload["error"]) == (409, "invalid_confirm_token")
    assert ("learners", pid) in env.fake.repos and env.worktree(pid).is_dir()
    # A token for Copy A does not delete Copy B.
    _, prev_a, _ = env.call("POST", f"/v1/projects/{a['project_id']}/delete-preview", {})
    status, _, _ = env.call("POST", f"/v1/projects/{pid}/delete",
                            {"confirm_token": prev_a["confirm_token"]})
    assert status == 409
    status, done, _ = env.call("POST", f"/v1/projects/{pid}/delete",
                               {"confirm_token": prev["confirm_token"]})
    assert status == 200 and done["deleted"] is True and done["evaluator_notified"] is True
    assert ("learners", pid) not in env.fake.repos
    assert not env.worktree(pid).exists()
    assert not (env.pconfig.git_root / f"{pid}.git").exists()
    assert not (env.pconfig.snapshot_root / pid).exists()
    assert env.notifier.deleted == [pid]
    [record] = env.service.db.deletions()
    assert record["project_id"] == pid and record["exported"] == 1
    assert json.loads(record["affected_json"])["repo"] == b["repo"]
    assert env.call("GET", f"/v1/projects/{pid}")[0] == 404
    # Copy A is unaffected; the deletion stays in the ledger (copies row kept, marked deleted).
    assert env.fake.head("learners", a["project_id"]) == a["head_revision"]
    assert env.call("GET", f"/v1/projects/{a['project_id']}")[0] == 200
    assert env.rows("SELECT deleted_at FROM copies WHERE project_id = ?", (pid,))[0]["deleted_at"]
    assert len(env.rows("SELECT * FROM revisions WHERE project_id = ?", (pid,))) == 2


def _post_raw(env: Env, path: str) -> tuple[int, bytes, dict[str, str]]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", env.running.port, timeout=30)
    try:
        conn.request("POST", path, body=b"{}", headers={
            SA.SERVICE_TOKEN_HEADER: env.tokens["control"], "Content-Type": "application/json",
            "Idempotency-Key": f"export-{os.urandom(4).hex()}"})
        resp = conn.getresponse()
        return resp.status, resp.read(), dict(resp.getheaders())
    finally:
        conn.close()


def test_expired_and_reused_confirm_tokens(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    _, prev, _ = env.call("POST", f"/v1/projects/{pid}/delete-preview", {})
    env.now = datetime.now(UTC) + timedelta(minutes=11)
    status, payload, _ = env.call("POST", f"/v1/projects/{pid}/delete",
                                  {"confirm_token": prev["confirm_token"]})
    assert (status, payload["error"]) == (409, "invalid_confirm_token")
    assert ("learners", pid) in env.fake.repos and env.worktree(pid).is_dir()
    assert env.service.db.deletions() == []
    env.now = None
    _, prev, _ = env.call("POST", f"/v1/projects/{pid}/delete-preview", {})
    assert env.call("POST", f"/v1/projects/{pid}/delete",
                    {"confirm_token": prev["confirm_token"]})[0] == 200
    record = env.service.db.deletions()[0]
    assert record["exported"] == 0  # deleted without export: recorded (L1)


def test_delete_with_forge_down_removes_nothing(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    _, prev, _ = env.call("POST", f"/v1/projects/{pid}/delete-preview", {})
    env.fake.fail("DELETE", rf"/api/v1/repos/learners/{pid}", 500)
    status, _payload, _ = env.call("POST", f"/v1/projects/{pid}/delete",
                                  {"confirm_token": prev["confirm_token"]})
    assert status == 502
    assert env.worktree(pid).is_dir() and (env.pconfig.snapshot_root / pid).is_dir()
    assert env.service.db.deletions() == []
    assert env.service.db.deletion_token(P._token_hash(prev["confirm_token"]))["used_at"] is None


# ---- ledger invariants -------------------------------------------------------------------------

def test_ledger_rows_are_immutable(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    _, prev, _ = env.call("POST", f"/v1/projects/{pid}/delete-preview", {})
    env.call("POST", f"/v1/projects/{pid}/delete", {"confirm_token": prev["confirm_token"]})
    conn = env.service.db.conn
    for sql in ("UPDATE revisions SET author = 'initial'", "DELETE FROM revisions",
                "UPDATE brief_snapshots SET brief = 'x'", "UPDATE deletions SET exported = 1",
                "DELETE FROM deletions", "UPDATE copies SET deleted_at = NULL",
                f"UPDATE deletion_tokens SET used_at = '{PL.now()}'",
                "UPDATE starters SET starter_commit = '" + "c" * 40 + "'"):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)


def test_head_must_be_a_recorded_revision(env: Env) -> None:
    copy = env.create()
    with pytest.raises(sqlite3.DatabaseError):
        env.service.db.conn.execute("UPDATE copies SET head_revision = ? WHERE project_id = ?",
                                    ("d" * 40, copy["project_id"]))


def test_restart_reopens_copies_and_revisions(env: Env) -> None:
    copy = env.create()
    pid = copy["project_id"]
    env.edit_heading(pid)
    _, saved = env.save(pid, copy["head_revision"])
    env.restart()
    status, detail, _ = env.call("GET", f"/v1/projects/{pid}")
    assert status == 200 and detail["head_revision"] == saved["revision"]
    assert detail["brief"] == copy["brief"] and detail["working"]["dirty"] is False


def test_git_runs_without_learner_config(env: Env) -> None:
    """The commit identity and settings come from the service, not from any git config."""
    copy = env.create()
    gd = env.fake.git_dir("learners", copy["project_id"])
    author = plain_git(f"--git-dir={gd}", "log", "-1", "--format=%an <%ae>",
                       copy["head_revision"])
    assert author == "AetherWorks Studio <studio-projects@forge.invalid>"
    out = subprocess.run(["git", f"--git-dir={gd}", "cat-file", "-p", copy["head_revision"]],
                         capture_output=True, check=True).stdout
    assert b"gpgsig" not in out


# ---- compensation after a successful push (review fix 1) -------------------------------------

def _fail_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: P.ProjectsService, owner: str, sha: str, files: dict) -> str:
        tmp = self.config.snapshot_root / ".tmp-partial"
        tmp.mkdir(exist_ok=True)
        (tmp / "index.html").write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(P.ProjectsService, "_write_snapshot", boom)


def _fail_worktree(monkeypatch: pytest.MonkeyPatch) -> None:
    real = P.ProjectsService._write_worktree_file
    calls = {"n": 0}

    def flaky(self: P.ProjectsService, project_id: str, rel: str, data: bytes) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk full")
        real(self, project_id, rel, data)

    monkeypatch.setattr(P.ProjectsService, "_write_worktree_file", flaky)


def _fail_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: PL.ProjectLedger, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(PL.ProjectLedger, "create_copy", boom)


FAILURE_POINTS = {"snapshot": (_fail_snapshot, "local_state"),
                  "worktree": (_fail_worktree, "local_state"),
                  "ledger": (_fail_ledger, "ledger")}


def _create_body() -> dict[str, Any]:
    return {"starter_id": "review-panel", "display_name": "Copy", "brief": "b",
            "criteria": ["c"]}


def _assert_no_trace(env: Env) -> None:
    assert not [r for r in env.fake.repos if r[0] == "learners"]
    assert env.rows("SELECT * FROM copies") == []
    assert list(env.pconfig.worktree_root.iterdir()) == []
    assert [p.name for p in env.pconfig.snapshot_root.iterdir()] == ["starters"]
    assert not list(env.pconfig.git_root.glob("prj-*.git"))


@pytest.mark.parametrize("point", sorted(FAILURE_POINTS))
def test_failure_after_push_is_compensated(env: Env, monkeypatch: pytest.MonkeyPatch,
                                           point: str) -> None:
    inject, stage = FAILURE_POINTS[point]
    inject(monkeypatch)
    status, payload, _ = env.call("POST", "/v1/projects", _create_body())
    assert status == 503 and payload == {"error": "copy_setup_failed", "stage": stage}
    pushed = [c for c in env.fake.calls if c[0] == "POST" and c[1] == "/api/v1/orgs/learners/repos"]
    assert len(pushed) == 1  # the repo was created and pushed before the failure
    assert [c for c in env.fake.calls if c[0] == "DELETE"]
    _assert_no_trace(env)
    assert env.service.db.orphans(None) == []
    monkeypatch.undo()
    env.create()  # the service still works afterwards


@pytest.mark.parametrize("point", sorted(FAILURE_POINTS))
def test_failed_compensation_is_orphaned_then_swept(env: Env, monkeypatch: pytest.MonkeyPatch,
                                                    point: str) -> None:
    inject, _ = FAILURE_POINTS[point]
    inject(monkeypatch)
    env.fake.fail("DELETE", r"/api/v1/repos/learners/prj-[0-9a-f]{12}", 500)
    status, payload, _ = env.call("POST", "/v1/projects", _create_body())
    assert (status, payload["error"]) == (503, "copy_setup_failed")
    monkeypatch.undo()
    [orphan] = env.service.db.orphans()
    pid = orphan["project_id"]
    assert orphan["state"] == "orphaned" and orphan["repo"] == f"learners/{pid}"
    assert orphan["reason"].endswith("_write_failed")
    assert ("learners", pid) in env.fake.repos  # the delete failed, so the repo remains
    assert env.rows("SELECT * FROM copies") == []
    assert not env.worktree(pid).exists() and not (env.pconfig.snapshot_root / pid).exists()
    env.restart()  # sweep still failing: stays orphaned, attempt counted
    [orphan] = env.service.db.orphans()
    assert orphan["attempts"] == 2 and ("learners", pid) in env.fake.repos
    env.fake.failures.clear()
    env.restart()  # startup sweep retries the delete
    assert env.service.db.orphans() == []
    [done] = env.service.db.orphans(None)
    assert done["state"] == "removed" and done["removed_at"]
    assert ("learners", pid) not in env.fake.repos


# ---- evaluator deletion notices are retried (review fix 2) ------------------------------------

def test_failed_deletion_notice_is_retried(env: Env) -> None:
    a, b = env.create("Copy A"), env.create("Copy B")
    env.notifier.ok = False
    _, prev, _ = env.call("POST", f"/v1/projects/{a['project_id']}/delete-preview", {})
    status, done, _ = env.call("POST", f"/v1/projects/{a['project_id']}/delete",
                               {"confirm_token": prev["confirm_token"]})
    assert status == 200 and done["evaluator_notified"] is False
    assert env.service.db.pending_notices() == [a["project_id"]]
    env.restart()  # still failing at startup: stays pending
    assert env.service.db.pending_notices() == [a["project_id"]]
    env.notifier.ok = True
    env.notifier.deleted.clear()
    # The next delete request retries the pending notice first, then notifies its own.
    _, prev, _ = env.call("POST", f"/v1/projects/{b['project_id']}/delete-preview", {})
    status, done, _ = env.call("POST", f"/v1/projects/{b['project_id']}/delete",
                               {"confirm_token": prev["confirm_token"]})
    assert status == 200 and done["evaluator_notified"] is True
    assert env.notifier.deleted == [a["project_id"], b["project_id"]]
    assert env.service.db.pending_notices() == []
    assert env.service.db.notice(a["project_id"])["notified_at"]
    # The deletion records themselves stay unchanged (append-only).
    rows = {r["project_id"]: r["evaluator_notified"] for r in env.service.db.deletions()}
    assert rows == {a["project_id"]: 0, b["project_id"]: 1}


def test_pending_notice_is_retried_at_startup(env: Env) -> None:
    copy = env.create()
    env.notifier.ok = False
    _, prev, _ = env.call("POST", f"/v1/projects/{copy['project_id']}/delete-preview", {})
    env.call("POST", f"/v1/projects/{copy['project_id']}/delete",
             {"confirm_token": prev["confirm_token"]})
    env.notifier.ok = True
    env.notifier.deleted.clear()
    env.restart()
    assert env.notifier.deleted == [copy["project_id"]]
    assert env.service.db.pending_notices() == []
    env.restart()  # already delivered: not sent again
    assert env.notifier.deleted == [copy["project_id"]]
