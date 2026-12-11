"""Shared session fixture and phase selection for the slice-A and slice-B acceptance tests.

The test is one ordered module. Host-side actions (failure injection, killing the runner,
stop/start) happen between separate pytest invocations, so each test carries a phase marker
and only the current ``STUDIO_ACCEPTANCE_PHASE`` is collected. Values that later phases need
(run ids, hashes, idempotency keys) are persisted in ``<results>/state.json``.
"""

from __future__ import annotations

import contextlib
import json
import time

import helpers as h
import pytest

PHASES = ("main", "failure", "interrupt-start", "interrupt-check", "persistence",
          # slice B (test_slice_b.py; order and host steps in run_acceptance.py)
          "b-main", "b-invalid", "b-persistence", "b-tamper", "b-stop", "b-lifecycle",
          "b-degraded", "b-final")


def pytest_configure(config):
    for phase in PHASES:
        config.addinivalue_line("markers", f"phase_{phase.replace('-', '_')}: phase {phase}")


def pytest_collection_modifyitems(config, items):
    phase = h.load_config().phase
    assert phase in PHASES, f"unknown STUDIO_ACCEPTANCE_PHASE {phase!r}"
    wanted = f"phase_{phase.replace('-', '_')}"
    keep, drop = [], []
    for item in items:
        (keep if item.get_closest_marker(wanted) else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep


class Studio:
    """Everything the ordered tests share within one phase."""

    def __init__(self, cfg: h.Config):
        self.cfg = cfg
        self.api = h.WebUI(cfg)
        self.state = h.load_state(cfg)
        self.log = h.RequestLog(cfg)
        self._pw = None
        self._browser = None
        self.context = None
        self.page = None

    # Playwright is imported lazily so HTTP-level assertions still run (and fail on their own
    # merits) if the browser layer is broken; any browser step then FAILS, never skips.
    def open_browser(self, *, width: int = 1440, height: int = 900, scheme: str = "dark"):
        if self.page is not None:
            return self.page
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - environment failure
            pytest.fail(f"Playwright is not installed in the acceptance image: {exc}")
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        self.context = self._browser.new_context(
            base_url=self.cfg.base_url, viewport={"width": width, "height": height},
            color_scheme=scheme, reduced_motion="reduce")
        for origin in (self.cfg.base_url, self.cfg.ide_url):  # IDE origin: slice-B paste
            self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
        self.log.attach(self.context)
        if self.api.cookie:
            self.context.add_cookies(self.api.cookies_for_browser())
        self.page = self.context.new_page()
        self.page.set_default_timeout(15_000)
        return self.page

    def close(self):
        for obj in (self.context, self._browser):
            if obj is not None:
                with contextlib.suppress(Exception):  # best-effort teardown
                    obj.close()
        if self._pw is not None:
            self._pw.stop()

    def save(self):
        h.save_state(self.cfg, self.state)


FAILURE_DOM_JS = """() => {
  const sel = s => Array.from(document.querySelectorAll(s));
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  return {url: location.href, title: document.title,
          active: document.activeElement ? (document.activeElement.getAttribute('data-testid')
                  || document.activeElement.tagName) : null,
          testids: sel('[data-testid]').filter(vis).map(e => e.getAttribute('data-testid'))
                   .slice(0, 200),
          dialogs: sel('[role=dialog], .monaco-dialog-box, .quick-input-widget').filter(vis)
                   .map(e => (e.innerText || '').slice(0, 200)),
          editors: sel('.monaco-editor').length,
          tabs: sel('.tabs-container .tab').map(e => e.innerText.slice(0, 80))};
}"""


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """On a failed test, save evidence (screenshot of the Studio page and a DOM summary of the
    page and of every frame) to <results>/failures/. Evidence only; it changes no outcome."""
    report = yield
    if report.when == "call" and report.failed:
        studio = item.funcargs.get("studio")
        page = getattr(studio, "page", None)
        if page is not None:
            with contextlib.suppress(Exception):
                out = studio.cfg.results_dir / "failures"
                out.mkdir(parents=True, exist_ok=True)
                name = f"{studio.cfg.phase}-{item.name}"
                page.screenshot(path=str(out / f"{name}.png"), full_page=True)
                frames = []
                for frame in page.frames:
                    with contextlib.suppress(Exception):
                        frames.append(frame.evaluate(FAILURE_DOM_JS))
                (out / f"{name}.json").write_text(json.dumps(frames, indent=1), encoding="utf-8")
    return report


@pytest.fixture(scope="session")
def studio():
    cfg = h.load_config()
    s = Studio(cfg)
    yield s
    s.save()
    s.close()
    cfg.results_dir.mkdir(parents=True, exist_ok=True)
    (cfg.results_dir / f"browser-requests-{cfg.phase}.json").write_text(
        json.dumps({"urls": s.log.urls, "violations": s.log.violations(),
                    "finished_at": time.time()}, indent=2), encoding="utf-8")


@pytest.fixture(scope="session")
def logged_in(studio):
    """Login once per phase via the WebUI HTTP API; the browser reuses the session cookie."""
    resp = studio.api.login(h.read_password(studio.cfg))
    assert resp.status == 200, f"WebUI login failed: HTTP {resp.status}"
    assert studio.api.cookie, "login set no session cookie"
    assert studio.api.csrf, "no CSRF token in the index shell for this session"
    return studio
