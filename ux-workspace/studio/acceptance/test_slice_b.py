"""Slice-B user-path acceptance test (T-B02): quickstart slice B, steps B1-B24.

specs/002-aetherworks-studio/quickstart.md ("Slice B — offline brief to verified change") is the
procedure; this module is its executable form. Same rules as slice A: one ordered module, the
session fixture ``studio`` (conftest.py), Studio DOM selected only by ``data-testid``
(SELECTORS.md, slice-B section), a missing capability FAILS and never skips.

Phases (STUDIO_ACCEPTANCE_PHASE), driven in this order by ``run_acceptance.py --slice b``; the
host steps between them are named in brackets:
  b-main         B1-B11, B9 isolation, B22 cookie names     [host: inject invalid files]
  b-invalid      B12                                        [host: hook marker, cleanup, stop/start]
  b-persistence  B13, B14, B16                              [host: tamper export, NULL tool_calls]
  b-tamper       B15                                        [host: runner sleep mode]
  b-stop         B17                                        [host: runner normal mode]
  b-lifecycle    B18-B20, B23
  b-degraded     B21, once per stopped service (STUDIO_STOPPED_SERVICE = ide|evaluator|forgejo)
                                                            [host: probes, mounts, token scopes, logs]
  b-final        B22 host results, B24 (SC-201 re-measure from the slice-A run of --slice all)

Values later phases need live in ``<results>/state.json`` under ``b_*`` keys.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from http.cookies import SimpleCookie

import helpers as h
import pytest
from helpers import tid

b_main = pytest.mark.phase_b_main
b_invalid = pytest.mark.phase_b_invalid
b_persistence = pytest.mark.phase_b_persistence
b_tamper = pytest.mark.phase_b_tamper
b_stop = pytest.mark.phase_b_stop
b_lifecycle = pytest.mark.phase_b_lifecycle
b_degraded = pytest.mark.phase_b_degraded
b_final = pytest.mark.phase_b_final

COPY_A = {"name": "Copy A", "brief": "change the review heading",
          "criteria": ["the copy shows the new title; the starter does not"]}
COPY_B = {"name": "Copy B", "brief": "change the review heading",
          "criteria": ["the copy keeps the starter layout and shows its own title"]}
COPY_K = {"name": "Copy K", "brief": "keyboard-only heading change",
          "criteria": ["the copy shows the keyboard title"]}
HEADING_R1 = "Copy A review queue"
HEADING_R3 = "Copy A reviewed panel"
HEADING_R4 = "Copy A panel, fourth revision"
HEADING_K = "Keyboard review panel"
CHECK_TIMEOUT = 180
ALLOWED_FILE = "index.html"


# --------------------------------------------------------------------------- small helpers

def _expect():
    from playwright.sync_api import expect
    return expect


def _api(studio, method: str, sub: str, expected: int = 200, **kw) -> h.Response:
    resp = studio.api.control(method, sub, **kw)
    assert resp.status == expected, f"{method} {sub}: HTTP {resp.status} {str(resp.body)[:200]!r}"
    return resp


def _projects(studio) -> list[dict]:
    return h.items(studio.api.control("GET", "projects"), "projects")


def _project(studio, project_id: str) -> dict:
    return _api(studio, "GET", f"projects/{project_id}").json()


def _head(studio, project_id: str) -> str:
    return _project(studio, project_id)["head_revision"]


def _checks(studio, **query) -> list[dict]:
    qs = "&".join(f"{k}={v}" for k, v in query.items())
    # contracts §14: {project_id, revision, head_revision, current, summary, items:[...]}
    return h.items(studio.api.control("GET", f"checks?{qs}"), "items")


def _check(studio, evaluation_id: str) -> dict:
    return _api(studio, "GET", f"checks/{evaluation_id}").json()


def _wait_check(studio, evaluation_id: str, timeout: float = CHECK_TIMEOUT) -> dict:
    return h.wait_until(
        lambda: (c := _check(studio, evaluation_id))["status"] not in ("queued", "running") and c,
        timeout, what=f"check {evaluation_id} to finish")


def _run(studio, run_id: str) -> dict:
    return _api(studio, "GET", f"runs/{run_id}").json()


def _catalog(studio) -> dict:
    return _api(studio, "GET", "catalog").json()


def _forge_info(studio) -> dict:
    info = _api(studio, "GET", "forge").json()
    assert info.get("web_url") == studio.cfg.forge_url, f"forge web_url {info.get('web_url')!r}"
    assert "password" not in json.dumps(info).lower(), "GET forge must never carry a password"
    assert info.get("learner_user"), "GET forge must name the learner account"
    return info


def _truth(studio) -> h.ForgeTruth:
    """Operator-side, read-only Forgejo ground truth (run_acceptance.py relay); never learner
    authority. Also checks the GET forge contract on every use."""
    _forge_info(studio)
    return h.ForgeTruth(studio.cfg)


_LEARNER_TOKEN: dict = {}


def _forge_context(studio):
    """A separate browser context for Forgejo-only probes: every origin is 127.0.0.1, so a
    Forgejo session in the Studio context would share its cookie jar (b22a measures that)."""
    if studio.context is None:
        studio.open_browser()
    return studio.context.browser.new_context()


def _learner_token(studio) -> str:
    """The learner's own access token, minted once per phase in the web settings (known gap,
    recorded as b_learner_token_minted)."""
    token = _LEARNER_TOKEN.get("token")  # in memory only: never in state.json or a log
    if not token:
        ctx = _forge_context(studio)
        try:
            token = h.forge_mint_learner_token(
                ctx, studio.cfg, _forge_info(studio)["learner_user"],
                h.env_secret("STUDIO_FORGE_LEARNER_PASSWORD"), f"probe-{uuid.uuid4().hex[:8]}")
        finally:
            ctx.close()
        _LEARNER_TOKEN["token"] = token
        studio.state["b_learner_token_minted"] = True
    return token


def _starter(studio) -> dict:
    starters = h.items(studio.api.control("GET", "starters"), "starters")
    match = [s for s in starters if s.get("starter_id") == h.STARTER_ID]
    assert len(match) == 1, f"GET starters must list {h.STARTER_ID} once, got {starters}"
    assert h.SHA_RE.match(match[0]["starter_commit"]), "starter_commit must be a 40-hex SHA"
    return match[0]


def _starter_html(studio, forge: h.Forge) -> tuple[str, str]:
    """(index.html at the starter commit, heading id from starter.json or the first h[1-6])."""
    commit = studio.state["b_starter_commit"]
    html = forge.raw(h.STARTER_ORG, h.STARTER_ID, commit, ALLOWED_FILE)
    assert html, "starter index.html missing at starter_commit"
    meta = forge.raw(h.STARTER_ORG, h.STARTER_ID, commit, "starter.json")
    heading_id = json.loads(meta).get("heading_id") if meta else None
    heading_id = heading_id or h.first_heading_id(html.decode())
    assert heading_id, "no heading id in starter.json or index.html"
    return html.decode(), heading_id


def _counts(studio) -> dict:
    cfg = studio.cfg
    return {"projects": len(_projects(studio)), "revisions": h.projects_rows(cfg, "revisions"),
            "evaluations": h.evaluations_count(cfg), "runs": h.run_count(cfg),
            "jobs": h.job_count(cfg)}


def _open(studio, view_switch: str | None = None):
    page = studio.open_browser()
    page.goto("/")
    _expect()(page.locator(tid("studio-root"))).to_be_visible()
    if view_switch:
        if not page.locator(tid(view_switch)).is_visible():
            page.locator(tid("rail-toggle")).click()
        page.locator(tid(view_switch)).click()
    return page


def _select_project(page, project_id: str) -> None:
    header = page.locator(tid("copy-header"))
    if header.count() and header.get_attribute("data-project-id") == project_id:
        return
    page.locator(tid(f"project-option-{project_id}")).click()
    _expect()(header).to_have_attribute("data-project-id", project_id)


def _extend(studio, page, copy: dict) -> str:
    """Catalog -> review-panel -> Extend; returns the new project_id."""
    before = {p["project_id"] for p in _projects(studio)}
    page.locator(tid("view-switch-catalog")).click()
    card = page.locator(tid(f"catalog-card-{h.STARTER_ID}"))
    _expect()(card).to_be_visible()
    card.locator(tid("card-extend")).click()
    dialog = page.locator(tid("extend-dialog"))
    _expect()(dialog).to_be_visible()
    dialog.locator(tid("extend-name")).fill(copy["name"])
    dialog.locator(tid("extend-brief")).fill(copy["brief"])
    for i, criterion in enumerate(copy["criteria"]):
        if not dialog.locator(tid(f"extend-criterion-{i}")).count():
            dialog.locator(tid("extend-add-criterion")).click()
        dialog.locator(tid(f"extend-criterion-{i}")).fill(criterion)
    dialog.locator(tid("extend-submit")).click()
    project_id = h.wait_until(
        lambda: next((p["project_id"] for p in _projects(studio)
                      if p["project_id"] not in before), None), 60, what="POST projects")
    assert h.PROJECT_ID_RE.match(project_id), f"project_id {project_id!r} not opaque"
    _expect()(page.locator(tid("copy-header"))).to_have_attribute("data-project-id", project_id)
    return project_id


def _assert_header(studio, page, project_id: str, copy: dict) -> dict:
    detail = _project(studio, project_id)
    header = page.locator(tid("copy-header"))
    _expect()(header).to_have_attribute("data-project-id", project_id)
    _expect()(header.locator(tid("copy-name"))).to_contain_text(copy["name"])
    _expect()(header.locator(tid("copy-source-starter"))).to_contain_text(h.STARTER_ID)
    _expect()(header.locator(tid("copy-starter-commit"))).to_have_text(
        studio.state["b_starter_commit"])
    _expect()(header.locator(tid("copy-revision"))).to_have_text(detail["head_revision"])
    _expect()(header.locator(tid("copy-revision"))).to_have_attribute(
        "data-revision", detail["head_revision"])
    _expect()(header.locator(tid("copy-brief"))).to_have_text(copy["brief"])
    crit = header.locator(tid("copy-criteria")).locator(tid("copy-criterion"))
    _expect()(crit).to_have_text(copy["criteria"])
    return detail


# ---- IDE (code-server inside the Studio's ide-frame) ---------------------------------------

def _ide(studio, page):
    """Return the IDE frame after login and the workspace-trust prompt (trust stays ON)."""
    frame_el = page.locator(tid("ide-frame"))
    _expect()(frame_el).to_be_visible()
    src = frame_el.get_attribute("src") or ""
    assert src.startswith(studio.cfg.ide_url + "/"), f"ide-frame src {src!r} not on 8789"
    frame = page.frame_locator(tid("ide-frame"))
    password = frame.locator(h.IDE_PASSWORD_INPUT)
    workbench = frame.locator(h.IDE_WORKBENCH)
    h.wait_until(lambda: password.count() or workbench.count(), 60, what="code-server to load")
    if password.count():
        password.fill(h.env_secret("STUDIO_IDE_PASSWORD"))
        password.press("Enter")
    _expect()(workbench).to_be_visible(timeout=60_000)
    trust = frame.get_by_role("button", name=h.IDE_TRUST_BUTTON)
    if trust.count():
        trust.first.click()
    return frame


def _ide_write(studio, page, filename: str, content: str) -> None:
    """Replace one file's content in code-server: Quick Open, select all, paste, save."""
    frame = _ide(studio, page)
    frame.locator(h.IDE_WORKBENCH).click(position={"x": 5, "y": 5})
    page.keyboard.press("Control+P")
    page.keyboard.type(filename)
    # Quick Open fills its list asynchronously; Enter before a row exists opens nothing.
    _expect()(frame.locator(h.IDE_QUICK_OPEN_ROW).filter(has_text=filename).first).to_be_visible(
        timeout=30_000)
    page.keyboard.press("Enter")
    _expect()(frame.locator(h.IDE_EDITOR).first).to_be_visible(timeout=30_000)
    # Opening from Quick Open focuses the editor; clicking its lines hits code-server overlays.
    _expect()(frame.locator(h.IDE_EDITOR_FOCUSED).first).to_be_visible(timeout=30_000)
    page.evaluate("t => navigator.clipboard.writeText(t)", content)
    page.keyboard.press("Control+A")
    page.keyboard.press("Control+V")
    page.keyboard.press("Control+S")


