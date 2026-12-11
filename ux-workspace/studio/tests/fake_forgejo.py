"""A small in-process fake of the Forgejo API subset the projects service uses (tests only).

Repositories are real bare Git repositories under ``root/<owner>/<name>.git``; the projects
service reaches them through ``ForgeConfig.git_base_url`` (a ``file://`` URL), so pushes and
branch heads are real Git while the HTTP API is faked. Every API call is recorded in ``calls``
(method, path) and failures can be injected with ``fail(method, path_regex, status)`` or by
stopping the server (``stop()``).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SERVICE_USER = "studio-projects"
FORGE_TOKEN = "f0" * 20


def plain_git(*args: str, cwd: Path | None = None, stdin: bytes | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.invalid"})
    proc = subprocess.run(["git", *args], cwd=cwd, input=stdin, capture_output=True, env=env,
                          check=True, timeout=60)
    return proc.stdout.decode("utf-8", "replace").strip()


class FakeForgejo:
    def __init__(self, root: Path, token: str = FORGE_TOKEN,
                 service_user: str = SERVICE_USER) -> None:
        self.root = root
        self.token = token
        self.service_user = service_user
        self.orgs = {"starters", "learners"}
        self.repos: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.failures: list[tuple[str, re.Pattern[str], int]] = []
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        root.mkdir(parents=True, exist_ok=True)

    # -- lifecycle --
    def start(self) -> FakeForgejo:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                fake._dispatch(self)

            do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def git_base_url(self) -> str:
        return self.root.resolve().as_uri()

    def fail(self, method: str, path_regex: str, status: int) -> None:
        self.failures.append((method, re.compile(path_regex), status))

    # -- state helpers for tests --
    def git_dir(self, owner: str, name: str) -> Path:
        return self.root / owner / f"{name}.git"

    def head(self, owner: str, name: str, branch: str = "main") -> str | None:
        gd = self.git_dir(owner, name)
        if not gd.is_dir():
            return None
        try:
            return plain_git(f"--git-dir={gd}", "rev-parse", "--verify", "-q",
                             f"refs/heads/{branch}")
        except subprocess.CalledProcessError:
            return None

    def file_at(self, owner: str, name: str, rev: str, path: str) -> bytes:
        gd = self.git_dir(owner, name)
        env_git = ["git", f"--git-dir={gd}", "show", f"{rev}:{path}"]
        return subprocess.run(env_git, capture_output=True, check=True).stdout

    def create_repo(self, owner: str, name: str) -> dict[str, Any]:
        gd = self.git_dir(owner, name)
        gd.parent.mkdir(parents=True, exist_ok=True)
        plain_git("init", "--bare", "--quiet", "--initial-branch=main", str(gd))
        info = {"archived": False, "protections": {}}
        self.repos[(owner, name)] = info
        return info

    def repo_json(self, owner: str, name: str) -> dict[str, Any]:
        info = self.repos[(owner, name)]
        return {"name": name, "full_name": f"{owner}/{name}", "private": True,
                "archived": info["archived"], "default_branch": "main",
                "empty": self.head(owner, name) is None}

    # -- HTTP --
    def _dispatch(self, h: BaseHTTPRequestHandler) -> None:
        url = urlsplit(h.path)
        path, method = url.path, h.command
        length = int(h.headers.get("Content-Length") or 0)
        raw = h.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        with self.lock:
            self.calls.append((method, path))
        if h.headers.get("Authorization") != f"token {self.token}":
            return self._send(h, 401, {"message": "unauthorized"})
        for m, rx, status in self.failures:
            if m == method and rx.fullmatch(path):
                return self._send(h, status, {"message": "injected"})
        with self.lock:
            status, payload = self._api(method, path, body)
        self._send(h, status, payload)

    def _send(self, h: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
        data = b"" if payload is None else json.dumps(payload).encode()
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def _api(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        p = path.removeprefix("/api/v1")
        if p == "/user" and method == "GET":
            return 200, {"login": self.service_user, "is_admin": False}
        if p == "/version":
            return 200, {"version": "15.0.12-fake"}
        if m := re.fullmatch(r"/orgs/([^/]+)", p):
            return (200, {"username": m[1]}) if m[1] in self.orgs else (404, {"message": "nf"})
        if m := re.fullmatch(r"/orgs/([^/]+)/repos", p):
            org = m[1]
            if org not in self.orgs:
                return 404, {"message": "nf"}
            if method == "GET":
                return 200, [self.repo_json(o, n) for (o, n) in sorted(self.repos) if o == org]
            if method == "POST":
                name = body["name"]
                if (org, name) in self.repos:
                    return 409, {"message": "exists"}
                self.create_repo(org, name)
                return 201, self.repo_json(org, name)
        if m := re.fullmatch(r"/repos/([^/]+)/([^/]+)", p):
            key = (m[1], m[2])
            if key not in self.repos:
                return 404, {"message": "nf"}
            if method == "GET":
                return 200, self.repo_json(*key)
            if method == "PATCH":
                if "archived" in body:
                    self.repos[key]["archived"] = bool(body["archived"])
                return 200, self.repo_json(*key)
            if method == "DELETE":
                import shutil

                del self.repos[key]
                shutil.rmtree(self.git_dir(*key), ignore_errors=True)
                return 204, None
        if m := re.fullmatch(r"/repos/([^/]+)/([^/]+)/branches/([^/]+)", p):
            key = (m[1], m[2])
            if key not in self.repos:
                return 404, {"message": "nf"}
            sha = self.head(*key, branch=m[3])
            return (200, {"name": m[3], "commit": {"id": sha}}) if sha else (404, {"message": "nf"})
        if m := re.fullmatch(r"/repos/([^/]+)/([^/]+)/branch_protections(?:/([^/]+))?", p):
            key = (m[1], m[2])
            if key not in self.repos:
                return 404, {"message": "nf"}
            rules = self.repos[key]["protections"]
            if m[3] is None and method == "POST":
                rules[body["rule_name"]] = dict(body)
                return 201, rules[body["rule_name"]]
            if m[3] is None and method == "GET":
                return 200, list(rules.values())
            if m[3] not in rules:
                return 404, {"message": "nf"}
            if method == "GET":
                return 200, rules[m[3]]
            if method == "PATCH":
                rules[m[3]].update(body)
                return 200, rules[m[3]]
        return 404, {"message": "no route"}
