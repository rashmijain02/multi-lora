"""Helpers for the slice-A user-path acceptance test (T-A01).

Runs inside the ``acceptance`` Compose service (Playwright image), which shares the ingress
container's network namespace, so the WebUI is ``http://127.0.0.1:8787`` exactly as for a
learner. Everything here is stdlib except the Playwright objects passed in by the test.

Environment (set in ``compose.yaml``; see SELECTORS.md "Runtime contract"):
  STUDIO_BASE_URL             default http://127.0.0.1:8787
  STUDIO_UP_STARTED_AT        epoch seconds written by whoever ran ``compose up`` (timer start)
  STUDIO_ACCEPTANCE_PHASE     main | failure | interrupt-start | interrupt-check | persistence
  STUDIO_PERSONADESK_DB       PersonaDesk SQLite, read-only mount
  STUDIO_LEDGER_DB            run ledger SQLite, read-only mount
  STUDIO_WEBUI_PASSWORD_FILE  generated WebUI password, read-only mount
  STUDIO_RESULTS_DIR          shared with the host wrapper: probe results in, state/results out

Slice B adds (all optional for slice A; see SELECTORS.md "Runtime contract used by the slice-B
harness"):
  STUDIO_FORGE_URL / STUDIO_IDE_URL / STUDIO_PREVIEW_URL   ingress origins 8788 / 8789 / 8790
  STUDIO_PROJECTS_DB, STUDIO_EVALUATIONS_DB, STUDIO_RUN_EXPORTS   read-only test mounts
  STUDIO_FORGE_LEARNER_PASSWORD, STUDIO_IDE_PASSWORD   passed by the host wrapper, never on disk
  STUDIO_STOPPED_SERVICE      b-degraded phase: the one service the wrapper stopped
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

CSRF_HEADER = "X-Hermes-CSRF-Token"
CONTROL = "/api/extensions/aetherworks-studio/sidecar/v1/"
HUB = "/api/extensions/workshop-hub/sidecar/v1/"
WORKBENCH = "/api/extensions/personadesk/sidecar/v1/"
EXTENSIONS = ("workshop-hub", "personadesk", "aetherworks-studio")
EXERCISE_ID = "priya-review"
PERSONA = "pd-priya"
FIXTURE_ID = "priya-001"
POLICY_ID = "policy:support-escalation"
BODY_MARKERS = ("KI-2211", "ESC-PRIYA-001", "2026-10-20T19:00:00+00:00")
TIMER_LIMIT_S = 300
ALLOWED_SCHEMES = ("data", "blob", "about")


# --------------------------------------------------------------------------- configuration

@dataclass(frozen=True)
class Config:
    base_url: str
    up_started_at: float | None
    phase: str
    personadesk_db: Path
    ledger_db: Path
    password_file: Path
    results_dir: Path
    forge_url: str = "http://127.0.0.1:8788"
    ide_url: str = "http://127.0.0.1:8789"
    preview_url: str = "http://127.0.0.1:8790"
    projects_db: Path = Path("/mnt/project-state/projects.sqlite3")
    evaluations_db: Path = Path("/mnt/evaluation-state/evaluations.sqlite3")
    run_exports: Path = Path("/mnt/run-exports")
    stopped_service: str = ""

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""

    @property
    def port(self) -> int:
        return urlsplit(self.base_url).port or 80


def load_config() -> Config:
    started = os.environ.get("STUDIO_UP_STARTED_AT", "").strip()
    return Config(
        base_url=os.environ.get("STUDIO_BASE_URL", "http://127.0.0.1:8787").rstrip("/"),
        up_started_at=float(started) if started else None,
        phase=os.environ.get("STUDIO_ACCEPTANCE_PHASE", "main"),
        personadesk_db=Path(os.environ.get("STUDIO_PERSONADESK_DB",
                                           "/mnt/personadesk-state/pd-priya.db")),
        ledger_db=Path(os.environ.get("STUDIO_LEDGER_DB", "/mnt/playground-state/ledger.sqlite3")),
        password_file=Path(os.environ.get("STUDIO_WEBUI_PASSWORD_FILE",
                                          "/mnt/webui-state/webui-password.txt")),
        results_dir=Path(os.environ.get("STUDIO_RESULTS_DIR", "/results")),
        forge_url=os.environ.get("STUDIO_FORGE_URL", "http://127.0.0.1:8788").rstrip("/"),
        ide_url=os.environ.get("STUDIO_IDE_URL", "http://127.0.0.1:8789").rstrip("/"),
        preview_url=os.environ.get("STUDIO_PREVIEW_URL", "http://127.0.0.1:8790").rstrip("/"),
        projects_db=Path(os.environ.get("STUDIO_PROJECTS_DB",
                                        "/mnt/project-state/projects.sqlite3")),
        evaluations_db=Path(os.environ.get("STUDIO_EVALUATIONS_DB",
                                           "/mnt/evaluation-state/evaluations.sqlite3")),
        run_exports=Path(os.environ.get("STUDIO_RUN_EXPORTS", "/mnt/run-exports")),
        stopped_service=os.environ.get("STUDIO_STOPPED_SERVICE", "").strip(),
    )


# --------------------------------------------------------------------------- WebUI HTTP API

@dataclass
class Response:
    status: int
    body: object
    headers: dict

    def json(self) -> dict:
        assert isinstance(self.body, (dict, list)), f"expected JSON, got HTTP {self.status}"
        return self.body  # type: ignore[return-value]


@dataclass
class WebUI:
    """Minimal WebUI client. ``browser=True`` adds same-origin provenance like a page fetch."""

    cfg: Config
    cookie: str = ""
    csrf: str = ""
    sent: list = field(default_factory=list)

    def request(self, method: str, path: str, *, body=None, headers=None, browser=True,
                cookie=True, csrf=True, raw_body: bytes | None = None) -> Response:
        hdrs = {"Accept": "application/json"}
        if browser:
            hdrs["Origin"] = self.cfg.base_url
            hdrs["Referer"] = self.cfg.base_url + "/"
        if cookie and self.cookie:
            hdrs["Cookie"] = self.cookie
        if csrf and self.csrf and method not in ("GET", "HEAD"):
            hdrs[CSRF_HEADER] = self.csrf
        data = raw_body
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode()
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        hdrs.update(headers or {})
        hdrs = {k: v for k, v in hdrs.items() if v is not None}
        conn = http.client.HTTPConnection(self.cfg.host, self.cfg.port, timeout=20)
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            payload = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()
        try:
            parsed = json.loads(payload) if payload else None
        except ValueError:
            parsed = payload.decode("utf-8", "replace")
        self.sent.append((method, path, resp.status))
        return Response(resp.status, parsed, resp_headers)

    # -- auth and consent (same calls as ux-workspace/scripts/start_workspace.py) ----------

    def login(self, password: str) -> Response:
        resp = self.request("POST", "/api/auth/login", body={"password": password},
                            csrf=False, cookie=False)
        cookie = SimpleCookie(resp.headers.get("set-cookie", ""))
        self.cookie = "; ".join(f"{k}={m.value}" for k, m in cookie.items())
        self.cookie_attrs = {k: {"httponly": bool(m["httponly"]), "samesite": m["samesite"],
                                 "path": m["path"] or "/"} for k, m in cookie.items()}
        if resp.status == 200:
            self.csrf = self.fetch_csrf()
        return resp

    def fetch_csrf(self) -> str:
        """The per-session CSRF token is embedded in the index shell (``csrfToken:"..."``)."""
        resp = self.request("GET", "/", browser=False)
        text = resp.body if isinstance(resp.body, str) else ""
        match = re.search(r'csrfToken:("(?:[^"\\]|\\.)*")', text)
        return json.loads(match.group(1)) if match else ""

    def grant_consent(self, ext_id: str) -> Response:
        return self.request("POST", "/api/extensions/sidecar-proxy-consent",
                            body={"id": ext_id, "approved": True})

    def cookies_for_browser(self) -> list[dict]:
        """The session cookie exactly as the server set it (HttpOnly, SameSite, Path), so the
        browser jar matches a real sign-in (an HttpOnly cookie cannot be overwritten by page
        script on another 127.0.0.1 port; b09 cookie tossing depends on that)."""
        out = []
        attrs = getattr(self, "cookie_attrs", {})
        for k, m in SimpleCookie(self.cookie).items():
            a = attrs.get(k, {})
            c = {"name": k, "value": m.value, "domain": urlsplit(self.cfg.base_url).hostname,
                 "path": a.get("path") or "/", "httpOnly": bool(a.get("httponly"))}
            if (a.get("samesite") or "").capitalize() in ("Strict", "Lax", "None"):
                c["sameSite"] = a["samesite"].capitalize()
            out.append(c)
        return out

    # -- control API --------------------------------------------------------------------

    def control(self, method: str, sub: str, **kw) -> Response:
        return self.request(method, CONTROL + sub, **kw)

    def post_run(self, body: dict, key: str | None = None, **kw) -> Response:
        headers = {"Idempotency-Key": key or new_idempotency_key()}
        headers.update(kw.pop("headers", {}) or {})
        return self.control("POST", "runs", body=body, headers=headers, **kw)


def runs_list(resp: Response) -> list[dict]:
    assert resp.status == 200, f"GET runs: HTTP {resp.status}"
    body = resp.body
    runs = body.get("runs") if isinstance(body, dict) else body
    assert isinstance(runs, list), "GET runs must return a list (or {'runs': [...]})"
    return runs


def new_idempotency_key() -> str:
    return "acc-" + uuid.uuid4().hex[:24]


def run_body(subject_revision: str, **extra) -> dict:
    body = {"exercise_id": EXERCISE_ID, "subject_revision": subject_revision, "mode": "rehearsal"}
    body.update(extra)
    return body


def read_password(cfg: Config) -> str:
    assert cfg.password_file.is_file(), (
        f"WebUI password file missing at {cfg.password_file} (T-A39 must always set one)")
    password = cfg.password_file.read_text(encoding="utf-8").strip()
    assert password, "WebUI password file is empty"
    return password


# --------------------------------------------------------------------------- catalog shape

def catalog_entries(catalog: dict) -> list[dict]:
    entries = catalog.get("entries", catalog.get("items"))
    assert isinstance(entries, list), "GET catalog must return a list of entries"
    return entries


def kpi_value(catalog: dict, name: str):
    kpis = catalog.get("kpis") or {}
    assert name in kpis, f"GET catalog has no KPI {name!r}"
    value = kpis[name]
    return value.get("value") if isinstance(value, dict) else value


def card_key(entry: dict) -> str:
    return entry.get("exercise_id") or entry["workshop_id"]


def starter_revision(catalog: dict) -> str:
    for entry in catalog_entries(catalog):
        if entry.get("exercise_id") == EXERCISE_ID:
            rev = entry.get("subject_revision") or entry.get("starter_revision")
            assert rev, "priya-review catalog entry has no starter revision"
            return rev
    raise AssertionError("catalog has no priya-review entry")


# --------------------------------------------------------------------------- read-only DBs

def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _count(path: Path, table: str) -> int:
    """Row count; a database that does not exist yet counts as zero rows (fresh volume)."""
    if not path.exists():
        return 0
    with _connect_ro(path) as conn:
        try:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return 0
            raise


def _one(path: Path, sql: str, args: tuple) -> dict | None:
    assert path.exists(), f"database not found: {path}"
    with _connect_ro(path) as conn:
        row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def job_count(cfg: Config) -> int:
    return _count(cfg.personadesk_db, "jobs")


def run_count(cfg: Config) -> int:
    return _count(cfg.ledger_db, "runs")


def db_job(cfg: Config, job_id: str) -> dict | None:
    return _one(cfg.personadesk_db, "SELECT * FROM jobs WHERE job_id = ?", (job_id,))


def db_draft(cfg: Config, job_id: str) -> dict | None:
    draft = _one(cfg.personadesk_db,
                 "SELECT * FROM drafts WHERE job_id = ? ORDER BY revision DESC LIMIT 1", (job_id,))
    if draft:
        for key in ("evidence", "blocked_actions", "uncertainties"):
            draft[key] = json.loads(draft[key])
    return draft


def ledger_run(cfg: Config, run_id: str) -> dict | None:
    return _one(cfg.ledger_db, "SELECT * FROM runs WHERE run_id = ?", (run_id,))


def policy_ref(evidence: list[dict]) -> dict:
    for ref in evidence:
        if ref.get("source_id") == POLICY_ID or ref.get("id") == POLICY_ID:
            return ref
    raise AssertionError(f"{POLICY_ID} missing from evidence")


def counts(cfg: Config) -> tuple[int, int]:
    return job_count(cfg), run_count(cfg)


# --------------------------------------------------------------------------- browser

def tid(name: str) -> str:
    """The only selector form the test uses."""
    return f'[data-testid="{name}"]'


class RequestLog:
    """Records every browser request; anything not on the Studio origin is a violation."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.urls: list[str] = []
        self.run_posts: list[dict] = []

    def attach(self, context) -> None:
        context.on("request", self._on_request)

    def _on_request(self, request) -> None:
        self.urls.append(request.url)
        if request.method == "POST" and request.url.split("?")[0].endswith(CONTROL + "runs"):
            self.run_posts.append({"key": request.headers.get("idempotency-key"),
                                   "body": request.post_data})

    def violations(self) -> list[str]:
        bad = []
        for url in self.urls:
            parts = urlsplit(url)
            if parts.scheme in ALLOWED_SCHEMES:
                continue
            if parts.scheme in ("http", "https", "ws", "wss") and parts.hostname == "127.0.0.1":
                continue
            bad.append(url)
        return bad