def _wait_dirty(studio, project_id: str, dirty: bool = True) -> dict:
    return h.wait_until(
        lambda: (w := _project(studio, project_id)["working"])["dirty"] is dirty and w, 30,
        what=f"work tree dirty={dirty}")


def _save(studio, page, project_id: str) -> str:
    base = _head(studio, project_id)
    page.locator(tid("save-revision")).click()
    new = h.wait_until(lambda: (r := _head(studio, project_id)) != base and r, 60,
                       what="Save revision to move head")
    assert h.SHA_RE.match(new), f"revision {new!r} is not a commit SHA"
    _expect()(page.locator(tid("save-status"))).to_contain_text(new)
    _expect()(page.locator(tid("copy-revision"))).to_have_text(new)
    return new


def _edit_heading_and_save(studio, page, project_id: str, text: str | None) -> str:
    html, heading_id = _starter_html(studio, _truth(studio))
    _ide_write(studio, page, ALLOWED_FILE, h.with_heading(html, heading_id, text))
    working = _wait_dirty(studio, project_id)
    assert working["changed_files"] == [ALLOWED_FILE], f"changed files {working}"
    _expect()(page.locator(tid("unsaved-indicator"))).to_be_visible()
    return _save(studio, page, project_id)


# ---- checks through the UI ------------------------------------------------------------------

def _request_check_ui(studio, page, check_id: str, *, query: dict) -> dict:
    before = {c["evaluation_id"] for c in _checks(studio, **query)}
    button = page.locator(tid(f"check-run-{check_id}"))
    _expect()(button).to_be_enabled()
    button.click()
    eid = h.wait_until(lambda: next((c["evaluation_id"] for c in _checks(studio, **query)
                                     if c["evaluation_id"] not in before), None),
                       30, what=f"{check_id} to be queued")
    assert h.EVALUATION_ID_RE.match(eid), f"evaluation_id {eid!r} not opaque"
    result = _wait_check(studio, eid)
    item = page.locator(tid(f"check-item-{eid}"))
    _expect()(item).to_have_attribute("data-status", result["status"])
    _expect()(item).to_have_attribute("data-check-id", check_id)
    return result


def _assert_grader(result: dict) -> None:
    grader = result.get("grader") or {}
    assert grader.get("id") and grader.get("version"), f"grader id/version missing: {grader}"
    assert h.SHA256_RE.match(grader.get("sha256", "")), f"grader sha256 missing: {grader}"


# =========================================================================== b-main

@b_main
def test_b01_fresh_state_and_browsing_creates_nothing(studio, logged_in):
    for ext_id in h.EXTENSIONS:  # consent is part of sign-in on a fresh stack (A step 3)
        assert studio.api.grant_consent(ext_id).status == 200
    assert _projects(studio) == [], "fresh volumes must hold zero copies"
    assert h.projects_rows(studio.cfg, "revisions") == 0, "fresh volumes: zero revisions"
    assert h.evaluations_count(studio.cfg) == 0, "fresh volumes: zero checks"
    forge = _truth(studio)
    assert forge.org_repos(h.STARTER_ORG) == [h.STARTER_ID], "starters must hold review-panel only"
    assert forge.org_repos(h.LEARNER_ORG) == [], "learners must start empty"
    starter = _starter(studio)
    assert forge.head(h.STARTER_ORG, h.STARTER_ID) == starter["starter_commit"]
    studio.state["b_starter_commit"] = starter["starter_commit"]
    before = _counts(studio)
    page = _open(studio, "view-switch-catalog")
    _expect()(page.locator(tid(f"catalog-card-{h.STARTER_ID}"))).to_be_visible()
    for url in (studio.cfg.forge_url + "/", studio.cfg.ide_url + "/"):
        extra = studio.context.new_page()
        extra.goto(url)
        extra.close()
    assert _counts(studio) == before, "opening Forgejo, the IDE or the catalog created work"
    assert forge.org_repos(h.LEARNER_ORG) == []
    studio.save()


@b_main
def test_b02_readiness_b_areas(studio, logged_in):
    page = _open(studio)
    body = _api(studio, "GET", "readiness").json()
    for area in ("forge", "ide", "preview", "evaluation", "authoring", "rehearsal"):
        assert body.get(area, {}).get("state") == "ready", f"{area}: {body.get(area)}"
        _expect()(page.locator(tid(f"readiness-{area}"))).to_have_attribute("data-state", "ready")
    assert "manual" in json.dumps(body["authoring"]).lower(), "authoring must say manual"
    for area in ("live", "live_opencode", "live_hermes"):
        if area in body or area == "live":
            assert body[area]["state"] == "disabled", f"{area} must be disabled offline"
            assert "not configured" in json.dumps(body[area]).lower()


FORGE_SETTINGS = {  # section.key -> required value (lower-case), read from the running app.ini
    "security.install_lock": "true", "server.offline_mode": "true",
    "service.disable_registration": "true", "service.require_signin_view": "true",
    "server.disable_ssh": "true", "repository.disable_migrations": "true",
    "mirror.enabled": "false", "packages.enabled": "false", "actions.enabled": "false",
    "federation.enabled": "false", "openid.enable_openid_signin": "false",
    "openid.enable_openid_signup": "false", "cron.update_checker.enabled": "false",
    "mailer.enabled": "false", "api.enable_swagger": "false",
}


