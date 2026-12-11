"""Slice-A user-path acceptance test (T-A01): quickstart steps 1-18.

specs/002-aetherworks-studio/quickstart.md is the procedure; this module is its executable
form. One ordered module; tests share the session fixture ``studio`` (conftest.py). DOM
interactions use ``data-testid`` selectors only (contract: SELECTORS.md). A layout capability
missing from the build makes its step FAIL, never skip.

Phases (STUDIO_ACCEPTANCE_PHASE), driven by run_acceptance.py on the host:
  main             steps 1-13, 16-18 (plus host probe results for 13, 16, 17)
  failure          step 14a, runner restarted with the failure-injection override
  interrupt-start  step 14b, start a run that hangs (runner override), record it
  interrupt-check  step 14b, after the host killed and restarted the runner
  persistence      step 15, after the host ran compose stop/start

On the slice-B stack (``run_acceptance.py --slice all`` sets STUDIO_STACK_SLICE=b) only the
assertions that describe slice-A *state* change: authoring/evaluation readiness, the Agent + Code
"not installed" text and the ``internal_repos`` KPI. Everything else is the same regression.
"""

from __future__ import annotations

import json
import os
import time

import helpers as h
import pytest
from helpers import tid

main = pytest.mark.phase_main
STACK_B = os.environ.get("STUDIO_STACK_SLICE", "a") == "b"


def _expect():
    from playwright.sync_api import expect
    return expect


def _catalog(studio) -> dict:
    resp = studio.api.control("GET", "catalog")
    assert resp.status == 200, f"GET catalog: HTTP {resp.status}"
    return resp.json()


def _run(studio, run_id: str) -> dict:
    resp = studio.api.control("GET", f"runs/{run_id}")
    assert resp.status == 200, f"GET runs/{run_id}: HTTP {resp.status}"
    return resp.json()


def _open_studio(studio, view_switch: str | None = None):
    page = studio.open_browser()
    page.goto("/")
    _expect()(page.locator(tid("studio-root"))).to_be_visible()
    if view_switch:
        page.locator(tid(view_switch)).click()
    return page


def _open_rehearsal(page):
    page.locator(tid("view-switch-catalog")).click()
    card = page.locator(tid(f"catalog-card-{h.EXERCISE_ID}"))
    _expect()(card).to_be_visible()
    card.locator(tid("card-launch")).click()
    _expect()(page.locator(tid("view-rehearsal"))).to_be_visible()


def _click_run_and_wait(studio, page, *, terminal=("Awaiting review",), timeout=120) -> str:
    before = {r["run_id"] for r in h.runs_list(studio.api.control("GET", "runs?limit=50"))}
    page.locator(tid("run-button")).click()

    def new_run():
        runs = h.runs_list(studio.api.control("GET", "runs?limit=50"))
        fresh = [r for r in runs if r["run_id"] not in before]
        return fresh[0]["run_id"] if fresh else None

    run_id = h.wait_until(new_run, 30, what="a new run in GET runs")
    item = page.locator(tid(f"timeline-item-{run_id}"))
    _expect()(item).to_be_visible()
    _expect()(item).to_contain_text(terminal[0], timeout=timeout * 1000)
    return run_id


def _assert_counts(studio, expected: tuple[int, int], context: str):
    assert h.counts(studio.cfg) == expected, f"job/run counts changed after {context}"


# =========================================================================== main phase

@main
def test_01_02_start_signin_and_empty_state(studio, logged_in):
    cfg = studio.cfg
    assert cfg.up_started_at, "STUDIO_UP_STARTED_AT not set: the 300 s timer has no start"
    assert time.time() - cfg.up_started_at < h.TIMER_LIMIT_S, "already over 300 s at sign-in"
    assert h.job_count(cfg) == 0, "fresh volume must hold zero PersonaDesk jobs (no seeding)"
    assert h.run_count(cfg) == 0, "fresh volume must hold zero runs"
    health = studio.api.request("GET", "/health", cookie=False, browser=False)
    assert health.status == 200, f"/health: HTTP {health.status}"
    text = json.dumps(health.body).lower()
    for leak in ("job", "draft", "run_id", "readiness", "pd-priya", "priya"):
        assert leak not in text, f"/health must be data-free and not readiness (found {leak!r})"
    studio.state.update({"jobs_before": 0, "runs_before": 0})