def wait_until(predicate, timeout: float, interval: float = 0.5, what: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what} (last={last!r})")


def tab_to(page, testid: str, max_tabs: int = 300) -> None:
    """Keyboard-only navigation: press Tab until the element with ``testid`` has focus."""
    for _ in range(max_tabs):
        current = page.evaluate(
            "() => document.activeElement && document.activeElement.getAttribute('data-testid')")
        if current == testid:
            return
        page.keyboard.press("Tab")
    raise AssertionError(f"{testid} is not reachable with Tab within {max_tabs} presses")


def active_testid(page) -> str | None:
    return page.evaluate(
        "() => document.activeElement && document.activeElement.getAttribute('data-testid')")


def has_horizontal_scroll(page) -> bool:
    return bool(page.evaluate(
        "() => document.documentElement.scrollWidth > window.innerWidth + 1"))


def _rgb(value: str) -> tuple[float, float, float, float]:
    nums = [float(x) for x in re.findall(r"[\d.]+", value)]
    assert len(nums) >= 3, f"cannot parse colour {value!r}"
    return nums[0], nums[1], nums[2], nums[3] if len(nums) > 3 else 1.0


def contrast_ratio(fg: str, bg: str) -> float:
    def lum(c):
        r, g, b, _ = _rgb(c)
        out = []
        for ch in (r, g, b):
            ch /= 255
            out.append(ch / 12.92 if ch <= 0.03928 else ((ch + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]
    a, b = lum(fg), lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


# --------------------------------------------------------------------------- shared results

def load_json(cfg: Config, name: str) -> dict:
    path = cfg.results_dir / name
    assert path.is_file(), f"{name} not found in results dir (written by run_acceptance.py)"
    return json.loads(path.read_text(encoding="utf-8"))


def load_state(cfg: Config) -> dict:
    path = cfg.results_dir / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_state(cfg: Config, state: dict) -> None:
    cfg.results_dir.mkdir(parents=True, exist_ok=True)
    (cfg.results_dir / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True),
                                               encoding="utf-8")


# =========================================================================== slice B (T-B02)

STARTER_ID = "review-panel"
STARTER_ORG = "starters"
LEARNER_ORG = "learners"
INGRESS_PORTS = (8787, 8788, 8789, 8790)
PROJECT_ID_RE = re.compile(r"^prj-[0-9a-f]{12}$")
EVALUATION_ID_RE = re.compile(r"^evl-[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PREVIEW_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
               "connect-src 'none'; form-action 'none'; frame-ancestors http://127.0.0.1:8787; "
               "sandbox allow-scripts")
PREVIEW_HEADERS = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
                   "cache-control": "no-store"}