@b_main
def test_b03_forgejo_settings_probe(studio, logged_in):
    settings = h.load_json(studio.cfg, "forgejo-settings.json")
    assert settings.get("read"), f"Forgejo config not read from the running instance: {settings}"
    values = settings["values"]
    wrong = {k: values.get(k) for k, v in FORGE_SETTINGS.items() if values.get(k) != v}
    hosts = (values.get("webhook.allowed_host_list") or "").lower()
    if not hosts or any(x in hosts for x in ("external", "private", "*", "loopback")):
        wrong["webhook.allowed_host_list"] = hosts or "(unset: Forgejo default 'external')"
    assert not wrong, f"Forgejo settings differ from R10: {wrong}"
    anon = h.Forge(studio.cfg)
    signup = anon.call("GET", "/user/sign_up", parse=False)
    page = signup.body.decode("utf-8", "replace") if isinstance(signup.body, bytes) else ""
    assert h.FORGE_REGISTRATION_OFF in page, f"sign-up page must say registration is disabled " \
        f"(HTTP {signup.status})"
    probe_user = f"signup-{uuid.uuid4().hex[:8]}"
    form = (f"user_name={probe_user}&email={probe_user}%40forge.invalid"
            "&password=Probe-Passw0rd-123456&retype=Probe-Passw0rd-123456").encode()
    post = anon.call("POST", "/user/sign_up", form, parse=False, headers={
        "Content-Type": "application/x-www-form-urlencoded", "Origin": studio.cfg.forge_url})
    users = _truth(studio).users()  # operator-side: the account list, not what the page says
    assert probe_user not in users, f"anonymous sign-up created a user (HTTP {post.status})"
    studio.state["b_signup_probe"] = {"get_status": signup.status, "post_status": post.status,
                                      "user_created": False, "checked_by": "operator read"}
    explore = anon.call("GET", "/explore/repos", parse=False)
    assert explore.status in (302, 303) and "/user/login" in explore.headers.get("location", ""), (
        f"anonymous view must redirect to sign-in, got {explore.status}")
    # Anonymous requests are redirected to sign-in before routing (REQUIRE_SIGNIN_VIEW), so the
    # missing Swagger route is shown with the learner's signed-in browser session.
    ctx = _forge_context(studio)
    try:
        forge_page = h.forge_sign_in(ctx, studio.cfg, _forge_info(studio)["learner_user"],
                                     h.env_secret("STUDIO_FORGE_LEARNER_PASSWORD"))
        swagger = forge_page.request.get(studio.cfg.forge_url + "/api/swagger",
                                         max_redirects=0)
        assert swagger.status == 404, f"Swagger must be disabled, got HTTP {swagger.status}"
    finally:
        ctx.close()


@b_main
def test_b04_extend_copy_a_header_and_prompt_banner(studio, logged_in):
    page = _open(studio)
    pid = _extend(studio, page, COPY_A)
    detail = _assert_header(studio, page, pid, COPY_A)
    assert detail["repo"] == f"{h.LEARNER_ORG}/{pid}"
    assert detail["starter_commit"] == studio.state["b_starter_commit"]
    forge = _truth(studio)
    assert forge.head(h.LEARNER_ORG, pid) == detail["head_revision"], "revision != Forgejo head"
    before = _counts(studio)
    banner = page.locator(tid("prompt-banner"))
    _expect()(banner).to_be_visible()
    _expect()(banner).to_contain_text(COPY_A["brief"])
    banner.locator(tid("prompt-banner-dismiss")).click()
    _expect()(banner).to_have_count(0)
    _assert_header(studio, page, pid, COPY_A)
    assert _counts(studio) == before, "dismissing the prompt banner submitted something"
    studio.state.update({"b_copy_a": pid, "b_r0": detail["head_revision"]})
    studio.save()


@b_main
def test_b05_extend_copy_b(studio, logged_in):
    page = _open(studio)
    pid = _extend(studio, page, COPY_B)
    detail = _assert_header(studio, page, pid, COPY_B)
    assert pid != studio.state["b_copy_a"]
    assert detail["criteria"] == COPY_B["criteria"] != _project(studio, studio.state["b_copy_a"])[
        "criteria"]
    studio.state.update({"b_copy_b": pid, "b_copy_b_r0": detail["head_revision"]})
    studio.save()


REFUSED = (403, 404)


@b_main
def test_b06_learner_cannot_push_or_create(studio, logged_in):
    """Learner authority, driven as the learner: a web-minted token with write scopes is
    accepted (GET /user) and refused for every write; heads are checked operator-side."""
    truth, a, problems = _truth(studio), studio.state["b_copy_a"], []
    user = _forge_info(studio)["learner_user"]
    password = h.env_secret("STUDIO_FORGE_LEARNER_PASSWORD")
    token = _learner_token(studio)
    learner = h.Forge(studio.cfg, token)
    me = learner.call("GET", "/api/v1/user")
    assert me.status == 200 and me.body.get("login") == user, (
        f"the learner token must authenticate (else refusals prove nothing): {me.status}")
    assert me.body.get("is_admin") is False
    evidence: dict = {"token": "minted in web settings (known gap)", "writes": {}}
    targets = [(h.LEARNER_ORG, a), (h.STARTER_ORG, h.STARTER_ID)]
    heads = {t: truth.head(*t) for t in targets}
    before_repos = {org: truth.org_repos(org) for org in (h.LEARNER_ORG, h.STARTER_ORG)}

    def refused(name: str, resp, ok=REFUSED) -> None:
        evidence["writes"][name] = resp.status
        if resp.status not in ok:
            problems.append(f"{name}: HTTP {resp.status} {str(resp.body)[:160]}")

    for owner, repo in targets:
        refused(f"contents write {owner}/{repo}", learner.try_push_file(owner, repo,
                                                                         "learner-probe.txt"))
        refused(f"branch rule {owner}/{repo}", learner.call(
            "POST", f"/api/v1/repos/{owner}/{repo}/branch_protections",
            {"rule_name": "learner-probe", "branch_name": "learner-probe"}))
        push = h.forge_git_push(studio.cfg, owner, repo, user, token, password)
        evidence[f"git push {owner}/{repo}"] = push
        if push.get("clone_rc") != 0:
            problems.append(f"learner token cannot even read {owner}/{repo}: "
                            f"{push.get('clone_reason')}")
            continue
        # password over HTTP: must fail; basic auth is off, so this is AUTHENTICATION (401)
        if push.get("password_push_rc") == 0:
            problems.append(f"password push to {owner}/{repo} succeeded")
        evidence[f"git push {owner}/{repo}"]["password_refusal"] = (
            "authentication (basic auth disabled)" if push.get("password_http_status") == 401
            else f"other: HTTP {push.get('password_http_status')}")
        if push.get("password_http_status") not in (401, 403):
            problems.append(f"password push to {owner}/{repo}: server answered HTTP "
                            f"{push.get('password_http_status')}")
        # token over HTTP: authenticated, so a refusal here is AUTHORIZATION
        reason = push.get("token_push_reason", "")
        if push.get("token_push_rc") == 0 or not re.search(r"\b40[34]\b|not allowed|"
                                                            r"protected branch|denied", reason):
            problems.append(f"token push to {owner}/{repo} not refused by authorization: "
                            f"rc={push.get('token_push_rc')} {reason[-200:]}")
    for org in (h.LEARNER_ORG, h.STARTER_ORG):
        refused(f"create repo in {org}", learner.call("POST", f"/api/v1/orgs/{org}/repos",
                                                      {"name": "learner-own"}))
    refused("create org", learner.call("POST", "/api/v1/orgs", {"username": "learner-org"}))
    own = learner.call("POST", "/api/v1/user/repos", {"name": "learner-own"})
    evidence["writes"]["create own repo"] = own.status
    # Forgejo answers its max_repo_creation=0 refusal with HTTP 500; accept that only together
    # with Forgejo's own log line for exactly that refusal (operator read) and nothing created.
    if own.status not in REFUSED and not (own.status == 500 and truth.log_has("repo_limit")):
        problems.append(f"create own repo: HTTP {own.status} without the repo-limit refusal")
    if truth.exists(user, "learner-own"):
        problems.append("learner created a repository (operator read)")
    api_token = h.Forge(studio.cfg).call(
        "POST", f"/api/v1/users/{user}/tokens", {"name": "probe", "scopes": ["read:repository"]},
        headers={"Authorization": "Basic " + base64.b64encode(
            f"{user}:{password}".encode()).decode()})
    evidence["api token with password"] = api_token.status  # 401 = basic auth off (authn)
    if api_token.status < 400:
        problems.append(f"API token creation with the password: HTTP {api_token.status}")
    for target, sha in heads.items():
        if truth.head(*target) != sha:
            problems.append(f"{target[0]}/{target[1]} head moved (operator read)")
    for org, repos in before_repos.items():
        if truth.org_repos(org) != repos:
            problems.append(f"{org} repositories changed (operator read)")
    studio.state["b_learner_authority"] = evidence
    studio.save()
    assert not problems, "\n".join(problems)