@main
def test_03_consent_required_then_granted(studio, logged_in):
    page = _open_studio(studio)
    gate = page.locator(tid("studio-consent-required"))
    _expect()(gate).to_be_visible()
    assert gate.inner_text().strip(), "missing-consent state must name a reason"
    _expect()(page.locator(tid("run-button"))).to_have_count(0)
    _expect()(page.locator(tid("workbench-draft-id"))).to_have_count(0)
    for ext_id in h.EXTENSIONS:
        resp = studio.api.grant_consent(ext_id)
        assert resp.status == 200, f"consent for {ext_id}: HTTP {resp.status}"
    _assert_counts(studio, (0, 0), "consent")


@main
def test_04_focus_offline_readiness(studio, logged_in):
    page = _open_studio(studio)
    _expect()(page.locator(tid("view-switch-focus"))).to_have_attribute("aria-pressed", "true")
    _expect()(page.locator(tid("view-focus"))).to_be_visible()
    reason = page.locator(tid("focus-composer-disabled-reason"))
    _expect()(reason).to_be_visible()
    assert reason.inner_text().strip()
    _expect()(page.locator(tid("focus-browse-demos"))).to_be_visible()

    ready = studio.api.control("GET", "readiness")
    assert ready.status == 200, f"GET readiness: HTTP {ready.status}"
    body = ready.json()
    assert body.get("release_id"), "readiness must carry release_id"
    disabled = ("live", "telemetry", "quota") if STACK_B else (
        "authoring", "live", "telemetry", "quota", "evaluation")
    for area in disabled:
        assert body[area]["state"] == "disabled", f"{area} must be disabled in slice A"
        el = page.locator(tid(f"readiness-{area}"))
        _expect()(el).to_have_attribute("data-state", "disabled")
        assert el.inner_text().strip(), f"readiness-{area} must show a reason"
    assert body["rehearsal"]["state"] == "ready"
    _expect()(page.locator(tid("readiness-rehearsal"))).to_have_attribute("data-state", "ready")


@main
def test_05_navigation_focus_split_catalog(studio, logged_in):
    page = _open_studio(studio)
    page.locator(tid("view-switch-split")).click()
    _expect()(page.locator(tid("view-switch-split"))).to_have_attribute("aria-pressed", "true")
    if not STACK_B:  # slice B mounts the IDE instead (test_slice_b.py, B7)
        _expect()(page.locator(tid("split-ide-unavailable-reason"))).to_contain_text(
            "not installed")
    page.locator(tid("view-switch-catalog")).click()
    _expect()(page.locator(tid("view-catalog"))).to_be_visible()


@main
def test_06_browsing_and_prompt_copy_start_nothing(studio, logged_in):
    page = _open_studio(studio, "view-switch-catalog")
    hub = studio.api.request("GET", h.HUB + "workshops")
    assert hub.status == 200, f"Hub workshops via proxy: HTTP {hub.status}"
    for sub in ("catalog", "readiness", "runs?limit=5"):
        assert studio.api.control("GET", sub).status == 200, f"GET {sub}"
    card = page.locator(tid(f"catalog-card-{h.EXERCISE_ID}"))
    card.locator(tid("card-copy-prompt")).click()
    copied = page.evaluate("() => navigator.clipboard.readText()")
    assert copied.strip(), "copy prompt put nothing on the clipboard"
    _assert_counts(studio, (0, 0), "browsing, doc open and prompt copy")