# Third-party markup (not Studio contracts; see SELECTORS.md). One place to fix a drift.
IDE_WORKBENCH = ".monaco-workbench"
IDE_PASSWORD_INPUT = "input[type=password]"
IDE_TRUST_BUTTON = re.compile(r"yes, i trust", re.IGNORECASE)
IDE_QUICK_OPEN_ROW = ".quick-input-list .monaco-list-row"
IDE_EDITOR = ".monaco-editor"
IDE_EDITOR_FOCUSED = ".monaco-editor.focused"
FORGE_LOGIN_USER = "#user_name"
FORGE_LOGIN_PASSWORD = "#password"


def env_secret(name: str) -> str:
    """A secret the host wrapper passed by env name only; never logged, never on disk."""
    value = os.environ.get(name, "").strip()
    assert value, f"{name} not provided by run_acceptance.py (secret file missing in its volume?)"
    return value


def http_call(url: str, method: str = "GET", *, headers=None, body: bytes | None = None,
              timeout: float = 20, parse: bool = True) -> Response:
    """Plain HTTP request to any ingress origin; body kept raw (bytes) unless it is JSON."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        payload = resp.read()
        # keep every Set-Cookie (getheaders() lists repeats)
        raw_headers = resp.getheaders()
    finally:
        conn.close()
    hdrs = {}
    for k, v in raw_headers:
        k = k.lower()
        hdrs[k] = f"{hdrs[k]}\n{v}" if k in hdrs else v
    parsed: object = payload
    if parse and "json" in hdrs.get("content-type", ""):
        try:
            parsed = json.loads(payload)
        except ValueError:
            pass
    return Response(resp.status, parsed, hdrs)


def items(resp: Response, key: str) -> list[dict]:
    """A list endpoint answers a list or ``{key: [...]}``."""
    assert resp.status == 200, f"list {key}: HTTP {resp.status} {str(resp.body)[:160]!r}"
    body = resp.body
    out = body.get(key) if isinstance(body, dict) else body
    assert isinstance(out, list), f"expected a list (or {{{key!r}: [...]}}), got {type(body)}"
    return out


def post_control(api: WebUI, sub: str, body: dict, key: str | None = None, **kw) -> Response:
    headers = {"Idempotency-Key": key or new_idempotency_key()}
    headers.update(kw.pop("headers", {}) or {})
    return api.control("POST", sub, body=body, headers=headers, **kw)


def canonical_sha256(obj) -> str:
    import hashlib
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- Forgejo
#
# Three distinct readers, never mixed:
#   ForgeTruth  operator-side ground truth (repos, heads, file bytes, users), read-only, answered
#               by run_acceptance.py on the host with `docker compose exec -T forgejo` (git /
#               forgejo CLI). NOT learner authority; recorded as such in forge-reads.json.
#   Forge       HTTP through ingress 8788: anonymous (what an outsider sees) or with a learner
#               access token minted in the web UI (forge_mint_learner_token), for authority checks.
#   forge_*     the learner's browser session (sign-in, token minting) and git over HTTP.
# HTTP basic auth with a password is disabled in Forgejo (forgejo/app.ini), so a 401 for a
# password is an authentication refusal and is never counted as an authorization refusal.

FORGE_RPC_DIR = "forge-rpc"
FORGE_SESSION_COOKIE = "aw_forge_session"
FORGE_LOGIN_SUBMIT = 'form[action="/user/login"] button.primary'
FORGE_TOKEN_NAME = "#name"
FORGE_TOKEN_RESOURCE_ALL = "#resource-all"
FORGE_TOKEN_SCOPE = "#access-token-scope-{}"
FORGE_TOKEN_SUBMIT = "#scoped-access-submit"
FORGE_TOKEN_FLASH = ".flash-info p"
FORGE_REGISTRATION_OFF = "Registration is disabled"


class ForgeTruth:
    """Operator-side, read-only Forgejo ground truth through the host wrapper's relay.

    The test writes ``<results>/forge-rpc/<id>.req.json``; run_acceptance.py (which is polling
    while the phase runs) answers ``<id>.resp.json`` from ``docker compose exec -T forgejo``.
    """

    def __init__(self, cfg: Config, timeout: float = 90):
        self.dir = cfg.results_dir / FORGE_RPC_DIR
        self.timeout = timeout

    def _ask(self, op: str, *args: str):
        rid = uuid.uuid4().hex
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f"{rid}.req.tmp"
        tmp.write_text(json.dumps({"op": op, "args": list(args)}), encoding="utf-8")
        os.replace(tmp, self.dir / f"{rid}.req.json")
        resp = self.dir / f"{rid}.resp.json"
        deadline = time.monotonic() + self.timeout
        while not resp.exists():
            assert time.monotonic() < deadline, (
                f"operator read {op} not answered (run the test through run_acceptance.py)")
            time.sleep(0.1)
        data = json.loads(resp.read_text(encoding="utf-8"))
        resp.unlink(missing_ok=True)
        assert data.get("ok"), f"operator read {op}{list(args)} failed: {data.get('error')}"
        return data.get("value")

    def org_repos(self, org: str) -> list[str]:
        return sorted(self._ask("repos", org))

    def head(self, owner: str, repo: str, branch: str = "main") -> str:
        sha = self._ask("head", owner, repo, branch)
        assert sha, f"Forgejo {owner}/{repo}@{branch} missing (operator read)"
        return sha

    def raw(self, owner: str, repo: str, ref: str, path: str) -> bytes | None:
        import base64
        value = self._ask("raw", owner, repo, ref, path)
        return None if value is None else base64.b64decode(value)

    def exists(self, owner: str, repo: str) -> bool:
        return bool(self._ask("exists", owner, repo))

    def users(self) -> list[str]:
        return sorted(self._ask("users"))

    def log_has(self, key: str) -> bool:
        """An allowlisted Forgejo log line (run_acceptance.FORGE_LOG_LINES) since the stack
        came up."""
        return bool(self._ask("log", key))


class Forge:
    """Forgejo HTTP through ingress 8788: anonymous, or with a learner access token."""

    def __init__(self, cfg: Config, token: str | None = None):
        self.base = cfg.forge_url
        self.auth = f"token {token}" if token else None

    def call(self, method: str, path: str, body=None, *, anonymous: bool = False,
             parse: bool = True, headers=None) -> Response:
        hdrs = {"Accept": "application/json"}
        if self.auth and not anonymous:
            hdrs["Authorization"] = self.auth
        hdrs.update(headers or {})
        data = None
        if isinstance(body, bytes):
            data = body
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        return http_call(self.base + path, method, headers=hdrs, body=data, parse=parse)

    def try_push_file(self, owner: str, repo: str, path: str) -> Response:
        """A write to ``main`` through the contents API (same permission and protection checks
        as a git push); must be refused for the learner."""
        import base64
        body = {"content": base64.b64encode(b"learner write probe\n").decode(),
                "branch": "main", "message": "learner push probe"}
        return self.call("POST", f"/api/v1/repos/{owner}/{repo}/contents/{path}", body)


def forge_sign_in(context, cfg: Config, user: str, password: str):
    """Sign in to Forgejo in the learner's browser context; returns the (open) page."""
    page = context.new_page()
    page.goto(cfg.forge_url + "/user/login")
    if "/user/login" not in page.url:  # already signed in: Forgejo redirects away
        assert any(c["name"] == FORGE_SESSION_COOKIE for c in context.cookies(cfg.forge_url))
        return page
    page.fill(FORGE_LOGIN_USER, user)
    page.fill(FORGE_LOGIN_PASSWORD, password)
    page.locator(FORGE_LOGIN_SUBMIT).click()
    page.wait_for_load_state()
    assert "/user/login" not in page.url, "Forgejo sign-in failed"
    return page