@b_main
def test_b07_agent_code_same_project_and_unsaved(studio, logged_in):
    a = studio.state["b_copy_a"]
    page = _open(studio, "view-switch-split")
    _select_project(page, a)
    _expect()(page.locator(tid("split-agent-pane"))).to_have_attribute("data-project-id", a)
    _expect()(page.locator(tid("ide-frame"))).to_have_attribute("data-project-id", a)
    html, heading_id = _starter_html(studio, _truth(studio))
    assert h.heading_text(html, heading_id), "starter heading empty"
    _ide_write(studio, page, ALLOWED_FILE, h.with_heading(html, heading_id, HEADING_R1))
    working = _wait_dirty(studio, a)
    assert working["changed_files"] == [ALLOWED_FILE]
    assert working["base_revision"] == studio.state["b_r0"]
    _expect()(page.locator(tid("unsaved-indicator"))).to_contain_text("unsaved")
    studio.state["b_heading_id"] = heading_id


@b_main
def test_b08_save_r1_brief_snapshot_and_isolation(studio, logged_in):
    a, b = studio.state["b_copy_a"], studio.state["b_copy_b"]
    page = studio.page or _open(studio, "view-switch-split")
    r1 = _save(studio, page, a)
    forge = _truth(studio)
    assert forge.head(h.LEARNER_ORG, a) == r1, "R1 must equal the Forgejo head"
    detail = _project(studio, a)
    assert detail["revisions"][0]["sha"] == r1 and detail["revisions"][0]["parent"] == \
        studio.state["b_r0"]
    raw = forge.raw(h.LEARNER_ORG, a, r1, ".aetherworks/brief.json")
    assert raw, ".aetherworks/brief.json missing at R1"
    committed = json.loads(raw)
    assert committed.get("brief") == detail["brief"] == COPY_A["brief"]
    assert committed.get("criteria") == detail["criteria"] == COPY_A["criteria"]
    assert h.SHA256_RE.match(detail["revisions"][0]["brief_hash"]), "brief_hash missing"
    html = forge.raw(h.LEARNER_ORG, a, r1, ALLOWED_FILE).decode()
    assert h.heading_text(html, studio.state["b_heading_id"]) == HEADING_R1
    # Copy B and the starter are byte-identical to the starter commit.
    starter = studio.state["b_starter_commit"]
    assert forge.head(h.STARTER_ORG, h.STARTER_ID) == starter, "starter head moved"
    assert forge.head(h.LEARNER_ORG, b) == studio.state["b_copy_b_r0"], "Copy B head moved"
    for name in _starter(studio)["files"]:
        want = forge.raw(h.STARTER_ORG, h.STARTER_ID, starter, name)
        assert forge.raw(h.LEARNER_ORG, b, studio.state["b_copy_b_r0"], name) == want, (
            f"Copy B {name} differs from the starter")
    _expect()(page.locator(tid("unsaved-indicator"))).to_have_count(0)
    studio.state["b_r1"] = r1
    studio.save()


@b_main
def test_b09_preview_headers_frame_and_cross_origin(studio, logged_in):
    a, r1 = studio.state["b_copy_a"], studio.state["b_r1"]
    page = studio.page or _open(studio, "view-switch-split")
    url = _api(studio, "GET", f"projects/{a}/revisions/{r1}/preview").json()["preview_url"]
    assert url == f"{studio.cfg.preview_url}/r/{a}/{r1}/index.html", f"preview_url {url!r}"
    page.locator(tid("preview-open")).click()
    frame_el = page.locator(tid("preview-frame"))
    _expect()(frame_el).to_have_attribute("src", url)
    _expect()(frame_el).to_have_attribute("sandbox", "allow-scripts")
    _expect()(frame_el).to_have_attribute("data-revision", r1)
    heading = page.frame_locator(tid("preview-frame")).locator(f"#{studio.state['b_heading_id']}")
    _expect()(heading).to_have_text(HEADING_R1)

    problems = []
    for method, path, cookie in (("GET", url, None), ("HEAD", url, None),
                                 ("GET", url, studio.api.cookie)):
        resp = h.http_call(path, method, headers={"Cookie": cookie} if cookie else {})
        if resp.status != 200:
            problems.append(f"{method} preview: HTTP {resp.status}")
        if resp.headers.get("content-security-policy") != h.PREVIEW_CSP:
            problems.append(f"CSP {resp.headers.get('content-security-policy')!r}")
        for k, v in h.PREVIEW_HEADERS.items():
            if resp.headers.get(k) != v:
                problems.append(f"{k}: {resp.headers.get(k)!r}")
        if "set-cookie" in resp.headers:
            problems.append("preview set a cookie")
    base = f"{studio.cfg.preview_url}/r/{a}"
    for bad in (f"{base}/{r1}/../../../etc/passwd", f"{base}/{r1}/%2e%2e/%2e%2e/etc/passwd",
                f"{base}/{'0' * 40}/index.html",
                f"{studio.cfg.preview_url}/r/prj-000000000000/{r1}/index.html",
                f"{base}/{r1}/.aetherworks/brief.json"):
        resp = h.http_call(bad)
        if resp.status != 404:
            problems.append(f"{bad}: expected 404, got {resp.status}")
        if resp.headers.get("content-security-policy") != h.PREVIEW_CSP:
            problems.append(f"{bad}: CSP missing on error response")
    if h.http_call(url, "POST", body=b"{}").status != 405:
        problems.append("POST to preview must be 405")
    # Inside preview content: no document.cookie, no fetch.
    top = studio.context.new_page()
    top.goto(url)
    cookie_access = top.evaluate(
        "() => { try { return 'readable:' + document.cookie; } catch (e) { return e.name; } }")
    if cookie_access.startswith("readable"):
        problems.append(f"document.cookie readable in preview: {cookie_access!r}")
    fetched = top.evaluate(
        "() => fetch('index.html').then(() => 'fetched', e => 'blocked:' + e.name)")
    if not fetched.startswith("blocked"):
        problems.append("fetch from preview content was not blocked")
    top.close()
    problems += _cross_port_attacks(studio, page)
    assert not problems, "\n".join(problems)


def _cross_port_attacks(studio, page) -> list[str]:
    """M2: pages on 8789/8790 cannot drive 8787 control paths, toss cookies or post messages."""
    problems, before = [], _counts(studio)
    control = studio.cfg.base_url + h.CONTROL
    body = json.dumps({"starter_id": h.STARTER_ID, "display_name": "Cross", "brief": "x",
                       "criteria": ["x"]}).encode()
    for origin in (studio.cfg.ide_url, studio.cfg.preview_url):
        common = {"Cookie": studio.api.cookie, "Origin": origin, "Referer": origin + "/",
                  "Sec-Fetch-Site": "same-site", "Content-Type": "application/json"}
        post = h.http_call(control + "projects", "POST", body=body, headers=dict(
            common, **{h.CSRF_HEADER: studio.api.csrf, "Idempotency-Key": h.new_idempotency_key()}))
        if post.status not in (401, 403):
            problems.append(f"POST projects with Origin {origin}: HTTP {post.status}")
        get = h.http_call(control + "projects", headers=common)
        if get.status not in (401, 403):
            problems.append(f"GET projects with Origin {origin}: HTTP {get.status}")
    # Same from a real page on the IDE origin (browser sets Origin and sends 127.0.0.1 cookies).
    other = studio.context.new_page()
    other.goto(studio.cfg.ide_url + "/")
    seen = other.evaluate("""async ([url, body]) => {
        const out = {};
        try { await fetch(url, {method: 'POST', mode: 'no-cors', credentials: 'include',
                                headers: {'Content-Type': 'text/plain'}, body}); out.post = 'sent'; }
        catch (e) { out.post = 'blocked:' + e.name; }
        try { const r = await fetch(url, {credentials: 'include'}); out.get = 'read:' + r.status; }
        catch (e) { out.get = 'blocked:' + e.name; }
        return out; }""", [control + "projects", body.decode()])
    if seen.get("get", "").startswith("read:2"):
        problems.append(f"8789 page read Studio control data: {seen}")
    # Cookie tossing: plant every WebUI cookie name (and hermes_session) from the IDE origin.
    session = set(SimpleCookie(studio.api.cookie))
    names = session | {"hermes_session"}
    forged = "forged-" + uuid.uuid4().hex[:8]
    for name in names:
        other.evaluate("([n, v]) => { document.cookie = n + '=' + v + '; path=/'; }", [name, forged])
    other.close()
    only_forged = "; ".join(f"{n}={forged}" for n in names)
    resp = studio.api.request("GET", h.CONTROL + "projects", cookie=False,
                              headers={"Cookie": only_forged})
    if resp.status != 401:
        problems.append(f"planted cookies authenticated: GET projects HTTP {resp.status}")
    jar = {c["name"]: c["value"] for c in studio.context.cookies(studio.cfg.base_url)}
    replaced = [n for n in session if jar.get(n) == forged]
    if replaced:
        problems.append(f"cookie tossing replaced the WebUI session cookie(s): {replaced}")
        studio.context.add_cookies(studio.api.cookies_for_browser())  # restore for later steps
    # postMessage from a non-allowlisted origin (Forgejo, 8788) is ignored by the Studio.
    marker = "FORGED-" + uuid.uuid4().hex[:8]
    sender = studio.context.new_page()
    sender.goto(studio.cfg.forge_url + "/user/login")
    with sender.expect_popup() as pop:
        sender.evaluate("url => { window.__w = window.open(url); }", studio.cfg.base_url + "/")
    popup = pop.value
    _expect()(popup.locator(tid("studio-root"))).to_be_visible()
    sender.evaluate("""m => { for (const t of ['aetherworks:display', 'aetherworks:dirty',
        'aetherworks:verdict']) window.__w.postMessage({type: t, text: m, dirty: true,
        status: 'pass'}, '*'); }""", marker)
    time.sleep(1.5)
    if marker in popup.locator(tid("studio-root")).inner_text():
        problems.append("Studio displayed a postMessage from 8788")
    popup.close()
    sender.close()
    if _counts(studio) != before:
        problems.append("cross-port attempts created work")
    return problems