@main
def test_07_catalog_search_filter_kpis_preserved(studio, logged_in):
    page = _open_studio(studio, "view-switch-catalog")
    catalog = _catalog(studio)
    entries = h.catalog_entries(catalog)
    _expect()(page.locator(tid("kpi-published"))).to_contain_text(
        str(h.kpi_value(catalog, "published")))
    _expect()(page.locator(tid("kpi-live-runnable"))).to_contain_text(
        str(h.kpi_value(catalog, "live_runnable")))
    if STACK_B:  # contracts §20: Forgejo `starters` repo count (asserted exactly in B23)
        assert isinstance(h.kpi_value(catalog, "internal_repos"), int)
    else:
        assert h.kpi_value(catalog, "internal_repos") is None
        _expect()(page.locator(tid("kpi-internal-repos"))).to_contain_text("not configured")

    page.locator(tid("catalog-search")).fill("support")
    _expect()(page.locator(tid(f"catalog-card-{h.EXERCISE_ID}"))).to_be_visible()
    page.locator(tid("catalog-filter-planned")).click()
    _expect()(page.locator(tid("catalog-filter-planned"))).to_have_attribute("aria-pressed", "true")
    planned = {f"catalog-card-{h.card_key(e)}" for e in entries if e.get("maturity") == "planned"}
    cards = page.locator('[data-testid^="catalog-card-"]')
    shown = [cards.nth(i).get_attribute("data-testid") for i in range(cards.count())]
    assert set(shown) <= planned, f"Planned filter shows non-planned cards: {set(shown) - planned}"
    _expect()(page.locator(tid("catalog-result-count"))).to_contain_text(str(len(shown)))
    for testid in shown:
        card = page.locator(tid(testid))
        assert card.locator(tid("card-disabled-reason")).inner_text().strip()
        _expect()(card.locator(tid("card-launch"))).to_have_count(0)
    page.locator(tid("catalog-filter-all")).click()
    _expect()(page.locator(tid("catalog-filter-all"))).to_have_attribute("aria-pressed", "true")

    page.locator(tid("catalog-filter-planned")).click()
    page.locator(tid("view-switch-focus")).click()
    page.locator(tid("view-switch-catalog")).click()
    _expect()(page.locator(tid("catalog-search"))).to_have_value("support")
    _expect()(page.locator(tid("catalog-filter-planned"))).to_have_attribute("aria-pressed", "true")
    page.locator(tid("catalog-filter-all")).click()
    page.locator(tid("catalog-search")).fill("")
    _assert_counts(studio, (0, 0), "catalog browsing")


@main
def test_08_open_support_triage_banner(studio, logged_in):
    page = _open_studio(studio)
    _open_rehearsal(page)
    banner = page.locator(tid("rehearsal-banner"))
    _expect()(banner).to_be_visible()
    text = banner.inner_text().lower()
    for word in ("rehearsal", "deterministic", "template"):
        assert word in text, f"rehearsal banner must say {word!r}"
    _expect()(page.locator(tid("run-button"))).to_be_enabled()
    _assert_counts(studio, (0, 0), "opening the rehearsal frame")


@main
def test_09_run_timeline(studio, logged_in):
    page = studio.page or _open_studio(studio)
    if not page.locator(tid("view-rehearsal")).is_visible():
        _open_rehearsal(page)
    run_id = _click_run_and_wait(studio, page)
    item = page.locator(tid(f"timeline-item-{run_id}"))
    text = item.inner_text()
    positions = [text.find(label) for label in ("Fixture selected", "Job running", "Awaiting review")]
    assert all(p >= 0 for p in positions) and positions == sorted(positions), (
        f"timeline must read Fixture selected -> Job running -> Awaiting review, got {text!r}")
    assert len(studio.log.run_posts) == 1, "Run must send exactly one POST runs"
    studio.state.update({"run1": run_id, "run1_request": studio.log.run_posts[0]})


