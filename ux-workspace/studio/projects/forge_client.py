"""Minimal Forgejo API client for the projects service (stdlib; contracts §9, §10).

Authenticates with the non-admin org-owner service token from ``forge-secret/projects-token``
(``Authorization: token ...``). The token is re-read from its file on each request so a
bootstrap re-run takes effect without a restart. It is never logged and never part of an error
message. Git transport uses the same token as HTTP basic credentials of the service user, passed
to one git child process through ``GIT_CONFIG_*`` environment entries (``http.extraHeader``).

Only the calls the projects service needs: identity, org repos, repo create/archive/delete,
branch head, branch protection.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_RESPONSE = 4 * 1024 * 1024


class ForgeError(Exception):
    """Forgejo answered with an unexpected status."""

    def __init__(self, status: int, what: str) -> None:
        super().__init__(f"forgejo {what}: HTTP {status}")
        self.status, self.what = status, what


class ForgeUnavailable(ForgeError):
    """Forgejo could not be reached (or the service token is missing)."""

    def __init__(self, what: str) -> None:
        super().__init__(0, what)


def _name(value: str) -> str:
    if not NAME_RE.match(value) or value.endswith(".git") or ".." in value:
        raise ValueError("invalid forge name")
    return value


@dataclass(frozen=True)
class ForgeConfig:
    base_url: str                     # e.g. http://forgejo:3000 (internal)
    token_file: Path                  # forge-secret/projects-token
    service_user: str = "studio-projects"
    web_url: str = "http://127.0.0.1:8788"  # what the learner's browser uses
    git_base_url: str | None = None   # tests only: e.g. a file:// root of bare repos
    timeout: float = 10.0

    def __post_init__(self) -> None:
        url = urlsplit(self.base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.query or url.username \
                or url.path not in ("", "/"):
            raise ValueError("forge base_url must be http(s)://host:port")
        _name(self.service_user)


class ForgeClient:
    def __init__(self, config: ForgeConfig) -> None:
        self.config = config
        url = urlsplit(config.base_url)
        self._scheme = url.scheme
        self._host = url.hostname or ""
        self._port = url.port or (443 if url.scheme == "https" else 80)

    # -- plumbing --
    def _token(self) -> str:
        try:
            token = self.config.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise ForgeUnavailable("token_missing") from None
        if not re.match(r"^[A-Za-z0-9_-]{16,256}$", token):
            raise ForgeUnavailable("token_invalid")
        return token

    def request(self, method: str, path: str, body: Any = None, *, what: str,
                ok: tuple[int, ...] = (200,)) -> tuple[int, Any]:
        headers = {"Authorization": f"token {self._token()}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn_cls = http.client.HTTPSConnection if self._scheme == "https" else \
            http.client.HTTPConnection
        conn = conn_cls(self._host, self._port, timeout=self.config.timeout)
        try:
            conn.request(method, "/api/v1" + path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE + 1)
            status = resp.status
        except (OSError, http.client.HTTPException):
            raise ForgeUnavailable(what) from None
        finally:
            conn.close()
        if status not in ok:
            raise ForgeError(status, what)
        try:
            return status, (json.loads(raw) if raw else None)
        except ValueError:
            return status, None

    # -- identity / health --
    def whoami(self) -> dict[str, Any]:
        return self.request("GET", "/user", what="whoami")[1]

    def version(self) -> str | None:
        _, payload = self.request("GET", "/version", what="version")
        return (payload or {}).get("version")

    # -- orgs / repos --
    def org_exists(self, org: str) -> bool:
        status, _ = self.request("GET", f"/orgs/{_name(org)}", what="org", ok=(200, 404))
        return status == 200

    def list_org_repos(self, org: str) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        for page in range(1, 41):
            _, items = self.request("GET", f"/orgs/{_name(org)}/repos?limit=50&page={page}",
                                    what="org_repos")
            repos.extend(items or [])
            if not items or len(items) < 50:
                break
        return repos

    def get_repo(self, owner: str, name: str) -> dict[str, Any] | None:
        status, payload = self.request("GET", f"/repos/{_name(owner)}/{_name(name)}",
                                       what="repo", ok=(200, 404))
        return payload if status == 200 else None

    def create_org_repo(self, org: str, name: str, description: str = "") -> dict[str, Any]:
        body = {"name": _name(name), "description": description[:200], "private": True,
                "auto_init": False, "default_branch": "main"}
        return self.request("POST", f"/orgs/{_name(org)}/repos", body, what="create_repo",
                            ok=(201,))[1]

    def delete_repo(self, owner: str, name: str) -> bool:
        """True if deleted, False if it did not exist."""
        status, _ = self.request("DELETE", f"/repos/{_name(owner)}/{_name(name)}",
                                 what="delete_repo", ok=(204, 404))
        return status == 204

    def set_archived(self, owner: str, name: str, archived: bool = True) -> dict[str, Any]:
        return self.request("PATCH", f"/repos/{_name(owner)}/{_name(name)}",
                            {"archived": archived}, what="archive_repo")[1]

    def branch_head(self, owner: str, name: str, branch: str = "main") -> str | None:
        status, payload = self.request(
            "GET", f"/repos/{_name(owner)}/{_name(name)}/branches/{quote(_name(branch))}",
            what="branch", ok=(200, 404))
        if status != 200:
            return None
        sha = ((payload or {}).get("commit") or {}).get("id")
        return sha if isinstance(sha, str) and SHA_RE.match(sha) else None

    def wait_branch_head(self, owner: str, name: str, expected: str, branch: str = "main",
                         timeout: float = 15.0) -> str | None:
        """Forgejo updates its branch table asynchronously after a push: poll until the head
        equals ``expected`` (or the timeout passes) and return the last head seen."""
        deadline = time.monotonic() + timeout
        while True:
            head = self.branch_head(owner, name, branch)
            if head == expected or time.monotonic() >= deadline:
                return head
            time.sleep(0.2)

    # -- branch protection --
    def protection_body(self, branch: str, push_users: list[str]) -> dict[str, Any]:
        return {
            "rule_name": branch,
            "enable_push": True,
            "enable_push_whitelist": True,
            "push_whitelist_usernames": push_users,
            "push_whitelist_deploy_keys": False,
            "enable_merge_whitelist": True,
            "merge_whitelist_usernames": push_users,
            "require_signed_commits": False,
            "block_on_outdated_branch": False,
            "apply_to_admins": True,
        }

    def get_protection(self, owner: str, name: str, branch: str = "main"
                       ) -> dict[str, Any] | None:
        status, payload = self.request(
            "GET", f"/repos/{_name(owner)}/{_name(name)}/branch_protections/{quote(branch)}",
            what="branch_protection", ok=(200, 404))
        return payload if status == 200 else None

    def protect_branch(self, owner: str, name: str, branch: str = "main",
                       push_users: list[str] | None = None) -> dict[str, Any]:
        users = push_users or [self.config.service_user]
        body = self.protection_body(branch, users)
        if self.get_protection(owner, name, branch) is None:
            return self.request("POST", f"/repos/{_name(owner)}/{_name(name)}/branch_protections",
                                body, what="protect_branch", ok=(201,))[1]
        body.pop("rule_name")
        return self.request(
            "PATCH", f"/repos/{_name(owner)}/{_name(name)}/branch_protections/{quote(branch)}",
            body, what="protect_branch")[1]

    # -- git transport --
    def git_remote(self, owner: str, name: str) -> str:
        base = (self.config.git_base_url or self.config.base_url).rstrip("/")
        return f"{base}/{_name(owner)}/{_name(name)}.git"

    def git_auth_env(self) -> dict[str, str]:
        """Credentials for one git child process (never argv)."""
        if self.config.git_base_url and not self.config.git_base_url.startswith("http"):
            return {}
        basic = base64.b64encode(f"{self.config.service_user}:{self._token()}".encode()).decode()
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"}

    def web_link(self, owner: str, name: str) -> str:
        return f"{self.config.web_url.rstrip('/')}/{_name(owner)}/{_name(name)}"