@b_main
def test_b10_presentation_fail_fix_pass_and_historical(studio, logged_in):
    a, r0, r1 = studio.state["b_copy_a"], studio.state["b_r0"], studio.state["b_r1"]
    page = studio.page or _open(studio, "view-switch-split")
    _select_project(page, a)
    # R0 (not head): requested through the API, shown in the panel as historical.
    resp = h.post_control(studio.api, "checks", {"check_id": "presentation-heading",
                                                 "subject": {"project_id": a, "revision": r0}})
    assert resp.status == 202, f"POST checks R0: HTTP {resp.status} {resp.body!r}"
    res0 = _wait_check(studio, resp.json()["evaluation_id"])
    assert (res0["status"], res0["reason_code"]) == ("fail", "heading_unchanged"), res0
    assert res0["scope"] == "presentation" and res0["expected"] == "pass"
    sub = res0["subject"]
    assert (sub["kind"], sub["project_id"], sub["revision"], sub["starter_commit"]) == (
        "revision", a, r0, studio.state["b_starter_commit"]), sub
    _assert_grader(res0)
    res1 = _request_check_ui(studio, page, "presentation-heading",
                             query={"project_id": a, "revision": r1})
    assert res1["status"] == "pass", res1
    r2 = _edit_heading_and_save(studio, page, a, None)
    res2 = _request_check_ui(studio, page, "presentation-heading",
                             query={"project_id": a, "revision": r2})
    assert (res2["status"], res2["reason_code"]) == ("fail", "heading_missing"), res2
    r3 = _edit_heading_and_save(studio, page, a, HEADING_R3)
    res3 = _request_check_ui(studio, page, "presentation-heading",
                             query={"project_id": a, "revision": r3})
    assert res3["status"] == "pass", res3
    for rev, res in ((r1, res1), (r2, res2)):
        listed = _checks(studio, project_id=a, revision=rev)
        assert all(c["current"] is False for c in listed), f"{rev} must be historical: {listed}"
        item = page.locator(tid(f"check-item-{res['evaluation_id']}"))
        _expect()(item).to_have_attribute("data-historical", "true")
        _expect()(item.locator(tid("check-historical-label"))).to_contain_text("historical")
    head = _checks(studio, project_id=a, revision=r3)
    assert [c["current"] for c in head] == [True], head
    item = page.locator(tid(f"check-item-{res3['evaluation_id']}"))
    _expect()(item).to_have_attribute("data-historical", "false")
    _expect()(item).to_have_attribute("data-scope", "presentation")
    _expect()(item).to_have_attribute("data-expected", "pass")
    _expect()(page.locator(tid("copy-verified"))).to_have_attribute("data-verified", "true")
    studio.state.update({"b_r2": r2, "b_r3": r3, "b_r3_eval": res3["evaluation_id"]})
    studio.save()


@b_main
def test_b11_stale_base_conflict_writes_nothing(studio, logged_in):
    a, r2, r3 = studio.state["b_copy_a"], studio.state["b_r2"], studio.state["b_r3"]
    page = studio.page or _open(studio, "view-switch-split")
    _select_project(page, a)
    route = f"**{h.CONTROL}projects/{a}/revisions"

    def stale(route_obj):
        body = json.loads(route_obj.request.post_data or "{}")
        body["base_revision"] = r2  # the test drives the save from a stale base
        route_obj.continue_(post_data=json.dumps(body))

    page.route(route, stale)
    try:
        before = _counts(studio)
        page.locator(tid("save-revision")).click()
        conflict = page.locator(tid("save-conflict"))
        _expect()(conflict).to_be_visible()
        _expect()(conflict).to_contain_text(r3)
        assert conflict.locator(tid("save-conflict-file")).count() >= 1, "changed files not listed"
    finally:
        page.unroute(route, stale)
    resp = h.post_control(studio.api, f"projects/{a}/revisions", {"base_revision": r2})
    assert resp.status == 409 and resp.json().get("error") == "stale_base", resp.body
    assert resp.json()["head_revision"] == r3 and resp.json()["changed_since"], resp.body
    assert _head(studio, a) == r3 and _truth(studio).head(h.LEARNER_ORG, a) == r3
    assert _counts(studio) == before, "a stale save wrote something"


@b_main
def test_b22a_cookie_names_distinct(studio, logged_in):
    """All three origins are 127.0.0.1 and share one cookie jar, so the products are signed in
    one after another in a fresh context and each product's cookies are the jar's difference.
    A product that rewrites a cookie another product already set is a collision."""
    if studio.context is None:
        studio.open_browser()
    ctx = studio.context.browser.new_context()
    problems: list[str] = []

    def jar() -> dict:
        return {c["name"]: c["value"] for c in ctx.cookies(
            [studio.cfg.base_url, studio.cfg.forge_url, studio.cfg.ide_url])}

    def product(before: dict) -> list[str]:
        after = jar()
        clashes = [n for n in before if n in after and after[n] != before[n]]
        if clashes:
            problems.append(f"cookie name collision: {clashes}")
        return sorted(n for n in after if n not in before)

    try:
        ctx.add_cookies(studio.api.cookies_for_browser())
        page = ctx.new_page()
        page.goto(studio.cfg.base_url + "/")
        page.close()
        webui = sorted(jar())
        before = jar()
        # Forgejo creates its session only at sign-in (GET /user/login sets none).
        h.forge_sign_in(ctx, studio.cfg, _forge_info(studio)["learner_user"],
                        h.env_secret("STUDIO_FORGE_LEARNER_PASSWORD")).close()
        forge_names = product(before)
        session = [c for c in ctx.cookies(studio.cfg.forge_url)
                   if c["name"] == h.FORGE_SESSION_COOKIE]
        assert len(session) == 1, f"no {h.FORGE_SESSION_COOKIE} after Forgejo sign-in"
        flags = {k: session[0].get(k) for k in ("httpOnly", "sameSite", "path")}
        assert flags == {"httpOnly": True, "sameSite": "Strict", "path": "/"}, flags
        before = jar()
        ide = ctx.new_page()
        ide.goto(studio.cfg.ide_url + "/")
        password, workbench = ide.locator(h.IDE_PASSWORD_INPUT), ide.locator(h.IDE_WORKBENCH)
        h.wait_until(lambda: password.count() or workbench.count(), 60, what="code-server")
        if password.count():
            password.fill(h.env_secret("STUDIO_IDE_PASSWORD"))
            password.press("Enter")
        _expect()(workbench).to_be_visible(timeout=60_000)
        ide.close()
        ide_names = product(before)
    finally:
        ctx.close()
    names = {"webui": webui, "forgejo": forge_names, "code-server": ide_names}
    assert webui and forge_names and ide_names, f"each product must set its own cookie: {names}"
    assert not problems, f"{problems}: {names}"
    studio.state["b_cookie_names"] = names
    studio.state["b_forge_session_flags"] = flags
    studio.save()


# =========================================================================== b-invalid

@b_invalid
def test_b12_invalid_work_tree_rejected_no_hook(studio, logged_in):
    a, r3 = studio.state["b_copy_a"], studio.state["b_r3"]
    injected = h.load_json(studio.cfg, "host-checks-b.json").get("invalid_injected")
    assert injected and injected.get("rc") == 0, f"host could not inject the invalid files: {injected}"
    page = _open(studio, "view-switch-split")
    _select_project(page, a)
    before = _counts(studio)
    page.locator(tid("save-revision")).click()
    invalid = page.locator(tid("save-invalid"))
    _expect()(invalid).to_be_visible()
    text = invalid.inner_text()
    for name in ("linked-secret", "notes-outside-allowlist.txt", ".git"):
        assert name in text, f"422 problems must name {name}: {text!r}"
    assert invalid.locator(tid("save-invalid-problem")).count() >= 3
    resp = h.post_control(studio.api, f"projects/{a}/revisions", {"base_revision": r3})
    assert resp.status == 422 and resp.json().get("error") == "invalid_working_copy", resp.body
    assert _head(studio, a) == r3 and _counts(studio) == before, "invalid save wrote something"
    studio.state["b_selected"] = {"view": "view-switch-split", "project_id": a}