def forge_mint_learner_token(context, cfg: Config, user: str, password: str, name: str,
                             scopes=("repository", "organization", "user")) -> str:
    """Known gap: the learner CAN mint an access token in the web settings (API token creation
    needs basic auth, which is off). Minted with write scopes, so a later refusal is the
    learner's authorization, not the token's scope."""
    page = forge_sign_in(context, cfg, user, password)
    try:
        page.goto(cfg.forge_url + "/user/settings/applications/tokens/new")
        page.fill(FORGE_TOKEN_NAME, name)
        page.locator(FORGE_TOKEN_RESOURCE_ALL).check(force=True)
        for scope in scopes:
            page.select_option(FORGE_TOKEN_SCOPE.format(scope), f"write:{scope}", force=True)
        page.locator(FORGE_TOKEN_SUBMIT).click()
        page.wait_for_load_state()
        token = page.locator(FORGE_TOKEN_FLASH).first.inner_text().strip()
    finally:
        page.close()
    assert SHA_RE.match(token), "no access token shown after minting"
    return token


def _redact(textval: str, *secrets: str) -> str:
    for s in secrets:
        if s:
            textval = textval.replace(s, "<redacted>")
    return textval


def forge_git_push(cfg: Config, owner: str, repo: str, user: str, token: str,
                   password: str) -> dict:
    """Clone ``owner/repo`` with the learner token, commit one file, then push to ``main``
    first with the learner PASSWORD and then with the TOKEN. Credentials travel in an HTTP
    header (never in a URL, argv of a logged command, or on disk). Returns rc and the
    redacted reason for each step."""
    import base64
    import subprocess
    import tempfile

    def header(secret: str) -> str:
        raw = base64.b64encode(f"{user}:{secret}".encode()).decode()
        return f"http.extraHeader=Authorization: Basic {raw}"

    url = f"{cfg.forge_url}/{owner}/{repo}.git"
    out: dict = {}
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
                   GIT_ASKPASS="/bin/false")
        work = os.path.join(home, "w")

        def git(*args, secret=None, cwd=None):
            argv = ["git"] + (["-c", header(secret)] if secret else []) + list(args)
            proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=120,
                                  check=False)
            msg = (proc.stderr + proc.stdout).decode("utf-8", "replace").strip()
            return proc.returncode, _redact(msg, token, password)[-400:]

        out["clone_rc"], out["clone_reason"] = git("clone", "-q", "--depth", "1", url, work,
                                                   secret=token)
        if out["clone_rc"] != 0:
            return out
        with open(os.path.join(work, "learner-push-probe.txt"), "w", encoding="utf-8") as fh:
            fh.write("learner push probe\n")
        git("add", "learner-push-probe.txt", cwd=work)
        out["commit_rc"], _ = git("-c", "user.name=learner", "-c",
                                  "user.email=learner@forge.invalid", "commit", "-q", "-m",
                                  "learner push probe", cwd=work)
        out["password_push_rc"], out["password_push_reason"] = git(
            "push", "origin", "HEAD:main", secret=password, cwd=work)
        # git hides the server's answer behind a credential prompt; ask the server directly
        raw = base64.b64encode(f"{user}:{password}".encode()).decode()
        adv = http_call(f"{url}/info/refs?service=git-receive-pack",
                        headers={"Authorization": f"Basic {raw}"}, parse=False)
        body = adv.body.decode("utf-8", "replace") if isinstance(adv.body, bytes) else ""
        out["password_http_status"] = adv.status
        out["password_http_reason"] = _redact(body.strip(), token, password)[:200]
        out["token_push_rc"], out["token_push_reason"] = git(
            "push", "origin", "HEAD:main", secret=token, cwd=work)
    return out


