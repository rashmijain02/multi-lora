"""Integration test against the real pinned Forgejo image (T-B04/T-B11 evidence).

Starts ``codeberg.org/forgejo/forgejo:15.0.12-rootless`` with ``forgejo/bootstrap.sh`` as its
entrypoint, publishing its HTTP port on a random ``127.0.0.1`` port only, with the forge-secret
directory on a named test volume and the data on an anonymous volume. Then:

bootstrap (users, orgs, scoped token, locked site admin, settings read from the rendered config)
-> projects service seeds ``starters/review-panel`` -> create a copy -> save a revision
-> stale save 409 -> learner and service cannot change the archived starter -> learner cannot
push or mint an API token -> delete the copy -> restart (bootstrap not repeated, token valid).

The container, its anonymous data volume and the test secret volume are removed at the end. Skipped
when Docker or the image is unavailable, or with ``STUDIO_SKIP_FORGEJO=1``. The image is never
pulled here (``scripts/prepare.py`` pulls it).
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

STUDIO = Path(__file__).resolve().parents[1]
for _p in (STUDIO / "projects", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fake_forgejo import plain_git
from forge_client import ForgeClient, ForgeConfig
from test_forgejo_client import assert_settings, parse_ini

import projects as P

IMAGE = "codeberg.org/forgejo/forgejo:15.0.12-rootless"
FORGEJO_DIR = STUDIO / "forgejo"
SECRET_DIR = "/run/studio/forge-secret"
MARKER = "/var/lib/gitea/data/.studio-bootstrap-v1"
NEW_HEADING = b'<h1 id="review-heading">Escalation review</h1>'
OLD_HEADING = b'<h1 id="review-heading">Review panel</h1>'

pytestmark = pytest.mark.forgejo


def _docker(*args: str, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check,
                          timeout=timeout)


def _image_present() -> bool:
    if os.environ.get("STUDIO_SKIP_FORGEJO") == "1" or shutil.which("docker") is None:
        return False
    try:
        return _docker("image", "inspect", IMAGE, check=False, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class Forge:
    def __init__(self, name: str) -> None:
        self.name = name
        port = _docker("port", name, "3000/tcp").stdout.strip().splitlines()[0]
        host, _, self.port = port.rpartition(":")
        assert host == "127.0.0.1", port  # loopback only
        self.url = f"http://127.0.0.1:{self.port}"

    def exec(self, *args: str, check: bool = True) -> str:
        return _docker("exec", self.name, *args, check=check).stdout

    def secret(self, name: str) -> str:
        return self.exec("cat", f"{SECRET_DIR}/{name}").strip()

    def wait_ready(self, timeout: float = 240) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = _docker("inspect", "-f", "{{.State.Running}}", self.name, check=False)
            if state.stdout.strip() != "true":
                raise AssertionError("forgejo exited:\n" + self.logs()[-3000:])
            if _docker("exec", self.name, "test", "-f", MARKER, check=False).returncode == 0:
                try:
                    with urllib.request.urlopen(f"{self.url}/api/healthz", timeout=3) as resp:
                        if resp.status == 200:
                            return
                except (OSError, urllib.error.URLError):
                    pass
            time.sleep(0.5)
        raise AssertionError("forgejo not ready:\n" + self.logs()[-3000:])

    def logs(self) -> str:
        out = _docker("logs", self.name, check=False)
        return out.stdout + out.stderr

    def api(self, method: str, path: str, *, token: str | None = None,
            basic: tuple[str, str] | None = None, body: Any = None) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"token {token}"
        if basic:
            raw = base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
            headers["Authorization"] = f"Basic {raw}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url + "/api/v1" + path, data=data, headers=headers,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw_body = resp.read()
                return resp.status, json.loads(raw_body) if raw_body else None
        except urllib.error.HTTPError as err:
            return err.code, None


@pytest.fixture(scope="module")
def forge() -> Iterator[Forge]:
    if not _image_present():
        pytest.skip(f"{IMAGE} not present locally (run scripts/prepare.py) or Docker unavailable")
    name = f"aw-forge-test-{secrets.token_hex(4)}"
    secret_volume = f"{name}-secret"
    try:
        # As in Compose: a named forge-secret volume, made writable for UID 1000 by a one-shot
        # root init container (the rootless image cannot chown a fresh volume itself).
        _docker("volume", "create", secret_volume)
        _docker("run", "--rm", "--user", "0", "--network", "none",
                "--mount", f"type=volume,src={secret_volume},dst={SECRET_DIR}",
                "--entrypoint", "/bin/sh", IMAGE, "-c",
                f"chown 1000:1000 {SECRET_DIR} && chmod 0700 {SECRET_DIR}")
        _docker("run", "-d", "--name", name,
                "-p", "127.0.0.1::3000",
                "--mount", f"type=bind,src={FORGEJO_DIR},dst=/opt/studio/forgejo,readonly",
                "--mount", f"type=volume,src={secret_volume},dst={SECRET_DIR}",
                "--security-opt", "no-new-privileges:true", "--cap-drop", "ALL",
                "--entrypoint", "/usr/bin/dumb-init", IMAGE,
                "--", "/bin/bash", "/opt/studio/forgejo/bootstrap.sh")
        f = Forge(name)
        f.wait_ready()
        yield f
    finally:
        _docker("rm", "-f", "-v", name, check=False)
        _docker("volume", "rm", "-f", secret_volume, check=False)


@pytest.fixture(scope="module")
def service(forge: Forge, tmp_path_factory: pytest.TempPathFactory) -> Iterator[P.ProjectsService]:
    tmp = tmp_path_factory.mktemp("projects-real")
    token_file = tmp / "forge-secret" / "projects-token"
    token_file.parent.mkdir()
    token_file.write_text(forge.secret("projects-token"), encoding="utf-8")
    svc = P.ProjectsService(
        config=P.ProjectsConfig(state_db=tmp / "project-state" / "projects.sqlite3",
                                git_root=tmp / "project-git",
                                worktree_root=tmp / "learner-projects",
                                snapshot_root=tmp / "revision-snapshots"),
        forge=ForgeClient(ForgeConfig(base_url=forge.url, token_file=token_file,
                                      service_user=forge.secret("service-user"))))
    svc.startup()
    yield svc
    svc.db.close()


def _git_push(url: str, work: Path, auth: str | None, ref: str = "main") -> int:
    """A push as an outside client; returns git's exit code."""
    args = ["-c", "credential.helper=", "-c", "core.hooksPath=/dev/null"]
    if auth:
        args += ["-c", f"http.extraHeader=Authorization: Basic {auth}"]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull})
    return subprocess.run(["git", *args, "push", "-q", url, f"HEAD:refs/heads/{ref}"], cwd=work,
                          capture_output=True, env=env, timeout=60, check=False).returncode