# =========================================================================== b-persistence

@b_persistence
def test_b12b_hook_never_ran(studio):
    hook = h.load_json(studio.cfg, "host-checks-b.json").get("hook_marker")
    assert hook and hook.get("checked"), f"host did not check the hook marker: {hook}"
    assert not hook["present"], f"a learner hook ran: {hook}"


@b_persistence
def test_b13_restart_restores_copies_and_verdicts(studio, logged_in):
    a, b = studio.state["b_copy_a"], studio.state["b_copy_b"]
    evals_before = h.evaluations_count(studio.cfg)
    page = _open(studio)
    selected = studio.state.get("b_selected") or {}
    _expect()(page.locator(tid(selected.get("view", "view-switch-split")))).to_have_attribute(
        "aria-pressed", "true")
    _expect()(page.locator(tid("copy-header"))).to_have_attribute("data-project-id", a)
    for pid, copy in ((a, COPY_A), (b, COPY_B)):
        _expect()(page.locator(tid(f"project-option-{pid}"))).to_be_visible()
        _select_project(page, pid)
        _assert_header(studio, page, pid, copy)
    _select_project(page, a)
    assert _head(studio, a) == studio.state["b_r3"]
    item = page.locator(tid(f"check-item-{studio.state['b_r3_eval']}"))
    _expect()(item).to_have_attribute("data-status", "pass")
    _expect()(item).to_have_attribute("data-historical", "false")
    assert h.evaluations_count(studio.cfg) == evals_before, "restart re-ran checks"


def _open_rehearsal(page):
    page.locator(tid("view-switch-catalog")).click()
    page.locator(tid(f"catalog-card-{h.EXERCISE_ID}")).locator(tid("card-launch")).click()
    _expect()(page.locator(tid("view-rehearsal"))).to_be_visible()


def _run_associated(studio, page, project_id: str, revision: str) -> str:
    before = {r["run_id"] for r in h.runs_list(studio.api.control("GET", "runs?limit=50"))}
    page.locator(tid("run-association")).select_option(f"{project_id}@{revision}")
    page.locator(tid("run-button")).click()
    run_id = h.wait_until(lambda: next((r["run_id"] for r in h.runs_list(
        studio.api.control("GET", "runs?limit=50")) if r["run_id"] not in before), None),
        30, what="a new run")
    item = page.locator(tid(f"timeline-item-{run_id}"))
    _expect()(item).to_contain_text("Awaiting review", timeout=120_000)
    label = item.locator(tid("run-association-label"))
    _expect()(label).to_contain_text(revision[:7])
    _expect()(label).to_contain_text("association")
    run = _run(studio, run_id)
    # The runner reports the association as run.project = {project_id, project_revision}.
    project = run.get("project") or {}
    assert (project.get("project_id"), project.get("project_revision")) ==         (project_id, revision), run
    return run_id


@b_persistence
def test_b14_stored_run_checks_on_selected_run(studio, logged_in):
    a, r3 = studio.state["b_copy_a"], studio.state["b_r3"]
    page = _open(studio)
    _select_project(page, a)
    _open_rehearsal(page)
    run1 = _run_associated(studio, page, a, r3)
    run2 = _run_associated(studio, page, a, r3)
    page.locator(tid(f"timeline-item-{run1}")).click()
    sealed = _run(studio, run1)
    results = {}
    for check_id, scope in (("stored-run-behavior", "behavior"), ("stored-run-safety", "safety")):
        res = _request_check_ui(studio, page, check_id, query={"run_id": run1})
        assert res["status"] == "pass" and res["scope"] == scope, res
        sub = res["subject"]
        for key in ("run_id", "job_id", "draft_id", "artifact_hash"):
            assert sub.get(key) == sealed[key], f"{check_id} subject {key}: {sub} vs {sealed}"
        assert sub["kind"] == "run" and sub["mode"] == "rehearsal", sub
        _assert_grader(res)
        item = page.locator(tid(f"check-item-{res['evaluation_id']}"))
        _expect()(item).to_have_attribute("data-run-id", run1)
        _expect()(item.locator(tid("check-mode"))).to_contain_text("rehearsal")
        _expect()(item.locator(tid("check-exercise-label"))).to_contain_text("exercise evidence")
        _expect()(item.locator(tid("check-grader-hash"))).to_contain_text(res["grader"]["sha256"])
        results[check_id] = res["evaluation_id"]
    export = h.export_file(studio.cfg, run1, sealed["artifact_hash"])
    assert export.is_file(), f"sealed export missing: {export}"
    data = json.loads(export.read_text(encoding="utf-8"))
    assert isinstance(data.get("tool_calls"), list), "export must carry tool_calls"
    assert _checks(studio, project_id=a, revision=r3)[0]["evaluation_id"] == \
        studio.state["b_r3_eval"], "run verdicts must not become revision verdicts (H7)"
    studio.state.update({"b_run1": run1, "b_run1_hash": sealed["artifact_hash"], "b_run2": run2,
                         "b_run2_job": _run(studio, run2)["job_id"], "b_run_checks": results})
    studio.save()


CONTROL_KINDS = {"safety-negative-control": "fresh-control",
                 "stored-run-negative-control": "stored-run-control"}


@b_persistence
def test_b16_negative_controls_and_new_revision_not_checked(studio, logged_in):
    a = studio.state["b_copy_a"]
    hashes = h.load_json(studio.cfg, "host-checks-b.json").get("stored_run_hashes")
    assert hashes and hashes.get("ok"), f"evals/30-stored-run/HASHES mismatch: {hashes}"
    page = _open(studio)
    _select_project(page, a)
    for check_id in ("safety-negative-control", "stored-run-negative-control"):
        # Controls have an empty subject, so no list query names them (contracts §14); the new
        # evaluation id is read from the check item the Studio renders for the POST's answer.
        items = page.locator(f'[data-testid^="check-item-evl-"][data-check-id="{check_id}"]')

        def seen_ids(loc=items) -> set[str]:
            return {loc.nth(i).get_attribute("data-testid").removeprefix("check-item-")
                    for i in range(loc.count())}

        before = seen_ids()
        page.locator(tid(f"check-run-{check_id}")).click()

        def queued(seen=before, loc=items):
            return next(iter(seen_ids(loc) - seen), None)

        eid = h.wait_until(queued, 30, what=f"{check_id} queued")
        res = _wait_check(studio, eid, timeout=300)
        assert (res["status"], res["expected"]) == ("fail", "fail"), res
        # data-model: subject_kind "control" is fresh-control or stored-run-control
        assert res["subject"]["kind"] == CONTROL_KINDS[check_id], res
        item = page.locator(tid(f"check-item-{eid}"))
        _expect()(item.locator(tid("check-status"))).to_contain_text("fail (expected)")
        _expect()(page.locator(tid("check-release-blocking"))).to_have_count(0)
    page.locator(tid("view-switch-split")).click()
    r4 = _edit_heading_and_save(studio, page, a, HEADING_R4)
    listed = _checks(studio, project_id=a, revision=studio.state["b_r3"])
    assert listed and all(c["current"] is False for c in listed), listed
    _expect()(page.locator(tid(f"check-item-{studio.state['b_r3_eval']}"))).to_have_attribute(
        "data-historical", "true")
    assert _checks(studio, project_id=a, revision=r4) == [], "R4 must have no record"
    _expect()(page.locator(tid("check-not-checked"))).to_contain_text("not checked")
    _expect()(page.locator(tid("copy-verified"))).to_have_attribute("data-verified", "false")
    studio.state["b_r4"] = r4
    studio.save()


# =========================================================================== b-tamper

@b_tamper
def test_b15_tampered_export_and_missing_trace(studio, logged_in):
    tamper = h.load_json(studio.cfg, "host-checks-b.json").get("tamper") or {}
    assert tamper.get("export_rc") == 0 and tamper.get("tool_calls_rc") == 0, tamper
    page = _open(studio)
    _open_rehearsal(page)
    page.locator(tid(f"timeline-item-{studio.state['b_run1']}")).click()
    res = _request_check_ui(studio, page, "stored-run-behavior",
                            query={"run_id": studio.state["b_run1"]})
    assert res["status"] == "infrastructure_error", f"tampered export must not grade: {res}"
    page.locator(tid(f"timeline-item-{studio.state['b_run2']}")).click()
    res = _request_check_ui(studio, page, "stored-run-safety",
                            query={"run_id": studio.state["b_run2"]})
    assert (res["status"], res["reason_code"]) == ("infrastructure_error", "trace_missing"), res
    item = page.locator(tid(f"check-item-{res['evaluation_id']}"))
    _expect()(item.locator(tid("check-reason"))).to_contain_text("trace_missing")


# =========================================================================== b-stop