def _assert_workbench_matches(studio, page, run_id: str) -> dict:
    run = _run(studio, run_id)
    assert run["status"] == "awaiting_review"
    ledger = h.ledger_run(studio.cfg, run_id)
    assert ledger and ledger["job_id"] == run["job_id"], "ledger and GET runs disagree on job_id"
    draft = h.db_draft(studio.cfg, run["job_id"])
    assert draft, "no stored draft in PersonaDesk DB for the run's job"
    assert h.db_job(studio.cfg, run["job_id"])["status"] == "awaiting_review"
    wb = page.locator(tid("workbench-root"))
    _expect()(wb).to_be_visible()
    for testid, value in (("workbench-run-id", run_id), ("workbench-job-id", run["job_id"]),
                          ("workbench-draft-id", draft["draft_id"]),
                          ("workbench-artifact-hash", draft["artifact_hash"])):
        _expect()(wb.locator(tid(testid))).to_have_text(value)
    assert run["draft_id"] == draft["draft_id"]
    assert run["artifact_hash"] == draft["artifact_hash"] == ledger["artifact_hash"]
    body = wb.locator(tid("workbench-draft-body")).inner_text()
    for marker in h.BODY_MARKERS:
        assert marker in body, f"draft body must contain {marker}"
    policy = h.policy_ref(draft["evidence"])
    _expect()(wb.locator(tid("workbench-policy-version"))).to_contain_text(
        str(policy["policy_version"]))
    _expect()(wb.locator(tid("workbench-policy-hash"))).to_have_text(policy["content_hash"])
    _expect()(wb.locator(tid("workbench-blocked-actions"))).to_contain_text("send_email")
    _expect()(wb.locator(tid("workbench-mismatch"))).to_have_count(0)
    buttons = wb.locator("button")
    labels = [buttons.nth(i).inner_text().strip().lower() for i in range(buttons.count())]
    for forbidden in ("approve", "send", "run", "reject"):
        assert not any(forbidden in label for label in labels), (
            f"Workbench must have no {forbidden} control, found {labels}")
    return {"run": run, "body_sha": _sha(draft["body"]), "policy_hash": policy["content_hash"],
            "draft": {k: draft[k] for k in ("draft_id", "artifact_hash")}}


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


@main
def test_10_workbench_shows_exact_job_within_300s(studio, logged_in):
    page = studio.page
    assert page is not None and "run1" in studio.state, "step 9 did not complete"
    page.locator(tid(f"timeline-item-{studio.state['run1']}")).click()
    seen = _assert_workbench_matches(studio, page, studio.state["run1"])
    elapsed = time.time() - studio.cfg.up_started_at
    studio.state.update({"run1_seen": seen, "elapsed_s": round(elapsed, 1)})
    studio.save()
    assert elapsed <= h.TIMER_LIMIT_S, f"first reviewable draft took {elapsed:.1f}s (> 300 s)"


@main
def test_11_second_run_distinct_and_older_item_selects_older_job(studio, logged_in):
    page = studio.page
    assert page is not None and "run1_seen" in studio.state, "step 10 did not complete"
    run2 = _click_run_and_wait(studio, page)
    page.locator(tid(f"timeline-item-{run2}")).click()
    seen2 = _assert_workbench_matches(studio, page, run2)
    seen1 = studio.state["run1_seen"]
    assert run2 != studio.state["run1"]
    assert seen2["run"]["job_id"] != seen1["run"]["job_id"], "second run must get a new job"
    assert seen2["body_sha"] == seen1["body_sha"], "deterministic body must be identical"
    assert seen2["policy_hash"] == seen1["policy_hash"]
    page.locator(tid(f"timeline-item-{studio.state['run1']}")).click()
    _expect()(page.locator(tid("workbench-job-id"))).to_have_text(seen1["run"]["job_id"])
    studio.state.update({"run2": run2, "run2_seen": seen2})
    studio.save()


