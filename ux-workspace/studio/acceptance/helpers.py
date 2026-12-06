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
        return [{"name": k, "value": m.value, "url": self.cfg.base_url}
                for k, m in SimpleCookie(self.cookie).items()]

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