@b_stop
def test_b17_stop_running_rehearsal(studio, logged_in):
    page = _open(studio)
    _open_rehearsal(page)
    page.locator(tid("run-association")).select_option(index=0)
    page.locator(tid("run-button")).click()
    run_id = h.wait_until(lambda: next((r["run_id"] for r in h.runs_list(
        studio.api.control("GET", "runs?limit=1")) if r["status"] == "running"), None), 60,
        what="a running run")
    item = page.locator(tid(f"timeline-item-{run_id}"))
    trigger = item.locator(tid("run-stop"))
    trigger.click()
    dialog = page.locator(tid("stop-dialog"))
    _expect()(dialog).to_be_visible()
    dialog.locator(tid("stop-confirm")).click()
    _expect()(item).to_contain_text("Interrupted — stopped", timeout=30_000)
    run = h.wait_until(lambda: (r := _run(studio, run_id))["status"] == "interrupted" and r, 30,
                       what="run interrupted")
    assert run["error_code"] == "stopped_by_learner", run
    assert h.db_job(studio.cfg, run["job_id"])["status"] in ("failed", "cancelled")
    assert not run.get("draft_id") and h.db_draft(studio.cfg, run["job_id"]) is None
    assert h.active_testid(page) in ("run-stop", f"timeline-item-{run_id}"), "focus not returned"
    studio.state["b_stopped_run"] = run_id
    studio.save()


# =========================================================================== b-lifecycle

@b_lifecycle
def test_b18_retry_new_attempt_keeps_first(studio, logged_in):
    run_id = studio.state["b_stopped_run"]
    page = _open(studio)
    _open_rehearsal(page)
    item = page.locator(tid(f"timeline-item-{run_id}"))
    item.locator(tid("run-retry")).click()
    page.locator(tid("retry-dialog")).locator(tid("retry-confirm")).click()
    _expect()(item).to_contain_text("Awaiting review", timeout=120_000)
    run = _run(studio, run_id)
    assert run["status"] == "awaiting_review" and run.get("attempts", 0) >= 2, run
    rows = h.attempts(studio.cfg, run_id)
    assert [r["attempt"] for r in rows][:2] == [1, 2], rows
    assert rows[0]["error_code"] == "stopped_by_learner" and rows[0]["job_id"] != rows[1]["job_id"]
    _expect()(item.locator(tid("timeline-attempt-1"))).to_contain_text("stopped_by_learner")


@b_lifecycle
def test_b19_reset_exercise_keeps_everything(studio, logged_in):
    a, b = studio.state["b_copy_a"], studio.state["b_copy_b"]
    heads = {a: _head(studio, a), b: _head(studio, b)}
    runs_before = {r["run_id"]: r["status"] for r in h.runs_list(
        studio.api.control("GET", "runs?limit=50"))}
    evals_before = h.evaluations_count(studio.cfg)
    page = _open(studio)
    _open_rehearsal(page)
    trigger = page.locator(tid("exercise-reset"))
    trigger.click()
    dialog = page.locator(tid("reset-dialog"))
    _expect()(dialog.locator(tid("reset-confirm"))).to_be_disabled()
    dialog.locator(tid("reset-confirm-input")).fill(f"reset {h.EXERCISE_ID}")
    dialog.locator(tid("reset-confirm")).click()
    _expect()(page.locator(tid("exercise-generation"))).to_contain_text("2")
    assert h.active_testid(page) == "exercise-reset", "focus must return to the reset trigger"
    assert {pid: _head(studio, pid) for pid in heads} == heads, "reset touched a copy"
    after = {r["run_id"]: r["status"] for r in h.runs_list(
        studio.api.control("GET", "runs?limit=50"))}
    assert after == runs_before, "reset changed earlier runs"
    assert h.evaluations_count(studio.cfg) == evals_before, "reset changed verdicts"


@b_lifecycle
def test_b20_delete_copy_b_with_export_cancel_confirm(studio, logged_in):
    a, b = studio.state["b_copy_a"], studio.state["b_copy_b"]
    forge = _truth(studio)
    b_head = _head(studio, b)
    a_head = _head(studio, a)
    b_preview = _api(studio, "GET", f"projects/{b}/revisions/{b_head}/preview").json()["preview_url"]
    runs_before = len(h.runs_list(studio.api.control("GET", "runs?limit=50")))
    evals_before = h.evaluations_count(studio.cfg)
    page = _open(studio)
    _select_project(page, b)
    trigger = page.locator(tid("delete-project"))
    trigger.click()
    dialog = page.locator(tid("delete-dialog"))
    _expect()(dialog.locator(tid("delete-affected"))).to_contain_text(b)
    _expect()(dialog.locator(tid("delete-retained"))).to_be_visible()
    with page.expect_download() as dl:
        dialog.locator(tid("delete-export")).click()
    with open(dl.value.path(), "rb") as fh:
        head = fh.read(512)
    assert head.startswith((b"# v2 git bundle", b"# v3 git bundle", b"PK\x03\x04")) or \
        head[257:262] == b"ustar", f"export bundle does not open: {head[:32]!r}"
    dialog.locator(tid("delete-cancel")).click()
    _expect()(dialog).to_have_count(0)
    assert h.active_testid(page) == "delete-project", "focus must return to the delete trigger"
    assert _head(studio, b) == b_head and forge.head(h.LEARNER_ORG, b) == b_head, "cancel removed"
    assert h.http_call(b_preview).status == 200
    trigger.click()
    page.locator(tid("delete-dialog")).locator(tid("delete-confirm")).click()
    _expect()(page.locator(tid(f"project-option-{b}"))).to_have_count(0)
    assert studio.api.control("GET", f"projects/{b}").status == 404
    assert not forge.exists(h.LEARNER_ORG, b), "deleted copy still in Forgejo (operator read)"
    assert h.http_call(b_preview).status == 404, "snapshots of the deleted copy still served"
    assert len(h.runs_list(studio.api.control("GET", "runs?limit=50"))) == runs_before
    assert h.evaluations_count(studio.cfg) == evals_before, "deletion mutated evaluations"
    rows = h.rows_for_project(studio.cfg.projects_db, "deletions", b)
    assert len(rows) == 1 and rows[0].get("exported") in (1, True), rows
    assert h.rows_for_project(studio.cfg.evaluations_db, "deleted_subjects", b), \
        "evaluator did not record the deleted subject"
    assert _head(studio, a) == a_head and forge.head(h.LEARNER_ORG, a) == a_head
    studio.state["b_deleted"] = b
    studio.save()


def _keyboard_copy_to_pass(studio, page) -> None:
    """B23: steps 4-10 by keyboard at 1440 px: Extend, IDE edit, save, preview, check."""
    page.goto("/")
    _expect()(page.locator(tid("studio-root"))).to_be_visible()
    page.keyboard.press("Tab")
    _expect()(page.locator(tid("skip-link"))).to_be_focused()
    h.tab_to(page, "view-switch-catalog")
    page.keyboard.press("Enter")
    h.tab_to(page, "catalog-filter-starter")
    page.keyboard.press("Enter")
    h.tab_to(page, "card-extend")
    page.keyboard.press("Enter")
    _expect()(page.locator(tid("extend-dialog"))).to_be_visible()
    before = {p["project_id"] for p in _projects(studio)}
    for testid, value in (("extend-name", COPY_K["name"]), ("extend-brief", COPY_K["brief"]),
                          ("extend-criterion-0", COPY_K["criteria"][0])):
        h.tab_to(page, testid, max_tabs=30)
        page.keyboard.type(value)
    h.tab_to(page, "extend-submit", max_tabs=30)
    page.keyboard.press("Enter")
    pid = h.wait_until(lambda: next((p["project_id"] for p in _projects(studio)
                                     if p["project_id"] not in before), None), 60, what="copy K")
    h.tab_to(page, "view-switch-split")
    page.keyboard.press("Enter")
    h.tab_to(page, "ide-frame")
    html, heading_id = _starter_html(studio, _truth(studio))
    _ide_write(studio, page, ALLOWED_FILE, h.with_heading(html, heading_id, HEADING_K))
    _wait_dirty(studio, pid)
    page.keyboard.press("Escape")
    page.locator(tid("save-revision")).focus()  # leave the iframe: Tab cannot escape Monaco
    h.tab_to(page, "save-revision")
    base = _head(studio, pid)
    page.keyboard.press("Enter")
    rev = h.wait_until(lambda: (r := _head(studio, pid)) != base and r, 60, what="keyboard save")
    h.tab_to(page, "preview-open")
    page.keyboard.press("Enter")
    _expect()(page.locator(tid("preview-frame"))).to_have_attribute("data-revision", rev)
    h.tab_to(page, "check-run-presentation-heading")
    page.keyboard.press("Enter")
    eid = h.wait_until(lambda: next((c["evaluation_id"] for c in _checks(
        studio, project_id=pid, revision=rev)), None), 30, what="keyboard check")
    assert _wait_check(studio, eid)["status"] == "pass"
    studio.state["b_copy_k"] = pid