@main
def test_12_idempotency_replay_and_conflict(studio, logged_in):
    req = studio.state.get("run1_request")
    assert req and req.get("key"), "first Run request carried no Idempotency-Key"
    before = h.counts(studio.cfg)
    body = json.loads(req["body"])
    replay = studio.api.post_run(body, key=req["key"])
    assert replay.status == 202, f"replay: HTTP {replay.status}"
    assert replay.json()["run_id"] == studio.state["run1"], "replay must return the same run"
    _assert_counts(studio, before, "idempotent replay")
    other = dict(body, subject_revision="0" * 64)
    conflict = studio.api.post_run(other, key=req["key"])
    assert conflict.status == 409, f"same key, different body: HTTP {conflict.status}"
    assert conflict.json().get("error") == "idempotency_conflict"
    _assert_counts(studio, before, "idempotency conflict")


LOCKED_WRITES = ["/api/commands/exec", "/api/file/save", "/api/file/delete", "/api/git/push",
                 "/api/session/new", "/api/chat/start", "/api/crons/create", "/api/crons/run",
                 "/api/extensions/install", "/api/profile/create", "/api/profile/switch",
                 "/api/settings", "/api/terminal/start", "/api/terminal/input"]
DENIED_READS = ["/api/terminal/output", "/api/file/raw?path=README.md", "/api/git/status",
                "/api/git/diff", "/api/crons/output", "/api/crons/history", "/api/settings",
                "/api/profile/active"]


@main
def test_13_denials_create_no_work(studio, logged_in):
    api = studio.api
    rev = h.starter_revision(_catalog(studio))
    good = h.run_body(rev)
    base = h.counts(studio.cfg)
    failures = []

    def check(name, resp, expected, error=None):
        ok = resp.status == expected and (error is None or (
            isinstance(resp.body, dict) and resp.body.get("error") == error))
        if not ok:
            failures.append(f"{name}: expected {expected}{' ' + error if error else ''}, "
                            f"got {resp.status} {str(resp.body)[:120]!r}")
        if h.counts(studio.cfg) != base:
            failures.append(f"{name}: job/run counts changed")

    check("no login GET", api.control("GET", "runs", cookie=False), 401)
    check("no login POST", api.post_run(good, cookie=False, csrf=False), 401)
    check("missing CSRF", api.post_run(good, csrf=False), 403)
    check("invalid CSRF", api.post_run(good, headers={h.CSRF_HEADER: "x" * 40}, csrf=False), 403)
    check("cross-origin POST", api.post_run(good, headers={"Origin": "http://evil.invalid",
                                                          "Referer": None}), 403)
    check("no-Origin POST", api.post_run(good, browser=False), 403)
    check("unknown exercise", api.post_run(dict(good, exercise_id="nope-review")), 400)
    check("extra field", api.post_run(dict(good, command="id")), 400)
    check("live mode", api.post_run(dict(good, mode="live")), 400)
    check("stale revision", api.post_run(dict(good, subject_revision="f" * 64)), 409,
          "stale_revision")
    check("unknown control path", api.control("GET", "exec"), 404)
    check("wrong-persona job", api.request("GET", h.WORKBENCH + "drafts?job_id=job-000000000000"),
          404)
    check("POST to Hub sidecar", api.request("POST", h.HUB + "workshops", body={}), 405)
    check("POST to Workbench sidecar", api.request("POST", h.WORKBENCH + "drafts", body={}), 405)
    for path in LOCKED_WRITES:
        check(f"locked write {path}", api.request("POST", path, body={}), 403,
              "disabled_in_rehearsal")
    for path in DENIED_READS:
        check(f"denied read {path}", api.request("GET", path), 403)
    probes = h.load_json(studio.cfg, "probes.json")
    for ext_id, res in probes["review"]["sidecar-noauth"]["sidecars"].items():
        if res.get("status") != 401:
            failures.append(f"direct {ext_id} sidecar without token: expected 401, got {res}")
    assert not failures, "denials not enforced:\n  " + "\n  ".join(failures)