def _work_commit(tmp: Path, name: str) -> Path:
    work = tmp / name
    plain_git("init", "-q", "--initial-branch=main", str(work))
    (work / "index.html").write_text(f"pushed by {name}", encoding="utf-8")
    plain_git("add", "-A", cwd=work)
    plain_git("commit", "-q", "-m", name, cwd=work)
    return work


def _learner_session(forge: Forge, password: str) -> urllib.request.OpenerDirector:
    """Sign in through the web form (Forgejo 15 checks Origin; there is no _csrf field)."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("Origin", forge.url)]
    form = urllib.parse.urlencode({"user_name": "learner", "password": password}).encode()
    with opener.open(f"{forge.url}/user/login", data=form, timeout=15) as resp:
        assert "/user/login" not in resp.geturl(), "learner login failed"
    names = {c.name for c in jar}
    assert "aw_forge_session" in names and not any(n.startswith("hermes") for n in names)
    return opener


def _learner_web_token(forge: Forge, opener: urllib.request.OpenerDirector) -> str | None:
    """Try to mint a token through the web settings page; returns it if shown."""
    form = urllib.parse.urlencode([("name", "learner-web"), ("resource", "all"),
                                   ("scope", "write:repository"), ("scope", "write:user"),
                                   ("scope", "write:organization")]).encode()
    try:
        with opener.open(f"{forge.url}/user/settings/applications/tokens/new", data=form,
                         timeout=15) as resp:
            page = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return None
    found = re.findall(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", page)
    return found[0] if found else None


def _status(opener: urllib.request.OpenerDirector, url: str) -> int:
    try:
        with opener.open(url, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


def test_bootstrap_accounts_settings_and_lockdown(forge: Forge) -> None:
    rendered = forge.exec("cat", "/var/lib/gitea/custom/conf/app.ini")
    assert_settings(parse_ini(rendered))
    assert "@SECRET_KEY@" not in rendered and "@INTERNAL_TOKEN@" not in rendered
    assert forge.exec("ls", "/tmp/gitea", check=False).count("bootstrap-app.ini") == 0
    users = {line.split()[1]: line.split() for line in
             forge.exec("/usr/local/bin/forgejo", "admin", "user", "list").splitlines()[1:]}
    assert set(users) == {"studio-bootstrap", "studio-projects", "learner"}
    assert users["studio-bootstrap"][3:5] == ["false", "true"]   # inactive site admin (locked)
    assert users["studio-projects"][4] == "false" and users["learner"][4] == "false"
    listing = forge.exec("ls", "-l", SECRET_DIR)
    assert sorted(re.findall(r"^-r-------- .* (\S+)$", listing, re.MULTILINE)) == [
        "learner-password", "learner-user", "projects-token", "service-user"]
    token = forge.secret("projects-token")
    status, me = forge.api("GET", "/user", token=token)
    assert status == 200 and me["login"] == "studio-projects" and me["is_admin"] is False
    assert forge.api("GET", "/admin/users", token=token)[0] == 403  # not a site admin
    for org in ("starters", "learners"):
        status, info = forge.api("GET", f"/orgs/{org}", token=token)
        assert status == 200 and info["visibility"] == "private"
    # No site-admin credential is left: the account is inactive and its password unknown.
    assert forge.api("GET", "/user", basic=("studio-bootstrap", "x" * 32))[0] == 401
    # Anonymous: nothing visible; registration and Swagger off.
    assert forge.api("GET", "/repos/starters/review-panel")[0] in (401, 403, 404)
    req = urllib.request.Request(f"{forge.url}/explore/repos")
    with urllib.request.urlopen(req, timeout=15) as resp:
        assert "/user/login" in resp.geturl()
    with urllib.request.urlopen(f"{forge.url}/user/sign_up", timeout=15) as resp:
        assert b'name="password"' not in resp.read()


def test_learner_cannot_create_tokens_or_repos_via_api(forge: Forge) -> None:
    password = forge.secret("learner-password")
    # HTTP basic auth is off in the final config: the learner cannot mint an API token.
    status, _ = forge.api("POST", "/users/learner/tokens", basic=("learner", password),
                          body={"name": "mine", "scopes": ["read:repository"]})
    assert status == 401
    assert forge.api("POST", "/user/repos", basic=("learner", password),
                     body={"name": "mine"})[0] == 401


def test_copy_save_stale_and_readonly_starter(forge: Forge, service: P.ProjectsService,
                                              tmp_path: Path) -> None:
    token = forge.secret("projects-token")
    expected = P.compute_starter_commit(STUDIO / "starters" / "review-panel")
    # Seeded, archived, reproducible.
    status, repo = forge.api("GET", "/repos/starters/review-panel", token=token)
    assert service._seed_error is None, service._seed_error
    assert status == 200 and repo["archived"] is True and repo["private"] is True
    assert service.forge.branch_head("starters", "review-panel") == expected
    assert service.status()["ready"] is True
    # Create a copy.
    code, copy = service.create_project({"starter_id": "review-panel", "display_name": "Copy A",
                                         "brief": "change the review heading",
                                         "criteria": ["the copy shows the new title"]})
    assert code == 201
    pid, r0 = copy["project_id"], copy["head_revision"]
    assert service.forge.branch_head("learners", pid) == r0
    rule = service.forge.get_protection("learners", pid)
    assert rule and rule["enable_push_whitelist"] is True
    assert rule["push_whitelist_usernames"] == ["studio-projects"]
    # Save a revision.
    index = service.config.worktree_root / pid / "index.html"
    index.write_bytes(index.read_bytes().replace(OLD_HEADING, NEW_HEADING))
    code, saved = service.save_revision(pid, {"base_revision": r0})
    assert code == 201
    r1 = saved["revision"]
    assert service.forge.branch_head("learners", pid) == r1
    status, content = forge.api("GET", f"/repos/learners/{pid}/raw/.aetherworks/brief.json"
                                f"?ref={r1}", token=token)
    assert status == 200 and content == {"brief": copy["brief"], "criteria": copy["criteria"]}
    # Stale save: 409, nothing written.
    index.write_bytes(index.read_bytes().replace(b"Escalation", b"Second"))
    with pytest.raises(P.Reject) as info:
        service.save_revision(pid, {"base_revision": r0})
    assert info.value.status == 409 and info.value.payload["head_revision"] == r1
    assert service.forge.branch_head("learners", pid) == r1
    # The archived starter refuses even the service account; it is unchanged.
    svc_auth = base64.b64encode(f"studio-projects:{token}".encode()).decode()
    work = _work_commit(tmp_path, "intruder")
    assert _git_push(f"{forge.url}/starters/review-panel.git", work, svc_auth) != 0
    # The learner cannot push anywhere (no basic auth; read-only member anyway).
    learner_auth = base64.b64encode(
        f"learner:{forge.secret('learner-password')}".encode()).decode()
    assert _git_push(f"{forge.url}/learners/{pid}.git", work, learner_auth) != 0
    assert _git_push(f"{forge.url}/starters/review-panel.git", work, learner_auth) != 0
    assert service.forge.branch_head("starters", "review-panel") == expected
    assert service.forge.branch_head("learners", pid) == r1
    # The learner can read both through the web UI (sign-in required).
    opener = _learner_session(forge, forge.secret("learner-password"))
    assert _status(opener, f"{forge.url}/starters/review-panel") == 200
    assert _status(opener, f"{forge.url}/learners/{pid}") == 200
    anon = urllib.request.build_opener()
    with anon.open(f"{forge.url}/learners/{pid}", timeout=15) as resp:
        assert "/user/login" in resp.geturl()
    # Known gap (reported): Forgejo 15 has no switch to stop a user minting a token in the web
    # settings. Whatever the learner mints is bounded by the learner's own rights: it cannot
    # push to a copy or the starter, and cannot create repositories or organizations.
    web_token = _learner_web_token(forge, opener)
    if web_token is not None:
        token_auth = base64.b64encode(f"learner:{web_token}".encode()).decode()
        assert _git_push(f"{forge.url}/learners/{pid}.git", work, token_auth) != 0
        assert _git_push(f"{forge.url}/starters/review-panel.git", work, token_auth) != 0
        assert forge.api("POST", "/user/repos", token=web_token, body={"name": "m"})[0] >= 400
        assert forge.api("POST", "/orgs", token=web_token, body={"username": "o"})[0] >= 400
        assert forge.api("POST", f"/repos/learners/{pid}/branch_protections",
                         token=web_token, body={"rule_name": "x"})[0] >= 400
        assert service.forge.branch_head("learners", pid) == r1
    # Confirmed deletion removes the Forgejo repository.
    _, prev = service.delete_preview(pid, {})
    code, _done = service.delete(pid, {"confirm_token": prev["confirm_token"]})
    assert code == 200 and service.forge.get_repo("learners", pid) is None


def test_restart_does_not_repeat_bootstrap(forge: Forge) -> None:
    token = forge.secret("projects-token")
    _docker("restart", forge.name, timeout=120)
    forge.__init__(forge.name)  # the published port may change on restart
    forge.wait_ready()
    assert forge.logs().count("first-start bootstrap") == 1
    assert forge.secret("projects-token") == token
    status, me = forge.api("GET", "/user", token=token)
    assert status == 200 and me["login"] == "studio-projects"
