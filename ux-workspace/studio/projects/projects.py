"""Projects service core: starters, learner copies, revisions, deletion (contracts §10, §11, §14).

Owns Git authority for learner copies. Forgejo holds the repositories (``starters/<id>``,
``learners/<project_id>``); this service holds the only write token (org owner, non-admin) and
the private Git directories. The learner edits a work tree in ``learner-projects/<project_id>/``
(shared with the IDE, UID:GID 1000:1000); "Save revision" turns a *validated* copy of that work
tree into a commit, pushes it, and only after the push succeeds records the revision and writes
its immutable snapshot to ``revision-snapshots/<project_id>/<sha>/`` (temp dir + rename, never
partial) for the preview server and the evaluator.

Volumes (data model "Volumes (B–D)"):

    project-state       projects.sqlite3 (this service only)
    project-git         <project_id>.git, _starters/<id>.git, hooks-empty/, home/ (private)
    learner-projects    <project_id>/ work trees (this service + IDE)
    revision-snapshots  <project_id>/<sha>/ (written here; preview + evaluator read-only)

Stdlib only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import project_ledger as PL
from forge_client import ForgeClient, ForgeError, ForgeUnavailable
from gitops import GitEnv, GitError, Repo

STUDIO_DIR = Path(__file__).resolve().parents[1]
STARTERS_DIR = STUDIO_DIR / "starters"
STARTER_ORG = "starters"
LEARNER_ORG = "learners"
BRIEF_PATH = ".aetherworks/brief.json"
STARTER_DATE = "2026-01-01T00:00:00+00:00"   # fixed: the starter commit is reproducible
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_SCAN_ENTRIES = 500
MAX_PROBLEMS = 50
MAX_DIFF_BYTES = 256 * 1024
TOKEN_TTL = timedelta(minutes=10)
PROJECT_ID_RE = PL.PROJECT_ID_RE
SHA_RE = PL.SHA_RE
STARTER_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class Reject(Exception):
    """A request that ends with a sanitized JSON error."""

    def __init__(self, status: int, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.status, self.error = status, error
        self.payload = {"error": error, **extra}


# ---- starter --------------------------------------------------------------------------------

@dataclass(frozen=True)
class StarterSpec:
    starter_id: str
    title: str
    heading_id: str
    entry: str
    files: dict[str, bytes]

    @property
    def allowlist(self) -> list[str]:
        return sorted(self.files)


def load_starter(starter_dir: Path) -> StarterSpec:
    """Read ``starter.json`` and the listed files (CRLF normalized to LF, so the starter commit
    does not depend on the checkout's line-ending settings)."""
    meta = json.loads((starter_dir / "starter.json").read_text(encoding="utf-8"))
    if meta.get("schema") != 1 or not STARTER_ID_RE.match(str(meta.get("starter_id", ""))):
        raise ValueError("invalid starter.json")
    files: dict[str, bytes] = {}
    for rel in meta["files"]:
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", rel):
            raise ValueError("starter files must be plain top-level names")
        files[rel] = (starter_dir / rel).read_bytes().replace(b"\r\n", b"\n")
    if meta["entry"] not in files:
        raise ValueError("starter entry must be listed")
    return StarterSpec(meta["starter_id"], meta["title"], meta["heading_id"], meta["entry"],
                       files)


def starter_commit_message(spec: StarterSpec) -> str:
    return f"Starter {spec.starter_id}"


def compute_starter_commit(starter_dir: Path) -> str:
    """The deterministic starter commit SHA (for prepare.py and the release inventory)."""
    spec = load_starter(starter_dir)
    with tempfile.TemporaryDirectory(prefix="studio-starter-") as tmp:
        env = GitEnv(Path(tmp) / "hooks", Path(tmp) / "home").prepare()
        repo = Repo(Path(tmp) / "s.git", env).init()
        sha, _ = repo.commit_files(spec.files, parent=None, message=starter_commit_message(spec),
                                   date=STARTER_DATE)
        return sha


# ---- work tree scan -------------------------------------------------------------------------

def scan_worktree(root: Path, allowlist: list[str], *, max_file: int = MAX_FILE_BYTES,
                  max_total: int = MAX_TOTAL_BYTES) -> tuple[dict[str, bytes], list[dict]]:
    """Read the allowlisted files of a work tree without following links.

    Returns (files, problems). ``problems`` items are ``{"path", "problem"}`` with problem in
    ``git_entry``, ``symlink``, ``not_allowlisted``, ``not_a_regular_file``, ``file_too_large``,
    ``total_too_large``, ``invalid_name``, ``too_many_entries``. The service-managed
    ``.aetherworks/brief.json`` is ignored (it is rewritten from the ledger on every save).
    """
    allowed = set(allowlist)
    files: dict[str, bytes] = {}
    problems: list[dict] = []
    total = 0
    seen = 0

    def walk(directory: Path, prefix: str) -> None:
        nonlocal total, seen
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            problems.append({"path": prefix or ".", "problem": "unreadable"})
            return
        for entry in entries:
            seen += 1
            if seen > MAX_SCAN_ENTRIES:
                problems.append({"path": prefix or ".", "problem": "too_many_entries"})
                return
            rel = f"{prefix}{entry.name}"
            if entry.name.lower() == ".git":
                problems.append({"path": rel, "problem": "git_entry"})
                continue
            if "\\" in entry.name or not entry.name.isprintable():
                problems.append({"path": rel.encode("ascii", "replace").decode(),
                                 "problem": "invalid_name"})
                continue
            if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
                problems.append({"path": rel, "problem": "symlink"})
                continue
            if entry.is_dir(follow_symlinks=False):
                if rel == ".aetherworks" or any(a.startswith(rel + "/") for a in allowed):
                    walk(Path(entry.path), rel + "/")
                else:
                    problems.append({"path": rel + "/", "problem": "not_allowlisted"})
                continue
            if not entry.is_file(follow_symlinks=False):
                problems.append({"path": rel, "problem": "not_a_regular_file"})
                continue
            if rel == BRIEF_PATH:
                continue
            if rel not in allowed:
                problems.append({"path": rel, "problem": "not_allowlisted"})
                continue
            data = _read_regular(Path(entry.path), max_file)
            if data is None:
                problems.append({"path": rel, "problem": "not_a_regular_file"})
            elif len(data) > max_file:
                problems.append({"path": rel, "problem": "file_too_large"})
            else:
                total += len(data)
                files[rel] = data

    if root.is_dir() and not root.is_symlink():
        walk(root, "")
    if total > max_total:
        problems.append({"path": ".", "problem": "total_too_large"})
    return files, problems[:MAX_PROBLEMS]


def _read_regular(path: Path, max_file: int) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        return handle.read(max_file + 1)


def brief_document(brief: str, criteria: list[str]) -> bytes:
    """``.aetherworks/brief.json``: the ledger snapshot, pretty-printed."""
    text = json.dumps({"brief": brief, "criteria": criteria}, indent=2, ensure_ascii=False,
                      sort_keys=True)
    return (text + "\n").encode("utf-8")


# ---- request validation ---------------------------------------------------------------------

def _clean_line(value: object, *, low: int, high: int, what: str) -> str:
    if not isinstance(value, str) or not value.isprintable() or not low <= len(value) <= high \
            or (low and not value.strip()):
        raise Reject(400, f"invalid_{what}")
    return value


def _clean_brief(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 2000 or not value.strip() \
            or any(not (c.isprintable() or c in "\n\t") for c in value):
        raise Reject(400, "invalid_brief")
    return value


def _clean_criteria(value: object) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise Reject(400, "invalid_criteria")
    return [_clean_line(v, low=1, high=300, what="criteria") for v in value]


def _strict(body: object, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(body, dict):
        raise Reject(400, "invalid_json")
    keys = set(body)
    if keys - required - optional:
        raise Reject(400, "unknown_field", fields=sorted(keys - required - optional))
    if required - keys:
        raise Reject(400, "missing_field", fields=sorted(required - keys))
    return body


# ---- service --------------------------------------------------------------------------------

@dataclass(frozen=True)
class ProjectsConfig:
    state_db: Path
    git_root: Path
    worktree_root: Path
    snapshot_root: Path
    starter_dir: Path = STARTERS_DIR / "review-panel"
    learner_user: str = "learner"
    preview_origin: str = "http://127.0.0.1:8790"
    worktree_owner: tuple[int, int] | None = None   # (uid, gid) of the IDE user, e.g. 1000:1000
    git_timeout: float = 60.0


class EvaluatorNotifier:
    """``POST /v1/subjects/<project_id>/deleted`` on the evaluator (mark only; contracts §9)."""

    def __init__(self, url: str | None, token_file: Path | None) -> None:
        self.url, self.token_file = url, token_file

    def notify_deleted(self, project_id: str) -> bool:
        if not self.url or not self.token_file:
            return False
        import http.client
        from urllib.parse import urlsplit

        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
            url = urlsplit(self.url)
            conn = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=5)
            try:
                conn.request("POST", f"/v1/subjects/{project_id}/deleted", body=b"{}", headers={
                    "X-Studio-Service-Token": token, "Content-Type": "application/json",
                    "Idempotency-Key": f"deleted-{project_id}"})
                status = conn.getresponse().status
            finally:
                conn.close()
        except (OSError, ValueError):
            return False
        return 200 <= status < 300


def _rmtree(path: Path) -> None:
    def onexc(func: Callable, target: str, _exc: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(target)

    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path, onexc=onexc)


@dataclass
class ProjectsService:
    config: ProjectsConfig
    forge: ForgeClient
    notifier: EvaluatorNotifier = field(default_factory=lambda: EvaluatorNotifier(None, None))
    ledger: PL.ProjectLedger | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    chown: Callable[[str, int, int], None] | None = None
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _spec: StarterSpec | None = None
    _seed_error: str | None = None
    _git_env: GitEnv | None = None

    # -- lifecycle --
    def startup(self) -> None:
        for path in (self.config.git_root, self.config.worktree_root, self.config.snapshot_root):
            path.mkdir(parents=True, exist_ok=True)
        if self.ledger is None:
            self.ledger = PL.ProjectLedger.open(self.config.state_db)
        self._git_env = GitEnv(self.config.git_root / "hooks-empty",
                               self.config.git_root / "home", self.config.git_timeout).prepare()
        self._spec = load_starter(self.config.starter_dir)
        self.ensure_seeded()
        self.sweep_orphans()
        self.retry_notices()

    # -- recovery sweeps (startup; notices also on each delete request) --
    def sweep_orphans(self) -> list[str]:
        """Retry the Forgejo delete of copies whose creation was compensated but whose repo
        could not be removed then. Returns the project ids now removed."""
        removed = []
        with self._lock:
            for row in self.db.orphans():
                try:
                    self.forge.delete_repo(LEARNER_ORG, row["project_id"])
                except ForgeError:
                    self.db.orphan_retry_failed(row["project_id"])
                    continue
                self.db.orphan_removed(row["project_id"])
                removed.append(row["project_id"])
        return removed

    def retry_notices(self) -> list[str]:
        """Re-send evaluator deletion notices that failed (the endpoint is idempotent)."""
        sent = []
        for project_id in self.db.pending_notices():
            if self.notifier.notify_deleted(project_id):
                self.db.record_notice(project_id)
                sent.append(project_id)
        return sent

    @property
    def spec(self) -> StarterSpec:
        assert self._spec is not None
        return self._spec

    @property
    def db(self) -> PL.ProjectLedger:
        assert self.ledger is not None
        return self.ledger

    def _repo(self, name: str) -> Repo:
        assert self._git_env is not None
        return Repo(self.config.git_root / f"{name}.git", self._git_env)

    def _starter_repo(self) -> Repo:
        return self._repo(f"_starters/{self.spec.starter_id}").init()

    # -- T-B13: idempotent starter seeding --
    def ensure_seeded(self) -> dict[str, Any] | None:
        """Create/push/archive ``starters/<id>`` once; record ``starter_commit``.

        Never overwrites an existing starter whose head differs (``starter_mismatch``)."""
        with self._lock:
            row = self.db.starter(self.spec.starter_id)
            try:
                row = self._seed()
                self._seed_error = None
            except ForgeUnavailable:
                self._seed_error = "forge_unavailable"
            except Reject as rej:
                self._seed_error = rej.error
            except PL.LedgerError as exc:
                self._seed_error = str(exc)
            except (ForgeError, GitError):
                self._seed_error = "seed_failed"
            return row

    def _seed(self) -> dict[str, Any]:
        spec = self.spec
        repo = self._starter_repo()
        expected, _ = repo.commit_files(spec.files, parent=None,
                                        message=starter_commit_message(spec), date=STARTER_DATE)
        info = self.forge.get_repo(STARTER_ORG, spec.starter_id)
        if info is None:
            info = self.forge.create_org_repo(STARTER_ORG, spec.starter_id,
                                              f"Starter: {spec.title} (read-only)")
        head = self.forge.branch_head(STARTER_ORG, spec.starter_id)
        if head is None:
            if info.get("archived"):
                raise Reject(503, "starter_mismatch")
            self.forge.protect_branch(STARTER_ORG, spec.starter_id)
            repo.push(self.forge.git_remote(STARTER_ORG, spec.starter_id), expected,
                      "refs/heads/main", self.forge.git_auth_env())
            head = self.forge.wait_branch_head(STARTER_ORG, spec.starter_id, expected)
        if head != expected:
            raise Reject(503, "starter_mismatch")
        repo.update_ref("refs/heads/main", expected)
        if not info.get("archived"):
            self.forge.set_archived(STARTER_ORG, spec.starter_id, True)
        # Frozen starter tree for the evaluator's presentation check (starters/<id>/<commit>/).
        self._write_snapshot(f"starters/{spec.starter_id}", expected, repo.read_tree(expected))
        return self.db.record_starter(
            starter_id=spec.starter_id, title=spec.title,
            repo=f"{STARTER_ORG}/{spec.starter_id}", starter_commit=expected,
            file_allowlist=spec.allowlist, heading_id=spec.heading_id)

    def _require_starter(self, starter_id: str) -> dict[str, Any]:
        if starter_id != self.spec.starter_id:
            raise Reject(404, "unknown_starter")
        row = self.db.starter(starter_id) or self.ensure_seeded()
        if row is None or self._seed_error == "starter_mismatch":
            raise Reject(503, self._seed_error or "starter_not_seeded")
        return row

    # -- reads --
    def status(self) -> dict[str, Any]:
        starter = self.db.starter(self.spec.starter_id)
        forge: dict[str, Any] = {"reachable": False}
        try:
            repos = self.forge.list_org_repos(STARTER_ORG)
            forge = {"reachable": True, "starters_repo_count": len(repos)}
            if starter:
                forge["starter_head"] = self.forge.branch_head(STARTER_ORG, starter["starter_id"])
        except ForgeError:
            pass
        code = "ok"
        if not forge["reachable"]:
            code = "forge_unavailable"
        elif starter is None:
            code = self._seed_error or "starter_not_seeded"
        elif forge.get("starter_head") != starter["starter_commit"]:
            code = "starter_changed"
        return {"service": "projects", "ready": code == "ok", "code": code,
                "starter_commit": starter["starter_commit"] if starter else None,
                "copies": len(self.db.copies()), "forge": forge}

    def starter_detail(self, starter_id: str) -> dict[str, Any]:
        row = self.db.starter(starter_id) if STARTER_ID_RE.match(starter_id) else None
        if row is None:
            raise Reject(404, "unknown_starter")
        return {"starter_id": row["starter_id"], "title": row["title"],
                "starter_commit": row["starter_commit"],
                "starter_head": self._starter_head(row["starter_id"]),
                "heading_id": row["heading_id"], "entry": self.spec.entry,
                "files": row["file_allowlist"],
                "snapshot": f"starters/{row['starter_id']}/{row['starter_commit']}",
                "forge_url": self.forge.web_link(STARTER_ORG, row["starter_id"])}

    def _starter_head(self, starter_id: str) -> str | None:
        """Live head of ``starters/<id>`` (None when Forgejo is unavailable)."""
        try:
            return self.forge.branch_head(STARTER_ORG, starter_id)
        except ForgeError:
            return None

    def list_starters(self) -> list[dict[str, Any]]:
        return [{"starter_id": s["starter_id"], "title": s["title"],
                 "starter_commit": s["starter_commit"], "files": s["file_allowlist"],
                 "forge_url": self.forge.web_link(STARTER_ORG, s["starter_id"])}
                for s in self.db.starters()]

    def forge_info(self) -> dict[str, Any]:
        repos = [s["repo"] for s in self.db.starters()]
        repos += [c["repo"] for c in self.db.copies()]
        return {"web_url": self.forge.config.web_url, "learner_user": self.config.learner_user,
                "repos": repos}

    def _copy(self, project_id: str) -> dict[str, Any]:
        copy = self.db.copy(project_id) if PROJECT_ID_RE.match(project_id) else None
        if copy is None:
            raise Reject(404, "unknown_project")
        return copy

    def _summary(self, copy: dict[str, Any]) -> dict[str, Any]:
        head = self.db.head_brief(copy["project_id"])
        return {
            "project_id": copy["project_id"], "display_name": copy["display_name"],
            "starter_id": copy["starter_id"], "starter_commit": copy["starter_commit"],
            "repo": copy["repo"], "head_revision": copy["head_revision"],
            "brief": head["brief"], "criteria": head["criteria"],
            "forge_url": self.forge.web_link(LEARNER_ORG, copy["project_id"]),
            "created_at": copy["created_at"],
        }

    def list_projects(self) -> dict[str, Any]:
        return {"projects": [self._summary(c) for c in self.db.copies()]}

    def get_project(self, project_id: str) -> dict[str, Any]:
        copy = self._copy(project_id)
        detail = self._summary(copy)
        detail["revisions"] = [
            {"sha": r["sha"], "parent": r["parent_sha"], "created_at": r["created_at"],
             "brief_hash": r["brief_hash"], "author": r["author"],
             "starter_head_at_save": r["starter_head_at_save"]}
            for r in self.db.revisions(project_id)]
        detail["working"] = self.working_state(copy)
        return detail

    def working_state(self, copy: dict[str, Any]) -> dict[str, Any]:
        """Derived from the work tree on request; never stored as a revision."""
        starter = self.db.starter(copy["starter_id"])
        assert starter is not None
        files, problems = scan_worktree(self._worktree(copy["project_id"]),
                                        starter["file_allowlist"])
        head_files = self._repo(copy["project_id"]).read_tree(copy["head_revision"])
        head_files.pop(BRIEF_PATH, None)
        changed = sorted(p for p in set(files) | set(head_files)
                         if files.get(p) != head_files.get(p))
        return {"dirty": bool(changed or problems), "base_revision": copy["head_revision"],
                "changed_files": changed, "problems": problems}

    def _revision(self, project_id: str, sha: str) -> tuple[dict[str, Any], dict[str, Any]]:
        copy = self._copy(project_id)
        rev = self.db.revision(project_id, sha) if SHA_RE.match(sha) else None
        if rev is None:
            raise Reject(404, "unknown_revision")
        return copy, rev

    def revision_meta(self, project_id: str, sha: str) -> dict[str, Any]:
        """Snapshot metadata for the evaluator (and the Studio)."""
        copy, rev = self._revision(project_id, sha)
        brief = self.db.brief(rev["brief_snapshot_id"])
        return {
            "project_id": project_id, "revision": sha, "parent": rev["parent_sha"],
            "head_revision": copy["head_revision"], "is_head": copy["head_revision"] == sha,
            "starter_id": copy["starter_id"], "starter_commit": copy["starter_commit"],
            "starter_head_at_save": rev["starter_head_at_save"],
            "starter_head": self._starter_head(copy["starter_id"]), "author": rev["author"],
            "brief_hash": brief["brief_hash"], "brief": brief["brief"],
            "criteria": brief["criteria"], "created_at": rev["created_at"],
            "snapshot": rev["snapshot_path"],
        }

    def diff(self, project_id: str, sha: str, against: str) -> dict[str, Any]:
        copy, rev = self._revision(project_id, sha)
        if against not in ("parent", "starter"):
            raise Reject(400, "invalid_against")
        base = copy["starter_commit"] if against == "starter" else rev["parent_sha"]
        starter = self.db.starter(copy["starter_id"])
        assert starter is not None and base is not None
        text = self._repo(project_id).diff(base, sha, starter["file_allowlist"])
        raw = text.encode("utf-8")
        truncated = len(raw) > MAX_DIFF_BYTES
        if truncated:
            text = raw[:MAX_DIFF_BYTES].decode("utf-8", "ignore")
        return {"project_id": project_id, "revision": sha, "against": against, "base": base,
                "diff": text, "truncated": truncated}

    def preview(self, project_id: str, sha: str) -> dict[str, Any]:
        _, rev = self._revision(project_id, sha)
        if not (self.config.snapshot_root / rev["snapshot_path"]).is_dir():
            raise Reject(404, "snapshot_missing")
        origin = self.config.preview_origin.rstrip("/")
        return {"preview_url": f"{origin}/r/{project_id}/{sha}/{self.spec.entry}"}

    # -- filesystem helpers --
    def _worktree(self, project_id: str) -> Path:
        return self.config.worktree_root / project_id

    def _share(self, path: Path, *, directory: bool) -> None:
        """Make a work-tree path usable by the IDE user (UID:GID from config, group-writable)."""
        os.chmod(path, 0o2775 if directory else 0o664)
        owner = self.config.worktree_owner
        chown = self.chown or getattr(os, "chown", None)
        if owner is not None and chown is not None:
            chown(str(path), owner[0], owner[1])

    def _write_worktree_file(self, project_id: str, rel: str, data: bytes) -> None:
        root = self._worktree(project_id)
        target = root / rel
        for parent in reversed(target.relative_to(root).parents):
            directory = root / parent
            if not directory.exists():
                directory.mkdir()
                self._share(directory, directory=True)
        if target.is_symlink():
            target.unlink()
        tmp = target.with_name(f".{target.name}.studio-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        self._share(target, directory=False)

    def _write_snapshot(self, owner: str, sha: str, files: dict[str, bytes]) -> str:
        """Atomic: build in a temp dir on the same volume, rename into place when complete.

        ``owner`` is a project id, or ``starters/<id>`` for the frozen starter tree."""
        rel = f"{owner}/{sha}"
        final = self.config.snapshot_root / owner / sha
        if final.is_dir():
            return rel
        tmp = self.config.snapshot_root / f".tmp-{secrets.token_hex(8)}"
        try:
            tmp.mkdir()
            for path, data in sorted(files.items()):
                target = tmp / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                os.chmod(target, 0o444)
            for directory in [tmp, *(p for p in tmp.rglob("*") if p.is_dir())]:
                os.chmod(directory, 0o755)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.rename(tmp, final)
        finally:
            if tmp.exists():
                _rmtree(tmp)
        return rel

    # -- T-B15: create copy --
    def create_project(self, body: object) -> tuple[int, dict[str, Any]]:
        req = _strict(body, {"starter_id", "display_name", "brief", "criteria"})
        if not isinstance(req["starter_id"], str):
            raise Reject(400, "invalid_starter_id")
        display = _clean_line(req["display_name"], low=1, high=60, what="display_name")
        brief = _clean_brief(req["brief"])
        criteria = _clean_criteria(req["criteria"])
        with self._lock:
            starter = self._require_starter(req["starter_id"])
            project_id = "prj-" + secrets.token_hex(6)
            repo = self._repo(project_id).init()
            starter_sha = starter["starter_commit"]
            self._ensure_objects(repo, starter_sha)
            files = repo.read_tree(starter_sha)
            files[BRIEF_PATH] = brief_document(brief, criteria)
            sha, tree = repo.commit_files(
                files, parent=starter_sha,
                message=f"Create {project_id} from {starter['starter_id']}@{starter_sha[:12]}")
            created = False
            try:
                starter_head = self.forge.branch_head(STARTER_ORG, starter["starter_id"])
                self.forge.create_org_repo(LEARNER_ORG, project_id, f"Learner copy: {display}")
                created = True
                self.forge.protect_branch(LEARNER_ORG, project_id)
                repo.push(self.forge.git_remote(LEARNER_ORG, project_id), sha, "refs/heads/main",
                          self.forge.git_auth_env())
                if self.forge.wait_branch_head(LEARNER_ORG, project_id, sha) != sha:
                    raise Reject(502, "push_not_visible")
            except (ForgeError, GitError, Reject) as exc:
                if created:
                    try:
                        self.forge.delete_repo(LEARNER_ORG, project_id)
                    except ForgeError:
                        pass
                _rmtree(repo.git_dir)
                if isinstance(exc, Reject):
                    raise
                if isinstance(exc, ForgeUnavailable):
                    raise Reject(503, "forge_unavailable") from None
                raise Reject(502, "push_failed" if isinstance(exc, GitError)
                             else "forge_error") from None
            # Recorded only after the push succeeded. Any failure from here on is compensated:
            # the pushed repo and every partial local artifact are removed (503).
            try:
                repo.update_ref("refs/heads/main", sha)
                snapshot = self._write_snapshot(project_id, sha, files)
                root = self._worktree(project_id)
                root.mkdir()
                self._share(root, directory=True)
                for rel, data in files.items():
                    self._write_worktree_file(project_id, rel, data)
                self.db.create_copy(
                    project_id=project_id, display_name=display,
                    starter_id=starter["starter_id"], starter_commit=starter_sha, brief=brief,
                    criteria=criteria, brief_snapshot_id="brf-" + secrets.token_hex(6),
                    revision={"sha": sha, "parent_sha": starter_sha, "tree_sha": tree,
                              "starter_head_at_save": starter_head, "author": "initial",
                              "snapshot_path": snapshot})
            except Exception as exc:  # noqa: BLE001 - compensate, then a sanitized 503
                stage = "ledger" if isinstance(exc, (sqlite3.Error, PL.LedgerError)) \
                    else "local_state"
                self._compensate_copy(project_id, f"{stage}_write_failed")
                raise Reject(503, "copy_setup_failed", stage=stage) from None
            copy = self.db.copy(project_id)
            assert copy is not None
            return 201, self._summary(copy)

    def _compensate_copy(self, project_id: str, reason: str) -> None:
        """Undo a copy whose push succeeded but whose local setup failed."""
        for path in (self.config.snapshot_root / project_id, self._worktree(project_id),
                     self._repo(project_id).git_dir):
            try:
                _rmtree(path)
            except OSError:
                pass
        for tmp in self.config.snapshot_root.glob(".tmp-*"):
            try:
                _rmtree(tmp)
            except OSError:
                pass
        try:
            self.forge.delete_repo(LEARNER_ORG, project_id)
        except ForgeError:
            self.db.record_orphan(project_id, reason)  # retried by sweep_orphans()

    def _ensure_objects(self, repo: Repo, sha: str) -> None:
        if repo.has_commit(sha):
            return
        local = self._starter_repo()
        if local.has_commit(sha):
            repo.fetch_into(local.git_dir.as_uri(), sha, "refs/studio/starter", {})
            return
        try:
            repo.fetch_into(self.forge.git_remote(STARTER_ORG, self.spec.starter_id),
                            "refs/heads/main", "refs/studio/starter", self.forge.git_auth_env())
        except GitError:
            raise Reject(503, "starter_unavailable") from None
        if not repo.has_commit(sha):
            raise Reject(503, "starter_changed")

    # -- T-B16: save revision --
    def save_revision(self, project_id: str, body: object) -> tuple[int, dict[str, Any]]:
        req = _strict(body, {"base_revision"}, {"message", "brief", "criteria"})
        base = req["base_revision"]
        if not isinstance(base, str) or not SHA_RE.match(base):
            raise Reject(400, "invalid_base_revision")
        message = "Save revision"
        if "message" in req:
            message = _clean_line(req["message"], low=1, high=200, what="message")
        with self._lock:
            copy = self._copy(project_id)
            head = copy["head_revision"]
            repo = self._repo(project_id)
            if base != head:  # (1) compare-and-save: no write
                changed: list[str] = []
                if self.db.revision(project_id, base):
                    changed = repo.changed_paths(base, head)
                raise Reject(409, "stale_base", head_revision=head, changed_since=changed)
            starter = self.db.starter(copy["starter_id"])
            assert starter is not None
            files, problems = scan_worktree(self._worktree(project_id),
                                            starter["file_allowlist"])
            if problems:  # (2) validation: work tree unchanged, nothing written
                raise Reject(422, "invalid_working_copy", problems=problems)
            current = self.db.head_brief(project_id)
            brief = _clean_brief(req["brief"]) if "brief" in req else current["brief"]
            criteria = _clean_criteria(req["criteria"]) if "criteria" in req \
                else current["criteria"]
            brief_changed = PL.brief_hash(brief, criteria) != current["brief_hash"]
            head_files = repo.read_tree(head)
            head_files.pop(BRIEF_PATH, None)
            if files == head_files and not brief_changed:  # (3)
                return 200, {"revision": head, "unchanged": True}
            try:
                forge_head = self.forge.wait_branch_head(LEARNER_ORG, project_id, head,
                                                         timeout=5.0)
                starter_head = self.forge.branch_head(STARTER_ORG, copy["starter_id"])
            except ForgeUnavailable:
                raise Reject(503, "forge_unavailable") from None
            except ForgeError:
                raise Reject(502, "forge_error") from None
            if forge_head != head:
                raise Reject(409, "forge_head_mismatch", head_revision=head)
            files[BRIEF_PATH] = brief_document(brief, criteria)
            sha, tree = repo.commit_files(files, parent=head, message=message)
            try:  # (4) push; the revision exists only once Forgejo has it
                repo.push(self.forge.git_remote(LEARNER_ORG, project_id), sha, "refs/heads/main",
                          self.forge.git_auth_env())
            except GitError:
                raise Reject(502, "push_failed") from None
            repo.update_ref("refs/heads/main", sha)
            snapshot = self._write_snapshot(project_id, sha, files)
            new_brief = None
            snapshot_id = self.db.revision(project_id, head)["brief_snapshot_id"]  # type: ignore
            if brief_changed:
                snapshot_id = "brf-" + secrets.token_hex(6)
                new_brief = (brief, criteria, snapshot_id)
            self.db.add_revision(
                project_id=project_id, expected_head=head, new_brief=new_brief,
                revision={"sha": sha, "parent_sha": head, "tree_sha": tree,
                          "brief_snapshot_id": snapshot_id, "starter_head_at_save": starter_head,
                          "author": "learner-save", "snapshot_path": snapshot})
            if brief_changed:
                self._write_worktree_file(project_id, BRIEF_PATH, files[BRIEF_PATH])
            return 201, {"revision": sha, "parent": head,
                         "brief_hash": PL.brief_hash(brief, criteria)}

    # -- T-B27: export and confirmed deletion --
    def export(self, project_id: str, body: object) -> bytes:
        _strict(body, set())
        with self._lock:
            copy = self._copy(project_id)
            repo = self._repo(project_id)
            buffer = io.BytesIO()
            with tempfile.TemporaryDirectory(prefix="studio-export-") as tmp:
                bundle = Path(tmp) / f"{project_id}.bundle"
                repo.bundle(bundle)
                briefs = []
                for rev in reversed(self.db.revisions(project_id, limit=10_000)):
                    snap = self.db.brief(rev["brief_snapshot_id"])
                    briefs.append({"revision": rev["sha"], "parent": rev["parent_sha"],
                                   "created_at": rev["created_at"], "brief": snap["brief"],
                                   "criteria": snap["criteria"], "brief_hash": snap["brief_hash"]})
                manifest = {"project_id": project_id, "display_name": copy["display_name"],
                            "starter_id": copy["starter_id"],
                            "starter_commit": copy["starter_commit"],
                            "head_revision": copy["head_revision"], "revisions": briefs}
                with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.write(bundle, f"{project_id}.bundle")
                    archive.writestr("briefs.json", json.dumps(manifest, indent=2,
                                                               ensure_ascii=False))
            self.db.mark_exported(project_id)
            return buffer.getvalue()

    def _affected(self, copy: dict[str, Any]) -> dict[str, Any]:
        project_id = copy["project_id"]
        return {"repo": copy["repo"], "working_copy": f"learner-projects/{project_id}",
                "snapshots": self.db.all_revision_shas(project_id), "proposals": 0,
                "runs_bound": None, "checks_bound": None}

    RETAINED = ("runs and their evidence", "evaluation records",
                "deletion record (projects ledger)")

    def delete_preview(self, project_id: str, body: object) -> tuple[int, dict[str, Any]]:
        _strict(body, set())
        with self._lock:
            copy = self._copy(project_id)
            affected = self._affected(copy)
            token = secrets.token_urlsafe(24)
            expires = (self.clock() + TOKEN_TTL).isoformat(timespec="microseconds")
            self.db.add_deletion_token(token_hash=_token_hash(token), project_id=project_id,
                                       affected=affected, expires_at=expires)
            return 200, {"project_id": project_id, "confirm_token": token, "expires_at": expires,
                         "affected": affected, "retained": list(self.RETAINED),
                         "export": {"offered": True, "required": False,
                                    "path": f"projects/{project_id}/export"}}

    def delete(self, project_id: str, body: object) -> tuple[int, dict[str, Any]]:
        req = _strict(body, set(), {"confirm_token"})
        self.retry_notices()
        with self._lock:
            copy = self._copy(project_id)
            token = req.get("confirm_token")
            row = self.db.deletion_token(_token_hash(token)) if isinstance(token, str) else None
            if row is None or row["project_id"] != project_id or row["used_at"] \
                    or datetime.fromisoformat(row["expires_at"]) <= self.clock():
                raise Reject(409, "invalid_confirm_token")
            try:
                self.forge.delete_repo(LEARNER_ORG, project_id)
            except ForgeUnavailable:
                raise Reject(503, "forge_unavailable") from None
            except ForgeError:
                raise Reject(502, "forge_error") from None
            affected = self._affected(copy)
            _rmtree(self._worktree(project_id))
            _rmtree(self._repo(project_id).git_dir)
            _rmtree(self.config.snapshot_root / project_id)
            notified = self.notifier.notify_deleted(project_id)
            deleted_at = self.db.complete_deletion(project_id=project_id,
                                                   token_hash=row["token_hash"],
                                                   affected=affected, evaluator_notified=notified)
            return 200, {"project_id": project_id, "deleted": True, "deleted_at": deleted_at,
                         "removed": {"repo": copy["repo"],
                                     "working_copy": affected["working_copy"],
                                     "snapshots": len(affected["snapshots"])},
                         "retained": list(self.RETAINED), "evaluator_notified": notified}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