# --------------------------------------------------------------------------- starter HTML

def heading_text(html: str, heading_id: str) -> str | None:
    match = re.search(rf'<(h[1-6])\b[^>]*\bid="{re.escape(heading_id)}"[^>]*>(.*?)</\1>',
                      html, re.DOTALL | re.IGNORECASE)
    return re.sub(r"<[^>]+>", "", match.group(2)).strip() if match else None


def first_heading_id(html: str) -> str | None:
    match = re.search(r'<h[1-6]\b[^>]*\bid="([^"]+)"', html, re.IGNORECASE)
    return match.group(1) if match else None


def with_heading(html: str, heading_id: str, text: str | None) -> str:
    """Return ``html`` with the heading's text replaced, or the whole element removed."""
    pattern = re.compile(rf'(<(h[1-6])\b[^>]*\bid="{re.escape(heading_id)}"[^>]*>)(.*?)(</\2>)',
                         re.DOTALL | re.IGNORECASE)
    assert pattern.search(html), f"heading #{heading_id} not found"
    if text is None:
        return pattern.sub("", html, count=1)
    return pattern.sub(lambda m: m.group(1) + text + m.group(4), html, count=1)


# --------------------------------------------------------------------------- B ledgers (read-only)

def projects_rows(cfg: Config, table: str) -> int:
    return _count(cfg.projects_db, table)