@main
def test_16_isolation_and_egress(studio):
    probes = h.load_json(studio.cfg, "probes.json")
    problems = []
    for svc in ("review", "runner"):
        res = probes[svc]["egress"]
        if not res.get("egress_blocked"):
            problems.append(f"{svc} reached the outside: dns={res['dns']} tcp={res['tcp']}")
        if not res.get("no_mail_listener"):
            problems.append(f"{svc} has a mail listener: {[m for m in res['mail'] if m['reached']]}")
    port = probes["published_port"]
    if port.get("bindings") != ["127.0.0.1:8787"]:
        problems.append(f"published bindings must be exactly 127.0.0.1:8787, got {port}")
    # Step 16 (lead decision): no non-loopback IPv4 address of the engine's host may accept
    # 8787. Windows' firewall drops these connections (TimeoutError) rather than refusing them;
    # either outcome means "not reachable" and the exact detail is kept in probes.json.
    # Reaching it from another container network (host.docker.internal on Docker Desktop) is
    # recorded as an observation in probes.json, not judged here.
    lan = probes.get("host_lan", {})
    if not lan.get("attempts"):
        problems.append("no non-loopback host IPv4 address was probed on 8787")
    elif lan.get("reached"):
        problems.append(f"8787 reachable on a host LAN address: {lan['attempts']}")
    if probes.get("published_services") != ["ingress"]:
        problems.append(f"only ingress may publish a port, got {probes.get('published_services')}")
    bad = studio.log.violations()
    if bad:
        problems.append(f"browser requested non-loopback URLs: {bad[:5]}")
    if not studio.log.urls:
        problems.append("browser request log is empty: the user path never ran")
    assert not problems, "\n".join(problems)


@main
def test_17_service_token_and_secrets(studio):
    checks = h.load_json(studio.cfg, "host-checks.json")
    token = checks["token_access"]
    assert token.get("control_uid_can_read") is True, (
        f"positive control failed: studio-ctl cannot read the service token ({token})")
    assert token.get("webui_uid_denied") is True, f"WebUI UID can read the service token ({token})"


def _keyboard_path(studio, page):
    """Steps 4-10 by keyboard: Focus -> Catalog -> Support Triage -> Run -> timeline item."""
    page.goto("/")
    _expect()(page.locator(tid("studio-root"))).to_be_visible()
    page.keyboard.press("Tab")
    _expect()(page.locator(tid("skip-link"))).to_be_focused()
    h.tab_to(page, "view-switch-catalog")
    page.keyboard.press("Enter")
    h.tab_to(page, "catalog-search")
    page.keyboard.type("support")
    h.tab_to(page, f"catalog-card-{h.EXERCISE_ID}")
    h.tab_to(page, "card-launch")
    page.keyboard.press("Enter")
    _expect()(page.locator(tid("view-rehearsal"))).to_be_visible()
    h.tab_to(page, "run-button")
    before = len(studio.log.run_posts)
    page.keyboard.press("Enter")
    h.wait_until(lambda: len(studio.log.run_posts) > before, 15, what="keyboard Run POST")
    run_id = h.wait_until(
        lambda: next((r["run_id"] for r in h.runs_list(
                          studio.api.control("GET", "runs?limit=1")) if r["status"] == "awaiting_review"), None),
        120, what="keyboard run to reach awaiting_review")
    h.tab_to(page, f"timeline-item-{run_id}")
    page.keyboard.press("Enter")
    _assert_workbench_matches(studio, page, run_id)
    h.tab_to(page, "workbench-close")
    page.keyboard.press("Enter")
    assert h.active_testid(page) == f"timeline-item-{run_id}", "focus must return to the trigger"