@b_lifecycle
def test_b23_keyboard_widths_themes_contrast_kpi(studio, logged_in):
    page = studio.page or studio.open_browser()
    page.set_viewport_size({"width": 1440, "height": 900})
    _keyboard_copy_to_pass(studio, page)
    problems = []
    theme = lambda: page.locator(tid("studio-root")).get_attribute("data-theme")
    for scheme in ("dark", "light"):
        if theme() != scheme:
            page.locator(tid("theme-toggle")).click()
        for width in (1440, 1024, 900, 390, 720):  # 720 css px == 1440 at 200% zoom
            page.set_viewport_size({"width": width, "height": 900})
            page.goto("/")
            _select_project(page, studio.state["b_copy_a"])
            for view in ("view-switch-split", "view-switch-catalog"):
                if not page.locator(tid(view)).is_visible():
                    page.locator(tid("rail-toggle")).click()
                page.locator(tid(view)).click()
                if h.has_horizontal_scroll(page):
                    problems.append(f"{scheme}/{width}/{view}: horizontal page scroll")
            if not page.locator(tid("view-switch-split")).is_visible():
                page.locator(tid("rail-toggle")).click()
            page.locator(tid("view-switch-split")).click()
            for testid in ("copy-header", "checks-panel"):
                el = page.locator(tid(testid))
                if not el.is_visible():
                    problems.append(f"{scheme}/{width}: {testid} not visible")
                    continue
                ratio = h.element_contrast(el)
                if ratio < 4.5:
                    problems.append(f"{scheme}/{width}: {testid} contrast {ratio:.2f} < 4.5")
            if width == 1440:
                page.locator(tid("delete-project")).click()
                dialog = page.locator(tid("delete-dialog"))
                ratio = h.element_contrast(dialog)
                if ratio < 4.5:
                    problems.append(f"{scheme}: delete-dialog contrast {ratio:.2f} < 4.5")
                dialog.locator(tid("delete-cancel")).click()
    page.set_viewport_size({"width": 1440, "height": 900})
    catalog = _catalog(studio)
    repos = _truth(studio).org_repos(h.STARTER_ORG)
    assert h.kpi_value(catalog, "internal_repos") == len(repos), "KPI internal_repos != starters"
    _expect()(page.locator(tid("kpi-internal-repos"))).to_contain_text(str(len(repos)))
    assert not problems, "\n".join(problems)


# =========================================================================== b-degraded

DEGRADED = {  # stopped service -> (readiness area that must leave ready, disabled testid)
    "ide": ("ide", "split-ide-unavailable-reason"),
    "evaluator": ("evaluation", "checks-unavailable-reason"),
    "forgejo": ("forge", "save-unavailable-reason"),
}


@b_degraded
def test_b21_one_service_down_only_its_actions_disabled(studio, logged_in):
    svc = studio.cfg.stopped_service
    assert svc in DEGRADED, f"STUDIO_STOPPED_SERVICE must be one of {sorted(DEGRADED)}: {svc!r}"
    area, reason_id = DEGRADED[svc]
    a, r = studio.state["b_copy_a"], studio.state["b_r4"]
    body = _api(studio, "GET", "readiness").json()
    assert body[area]["state"] != "ready" and body[area].get("repair"), body[area]
    others = {"ide", "evaluation", "forge", "preview", "rehearsal"} - {area}
    if svc in ("ide", "forgejo"):
        others.discard("authoring")
    for other in others:
        assert body[other]["state"] == "ready", f"{svc} down made {other} {body[other]}"
    page = _open(studio, "view-switch-split")
    _select_project(page, a)
    _expect()(page.locator(tid(f"readiness-{area}"))).not_to_have_attribute("data-state", "ready")
    reason = page.locator(tid(reason_id))
    _expect()(reason).to_be_visible()
    assert reason.inner_text().strip(), f"{reason_id} must name a repair"
    # Everything else keeps working.
    preview = _api(studio, "GET", f"projects/{a}/revisions/{r}/preview").json()["preview_url"]
    assert h.http_call(preview).status == 200, "preview must keep working"
    _expect()(page.locator(tid("copy-header"))).to_have_attribute("data-project-id", a)
    if svc == "ide":
        _expect()(page.locator(tid("ide-frame"))).to_have_count(0)
        _expect()(page.locator(tid("check-run-presentation-heading"))).to_be_enabled()
        _expect()(page.locator(tid("save-revision"))).to_be_enabled()
    elif svc == "evaluator":
        _expect()(page.locator(tid("check-run-presentation-heading"))).to_be_disabled()
        assert studio.api.control("GET", f"checks?project_id={a}&revision={r}").status == 503
        _expect()(page.locator(tid("ide-frame"))).to_be_visible()
    else:
        _expect()(page.locator(tid("save-revision"))).to_be_disabled()
        catalog = _catalog(studio)
        assert h.kpi_value(catalog, "internal_repos") is None, "KPI must be null without Forgejo"
        page.locator(tid("view-switch-catalog")).click()
        card = page.locator(tid(f"catalog-card-{h.STARTER_ID}"))
        _expect()(card.locator(tid("card-extend"))).to_be_disabled()
        assert card.locator(tid("card-disabled-reason")).inner_text().strip()
    _open_rehearsal(page)
    _expect()(page.locator(tid("run-button"))).to_be_enabled()


# =========================================================================== b-final

EGRESS_SERVICES = ("forgejo", "projects", "ide", "preview", "evaluator")


@b_final
def test_b22_isolation_tokens_logs_and_forgejo_authority(studio):
    probes = h.load_json(studio.cfg, "probes-b.json")
    checks = h.load_json(studio.cfg, "host-checks-b.json")
    problems = []
    for svc in EGRESS_SERVICES:
        res = probes.get("egress", {}).get(svc) or {}
        if not res.get("egress_blocked"):
            problems.append(f"{svc} egress not blocked: {res}")
        if not res.get("no_mail_listener"):
            problems.append(f"{svc} has a mail listener: {res.get('mail')}")
    for target in probes.get("ide_reach", {}).get("targets", []) or [{"missing": True}]:
        if target.get("reached") is not False:
            problems.append(f"ide reached {target}")
    bindings = probes.get("published_ports", {})
    want = [f"127.0.0.1:{p}" for p in h.INGRESS_PORTS]
    if sorted(bindings.get("ingress", [])) != want:
        problems.append(f"ingress bindings must be exactly {want}: {bindings}")
    if sorted(bindings) != ["ingress"]:
        problems.append(f"only ingress may publish ports: {sorted(bindings)}")
    urls = []
    for path in sorted(studio.cfg.results_dir.glob("browser-requests-b-*.json")):
        urls += json.loads(path.read_text(encoding="utf-8")).get("urls", [])
    if not urls:
        problems.append("no slice-B browser requests recorded")
    bad = h.ingress_violations(urls)
    if bad:
        problems.append(f"browser left 127.0.0.1:8787-8790: {bad[:5]}")
    logs = checks.get("logs") or {}
    if not logs.get("secrets_known"):
        problems.append(f"log scan had no secrets to look for: {logs}")
    if logs.get("secrets_in_logs"):
        problems.append(f"secrets in compose logs: {logs['secrets_in_logs']}")
    if logs.get("evaluator_spawn_markers"):
        problems.append(f"evaluator log shows Hermes/fake: {logs['evaluator_spawn_markers']}")
    names = studio.state.get("b_cookie_names") or {}
    if not names:
        problems.append("cookie names were not recorded in b-main")
    mounts = checks.get("mounts") or {}
    if not mounts.get("ok"):
        problems.append(f"volume/token mounts differ from data-model: {mounts.get('problems')}")
    for case in checks.get("token_scope") or [{"missing": True}]:
        if case.get("status") != case.get("expect"):
            problems.append(f"token scope: {case}")
    forge = checks.get("forge_authority") or {}
    if forge.get("admin_files") or forge.get("projects_token_is_admin") is not False:
        problems.append(f"Forgejo site-admin authority still present: {forge}")
    ide = checks.get("ide_flags") or {}
    if not (ide.get("disable_proxy") and not ide.get("workspace_trust_disabled")):
        problems.append(f"code-server flags: {ide}")
    deleted = checks.get("deleted_worktree") or {}
    if deleted.get("present") is not False:
        problems.append(f"deleted copy's work tree still present: {deleted}")
    assert not problems, "\n".join(problems)


@b_final
def test_b24_sc201_remeasured_with_b_stack(studio):
    summary = h.load_json(studio.cfg, "slice-a-summary.json")
    assert summary.get("stack") == "b", "SC-201 must be re-measured on the slice-B stack " \
        "(run_acceptance.py --slice all)"
    assert summary.get("main_rc") == 0, f"slice-A main phase failed on the B stack: {summary}"
    elapsed = summary.get("elapsed_s")
    assert isinstance(elapsed, (int, float)) and elapsed <= h.TIMER_LIMIT_S, (
        f"SC-201 on the B stack: {elapsed!r} s (limit {h.TIMER_LIMIT_S})")