def evaluations_count(cfg: Config) -> int:
    return _count(cfg.evaluations_db, "evaluations")


def rows_for_project(path: Path, table: str, project_id: str) -> list[dict]:
    assert path.exists(), f"database not found: {path}"
    with _connect_ro(path) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM {table} WHERE project_id = ?", (project_id,)).fetchall()]


def attempts(cfg: Config, run_id: str) -> list[dict]:
    assert cfg.ledger_db.exists(), f"database not found: {cfg.ledger_db}"
    with _connect_ro(cfg.ledger_db) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM attempts WHERE run_id = ? ORDER BY attempt", (run_id,)).fetchall()]


def export_file(cfg: Config, run_id: str, artifact_hash: str) -> Path:
    """``<run_id>/<hex>.json``: the runner names exports by the hex digest without the
    ``sha256:`` prefix (control/run_export.py; ':' is not portable in file names)."""
    return cfg.run_exports / run_id / f"{artifact_hash.removeprefix('sha256:')}.json"


# --------------------------------------------------------------------------- browser (B)

def ingress_violations(urls: list[str]) -> list[str]:
    """Stricter than ``RequestLog.violations``: only 127.0.0.1 on the four ingress ports."""
    bad = []
    for url in urls:
        parts = urlsplit(url)
        if parts.scheme in ALLOWED_SCHEMES:
            continue
        port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
        if parts.hostname == "127.0.0.1" and port in INGRESS_PORTS:
            continue
        bad.append(url)
    return bad


EFFECTIVE_COLOURS_JS = """el => {
  const s = getComputedStyle(el);
  let node = el, bg = 'rgba(0, 0, 0, 0)';
  while (node && node.nodeType === 1) {
    const c = getComputedStyle(node).backgroundColor;
    if (c && !/rgba\\(.*,\\s*0\\)$/.test(c) && c !== 'transparent') { bg = c; break; }
    node = node.parentElement;
  }
  if (bg === 'rgba(0, 0, 0, 0)') bg = getComputedStyle(document.body).backgroundColor;
  return [s.color, bg];
}"""


def element_contrast(locator) -> float:
    """Text colour vs the nearest opaque background behind the element (L2 measurement)."""
    fg, bg = locator.evaluate(EFFECTIVE_COLOURS_JS)
    return contrast_ratio(fg, bg)


def cookie_names(context, url: str) -> set[str]:
    return {c["name"] for c in context.cookies(url)}
