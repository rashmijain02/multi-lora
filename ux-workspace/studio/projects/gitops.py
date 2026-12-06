"""Hardened Git plumbing for the projects service (research R11 "Git hygiene").

Every Git command runs with an explicit ``--git-dir`` in the private ``project-git`` volume and
never with a learner-writable work tree: commits are built from validated bytes with
``hash-object`` / ``update-index`` / ``write-tree`` / ``commit-tree``, so no checkout, filter,
attribute file or hook from a learner copy is ever consulted. In addition each call sets
``core.hooksPath`` to an empty directory, ``core.fsmonitor=false``, no submodules, no LFS, no
credential helper, and ignores system and global configuration (``GIT_CONFIG_NOSYSTEM``,
``GIT_CONFIG_GLOBAL`` = null device). Secrets for a push travel in ``GIT_CONFIG_*`` environment
entries of that one child process, never in argv.

Stdlib only.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ENV_PASSTHROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP",
                   "TMP", "TMPDIR")
SERVICE_NAME = "AetherWorks Studio"
SERVICE_EMAIL = "studio-projects@forge.invalid"
HARDENING = (
    "core.fsmonitor=false",
    "core.autocrlf=false",
    "core.symlinks=false",
    "core.untrackedCache=false",
    "credential.helper=",
    "commit.gpgsign=false",
    "tag.gpgsign=false",
    "submodule.recurse=false",
    "fetch.recurseSubmodules=false",
    "push.recurseSubmodules=no",
    "protocol.ext.allow=never",
    "filter.lfs.process=",
    "filter.lfs.required=false",
    "init.defaultBranch=main",
    "gc.auto=0",
    "maintenance.auto=false",
    "advice.detachedHead=false",
)


class GitError(Exception):
    """A git command failed. The message never contains command output with secrets."""

    def __init__(self, action: str, returncode: int | None, detail: str = "") -> None:
        super().__init__(f"git {action} failed ({returncode})")
        self.action, self.returncode, self.detail = action, returncode, detail


@dataclass(frozen=True)
class GitEnv:
    """Process-wide settings: an empty hooks directory and a private HOME."""

    hooks_dir: Path
    home: Path
    timeout: float = 60.0

    def prepare(self) -> GitEnv:
        self.hooks_dir.mkdir(parents=True, exist_ok=True)
        self.home.mkdir(parents=True, exist_ok=True)
        for entry in self.hooks_dir.iterdir():  # must stay empty
            if entry.is_file() or entry.is_symlink():
                entry.unlink()
        return self

    def environ(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        env = {k: v for k in ENV_PASSTHROUGH if (v := os.environ.get(k)) is not None}
        env.update({
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C", "LANG": "C",
            "GIT_AUTHOR_NAME": SERVICE_NAME, "GIT_AUTHOR_EMAIL": SERVICE_EMAIL,
            "GIT_COMMITTER_NAME": SERVICE_NAME, "GIT_COMMITTER_EMAIL": SERVICE_EMAIL,
        })
        if extra:
            env.update(extra)
        return env


class Repo:
    """A bare repository in the private git volume."""

    def __init__(self, git_dir: Path, env: GitEnv) -> None:
        self.git_dir = git_dir
        self.env = env

    def _argv(self, args: tuple[str, ...]) -> list[str]:
        argv = ["git", f"--git-dir={self.git_dir}", "-c", f"core.hooksPath={self.env.hooks_dir}"]
        for item in HARDENING:
            argv += ["-c", item]
        return argv + list(args)

    def run(self, *args: str, stdin: bytes | None = None, extra_env: Mapping[str, str] | None = None,
            action: str | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        try:
            proc = subprocess.run(
                self._argv(args), input=stdin, capture_output=True,
                env=self.env.environ(extra_env), timeout=self.env.timeout, check=False,
                cwd=str(self.env.home))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError(action or args[0], None, type(exc).__name__) from None
        if check and proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace")[-400:]
            raise GitError(action or args[0], proc.returncode, detail)
        return proc

    def text(self, *args: str, **kwargs) -> str:
        return self.run(*args, **kwargs).stdout.decode("utf-8", "replace").strip()

    # -- setup --
    def init(self) -> Repo:
        if not (self.git_dir / "HEAD").is_file():
            self.git_dir.mkdir(parents=True, exist_ok=True)
            self.run("init", "--bare", "--quiet", str(self.git_dir), action="init")
        hooks = self.git_dir / "hooks"  # sample hooks are inert, but keep the dir empty anyway
        if hooks.is_dir():
            for entry in hooks.iterdir():
                if entry.is_file() and entry.name.endswith(".sample"):
                    entry.unlink()
        return self

    def has_commit(self, sha: str) -> bool:
        return self.run("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0

    # -- building commits from validated bytes --
    def commit_files(self, files: Mapping[str, bytes], *, parent: str | None, message: str,
                     date: str | None = None) -> tuple[str, str]:
        """Write blobs + tree + commit; returns (commit_sha, tree_sha). No work tree, no hooks."""
        index = self.git_dir / f"studio-index-{os.getpid()}-{id(files)}"
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            if index.exists():
                index.unlink()
            entries = []
            for path in sorted(files):
                blob = self.text("hash-object", "-w", "--stdin", stdin=files[path],
                                 action="hash-object")
                entries.append(f"100644 {blob}\t{path}")
            listing = ("\0".join(entries) + "\0").encode("utf-8") if entries else b""
            self.run("update-index", "--add", "-z", "--index-info", stdin=listing,
                     extra_env=env, action="update-index")
            tree = self.text("write-tree", extra_env=env, action="write-tree")
        finally:
            if index.exists():
                index.unlink()
        args = ["commit-tree", tree, "-m", message]
        if parent:
            args += ["-p", parent]
        date_env = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else None
        sha = self.text(*args, extra_env=date_env, action="commit-tree")
        return sha, tree

    def tree_of(self, sha: str) -> str:
        return self.text("rev-parse", f"{sha}^{{tree}}", action="rev-parse")

    def parent_of(self, sha: str) -> str | None:
        out = self.text("rev-list", "--parents", "-n", "1", sha, action="rev-list").split()
        return out[1] if len(out) > 1 else None

    def read_tree(self, sha: str) -> dict[str, bytes]:
        """All regular files of a commit (path -> bytes)."""
        out = self.run("ls-tree", "-r", "-z", "--full-tree", sha, action="ls-tree").stdout
        files: dict[str, bytes] = {}
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, path = record.partition(b"\t")
            mode, kind, obj = meta.decode().split(" ")
            if kind != "blob" or mode not in ("100644", "100755"):
                continue
            files[path.decode("utf-8")] = self.run("cat-file", "blob", obj,
                                                   action="cat-file").stdout
        return files

    def changed_paths(self, old: str, new: str) -> list[str]:
        out = self.text("diff", "--name-only", "--no-renames", "--no-ext-diff", old, new,
                        action="diff")
        return [line for line in out.splitlines() if line]

    def diff(self, old: str, new: str, paths: list[str]) -> str:
        return self.run("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                        old, new, "--", *paths, action="diff").stdout.decode("utf-8", "replace")

    def update_ref(self, ref: str, sha: str) -> None:
        self.run("update-ref", ref, sha, action="update-ref")

    def bundle(self, out: Path, ref: str = "refs/heads/main") -> None:
        self.run("bundle", "create", "--quiet", str(out), "HEAD", ref, action="bundle")

    # -- remote --
    def push(self, url: str, sha: str, ref: str, auth_env: Mapping[str, str]) -> None:
        self.run("push", "--quiet", "--no-verify", "--porcelain", url, f"{sha}:{ref}",
                 extra_env=auth_env, action="push")

    def fetch(self, url: str, ref: str, auth_env: Mapping[str, str]) -> None:
        self.run("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, ref,
                 extra_env=auth_env, action="fetch")

    def fetch_into(self, url: str, ref: str, local_ref: str, auth_env: Mapping[str, str]) -> None:
        self.run("fetch", "--quiet", "--no-tags", url, f"+{ref}:{local_ref}",
                 extra_env=auth_env, action="fetch")