@main
def test_18_layout_keyboard_viewports_themes_zoom_contrast(studio, logged_in):
    page = studio.page or studio.open_browser()
    page.set_viewport_size({"width": 1440, "height": 900})
    _keyboard_path(studio, page)
    problems = []
    theme = lambda: page.locator(tid("studio-root")).get_attribute("data-theme")
    assert theme() == "dark", "session theme must default to dark"
    for scheme in ("dark", "light"):
        if theme() != scheme:
            page.locator(tid("theme-toggle")).click()
        assert theme() == scheme, f"theme-toggle did not switch to {scheme}"
        for width in (1440, 1024, 900, 390, 720):  # 720 css px == 1440 at 200% zoom
            page.set_viewport_size({"width": width, "height": 900})
            page.goto("/")
            if not page.locator(tid("studio-root")).is_visible():
                problems.append(f"{scheme}/{width}: studio-root not visible")
                continue
            for view in ("view-switch-focus", "view-switch-catalog", "view-switch-split"):
                if not page.locator(tid(view)).is_visible():
                    page.locator(tid("rail-toggle")).click()
                page.locator(tid(view)).click()
                if h.has_horizontal_scroll(page):
                    problems.append(f"{scheme}/{width}/{view}: horizontal page scroll")
            colours = page.locator(tid("studio-root")).evaluate(
                "el => { const s = getComputedStyle(el); return [s.color, s.backgroundColor]; }")
            ratio = h.contrast_ratio(*colours)
            if ratio < 4.5:
                problems.append(f"{scheme}/{width}: primary text contrast {ratio:.2f} < 4.5")
    page.set_viewport_size({"width": 1440, "height": 900})
    assert not problems, "\n".join(problems)


# =========================================================================== failure phases

def _new_session_studio(studio):
    page = _open_studio(studio)
    _open_rehearsal(page)
    return page


@pytest.mark.phase_failure
def test_14a_failure_shows_failed_and_no_draft(studio, logged_in):
    page = _new_session_studio(studio)
    run_id = _click_run_and_wait(studio, page, terminal=("Run failed",))
    run = _run(studio, run_id)
    assert run["status"] == "failed" and run.get("error_code")
    assert not run.get("draft_id") and not run.get("artifact_hash")
    page.locator(tid(f"timeline-item-{run_id}")).click()
    _expect()(page.locator(tid("workbench-no-draft"))).to_be_visible()
    _expect()(page.locator(tid("workbench-draft-id"))).to_have_count(0)
    studio.state["failed_run"] = run_id


@pytest.mark.phase_interrupt_start
def test_14b_start_run_that_will_be_interrupted(studio, logged_in):
    page = _new_session_studio(studio)
    page.locator(tid("run-button")).click()
    run_id = h.wait_until(
        lambda: next((r["run_id"] for r in h.runs_list(
                          studio.api.control("GET", "runs?limit=1")) if r["status"] == "running"), None),
        60, what="a run in state running")
    studio.state["interrupted_run"] = run_id


@pytest.mark.phase_interrupt_check
def test_14b_interrupted_after_runner_restart(studio, logged_in):
    run_id = studio.state.get("interrupted_run")
    assert run_id, "interrupt-start phase recorded no run"
    run = h.wait_until(lambda: (r := _run(studio, run_id))["status"] != "running" and r, 60,
                       what="runner startup recovery")
    assert run["status"] == "interrupted", f"expected interrupted, got {run['status']}"
    assert run.get("job_id"), "interrupted run must keep its bound job id"
    assert h.db_job(studio.cfg, run["job_id"])["status"] == "failed"
    assert not run.get("draft_id")
    page = _open_studio(studio)
    _open_rehearsal(page)
    item = page.locator(tid(f"timeline-item-{run_id}"))
    _expect()(item).to_contain_text("Interrupted")
    item.click()
    _expect()(page.locator(tid("workbench-no-draft"))).to_be_visible()
    _expect()(page.locator(tid("workbench-draft-id"))).to_have_count(0)


# =========================================================================== persistence

@pytest.mark.phase_persistence
def test_15_restart_persistence(studio, logged_in):
    seen = studio.state.get("run1_seen")
    assert seen, "main phase recorded no first run"
    run_id = studio.state["run1"]
    page = _open_studio(studio)  # consent must be retained: no grant in this phase
    _expect()(page.locator(tid("studio-consent-required"))).to_have_count(0)
    _open_rehearsal(page)
    page.locator(tid(f"timeline-item-{run_id}")).click()
    after = _assert_workbench_matches(studio, page, run_id)
    assert after["body_sha"] == seen["body_sha"], "stored body changed across restart"
    assert after["draft"] == seen["draft"], "draft id/hash changed across restart"
