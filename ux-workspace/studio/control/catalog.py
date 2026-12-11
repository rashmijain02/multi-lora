"""Studio catalog and readiness (contracts §1, §20): Hub manifests ⨝ curated registry ⨝ readiness.

Both views are pure reads. Readiness opens the PersonaDesk state database **read-only** (the
review container mounts it read-only) and uses the runner probe the control sidecar made; it
never creates a file, a job, a run, a copy or a check. Counts come from data: ``published`` is
every valid Hub manifest, ``live_runnable`` is the launchable entries, ``internal_repos`` is the
number of repositories in the Forgejo org ``starters`` as the projects service reports it, and
``null`` with a reason whenever that is not known.

Slice-B areas (contracts §20) come from one probe per upstream, made with a short timeout:

    forge       projects ``GET /v1/status`` (its view of Forgejo, the starter head, the seed)
    evaluation  evaluator ``GET /v1/status`` (Vally installed, grader hashes, npm)
    ide         ``GET <ide probe URL>`` (code-server ``/healthz``) -> HTTP 200
    preview     ``GET <preview probe URL>`` -> any non-5xx answer carrying the preview sandbox CSP
    authoring   ``ready`` (manual) only when forge (hence projects) and ide are ready

Projects and evaluator are called with this caller's own inbound token for that callee
(contracts §9); the IDE and preview probes carry no token. An upstream whose URL is not
configured is ``disabled`` ("not part of this release slice", the slice-A stack); a configured
upstream that does not answer, or answers not ready, is ``error`` with a sanitized code and a
repair. No URL, token or path ever appears in a readiness or catalog response.

Probe configuration (``probe_upstreams``): an object with ``projects_url``,
``projects_token_file``, ``evaluator_url``, ``evaluator_token_file`` and optionally
``ide_probe_url``/``preview_probe_url`` (the control sidecar's ``SidecarConfig``), or, when no
object is given, the same names from the environment: ``STUDIO_PROJECTS_URL``,
``STUDIO_PROJECTS_TOKEN_FILE``, ``STUDIO_EVALUATOR_URL``, ``STUDIO_EVALUATOR_TOKEN_FILE``,
``STUDIO_IDE_PROBE_URL`` (e.g. ``http://ingress:8789/healthz``) and ``STUDIO_PREVIEW_PROBE_URL``
(e.g. ``http://ingress:8790/``).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

from registry import REGISTRY_PATH, Registry

HUB_SIDECAR = Path(__file__).resolve().parents[2] / "hub" / "hub_sidecar.py"
REHEARSAL_EXERCISE = "priya-review"
SERVICE_TOKEN_HEADER = "X-Studio-Service-Token"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
STARTER_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PROBE_TIMEOUT = 3.0  # all probes run in parallel, well inside WebUI's 10 s proxy timeout
PROBE_MAX_BYTES = 16 * 1024
PREVIEW_CSP_MARK = "sandbox allow-scripts"
UPSTREAMS = ("projects", "evaluator", "ide", "preview")

SLICE_DISABLED = "not part of this release slice"
NOT_CONFIGURED = "not configured"
REPAIR = {
    "ok": None,
    "release_inventory_missing": "Run the Studio preparation step "
                                 "(ux-workspace/studio/scripts/prepare.py) while online.",
    "release_inventory_invalid": "Re-run the Studio preparation step; the release inventory "
                                 "could not be read.",
    "starter_revision_missing": "Re-run the Studio preparation step; the release has no starter "
                                "revision for this exercise.",
    "personadesk_state_unavailable": "Start the runner so it creates the PersonaDesk state, and "
                                     "check that the review container mounts it read-only.",
    "runner_unavailable": "Start the runner service, then reload.",
    "runner_auth_failed": "Restart the stack so both services read the same service token.",
    "starter_changed": "The packaged starter files differ from the release inventory; rebuild "
                       "the release.",
    "personadesk_unavailable": "The runner image is missing the PersonaDesk command; rebuild it.",
}
# Slice B (contracts §20). Repairs name a learner action, never a URL, token or path.
B_REPAIR = {
    "projects_unavailable": "Start the projects service (docker compose start projects), then "
                            "use Check again.",
    "projects_auth_failed": "Restart the stack so the Studio and the projects service share "
                            "their service credentials.",
    "forge_unavailable": "Start Forgejo (docker compose start forgejo), then use Check again.",
    "starter_changed": "The review-panel starter in Forgejo no longer matches the recorded "
                       "starter commit; rebuild the release.",
    "starter_mismatch": "The packaged review-panel starter differs from the seeded one; rebuild "
                        "the release.",
    "starter_not_seeded": "The projects service has not seeded the review-panel starter yet; "
                          "restart it with Forgejo running.",
    "ide_unavailable": "Start the browser IDE (docker compose start ide), then use Check again.",
    "preview_unavailable": "Start the preview service (docker compose start preview), then use "
                           "Check again.",
    "evaluator_unavailable": "Start the evaluator (docker compose start evaluator), then use "
                             "Check again.",
    "evaluator_auth_failed": "Restart the stack so the Studio and the evaluator share their "
                             "service credentials.",
    "vally_not_installed": "The evaluator image has no Vally install; re-run the Studio "
                           "preparation step and rebuild it.",
    "grader_hash_mismatch": "Hash-locked grader files changed; restore them from the release. "
                            "No check runs until they match.",
    "npm_missing": "The evaluator image has no npm; rebuild it.",
}
GENERIC_REPAIR = "The service reported it is not ready; restart the stack, then use Check again."


@cache
def _hub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("studio_hub_sidecar", HUB_SIDECAR)
    if spec is None or spec.loader is None:
        raise FileNotFoundError("Hub sidecar not found")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def hub_workshops(repo_root: Path) -> list[dict[str, Any]]:
    """Valid Hub manifests, sorted as the Hub sorts them (same loader and validation)."""
    return _hub().load_registry(repo_root).workshops


def load_starters(registry_path: Path = REGISTRY_PATH) -> list[dict[str, Any]]:
    """Curated starters (``registry.json`` ``starters``); an invalid entry is dropped."""
    try:
        raw = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for item in raw.get("starters", []) if isinstance(raw, dict) else []:
        if not isinstance(item, dict) or item.get("kind") != "starter" \
                or not STARTER_ID_RE.match(str(item.get("starter_id", ""))):
            continue
        out.append({
            "starter_id": item["starter_id"], "title": str(item.get("title") or ""),
            "summary": str(item.get("summary") or ""),
            "maturity": str(item.get("maturity") or "built"),
            "capabilities": [str(c) for c in item.get("capabilities", [])
                             if isinstance(c, str)],
        })
    return out


def probe_personadesk_db(path: Path | None) -> str:
    """``ok`` if the PersonaDesk state opens read-only and has its jobs table."""
    if path is None or not path.is_file():
        return "personadesk_state_unavailable"
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()
    except (sqlite3.Error, OSError):
        return "personadesk_state_unavailable"
    return "ok"


# ---- upstream probes ---------------------------------------------------------------------------

def _probe(configured: bool, reachable: bool = False, ready: bool = False,
           code: str = "unavailable", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"configured": configured, "reachable": reachable, "ready": ready, "code": code,
            "payload": payload or {}}


def _parse_url(url: object) -> tuple[str, int, str] | None:
    if not isinstance(url, str) or not url:
        return None
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or parts.username or parts.password:
        return None
    try:
        port = parts.port or 80
    except ValueError:
        return None
    path = parts.path or "/"
    return parts.hostname, port, path + (f"?{parts.query}" if parts.query else "")


def _get(target: tuple[str, int, str], headers: dict[str, str]
         ) -> tuple[int, dict[str, str], bytes] | None:
    host, port, path = target
    conn = http.client.HTTPConnection(host, port, timeout=PROBE_TIMEOUT)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read(PROBE_MAX_BYTES + 1)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def probe_service(url: object, token_file: object) -> dict[str, Any]:
    """``GET /v1/status`` of a Studio service with this caller's inbound token for it."""
    base = _parse_url(url)
    if base is None:
        return _probe(False, code="not_configured")
    try:
        token = Path(str(token_file)).read_text(encoding="utf-8").strip() if token_file else ""
    except OSError:
        token = ""
    if not TOKEN_RE.match(token):
        return _probe(True, code="token_unavailable")
    result = _get((base[0], base[1], "/v1/status"), {SERVICE_TOKEN_HEADER: token})
    if result is None:
        return _probe(True, code="unavailable")
    status, _headers, body = result
    if status in (401, 403):
        return _probe(True, reachable=True, code="auth_failed")
    try:
        payload = json.loads(body) if len(body) <= PROBE_MAX_BYTES else None
    except ValueError:
        payload = None
    if status != 200 or not isinstance(payload, dict):
        return _probe(True, code="unavailable")
    code = str(payload.get("code") or "unavailable")
    return _probe(True, reachable=True, ready=payload.get("ready") is True, code=code,
                  payload=payload)


def probe_web(url: object, require_csp: str | None = None) -> dict[str, Any]:
    """A token-free reachability probe of a browser-facing service (IDE, preview)."""
    target = _parse_url(url)
    if target is None:
        return _probe(False, code="not_configured")
    result = _get(target, {})
    if result is None:
        return _probe(True, code="unavailable")
    status, headers, _body = result
    if require_csp is not None:
        ok = status < 500 and require_csp in headers.get("content-security-policy", "")
    else:
        ok = status == 200
    return _probe(True, reachable=ok, ready=ok, code="ok" if ok else "unavailable")


def probe_upstreams(config: object | None = None,
                    env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Probe every slice-B upstream in parallel (see the module docstring for the settings)."""
    env = dict(os.environ) if env is None else env

    def setting(attr: str, var: str) -> object:
        if config is not None and hasattr(config, attr):
            return getattr(config, attr)
        return env.get(var) or None

    jobs = {
        "projects": lambda: probe_service(setting("projects_url", "STUDIO_PROJECTS_URL"),
                                          setting("projects_token_file",
                                                  "STUDIO_PROJECTS_TOKEN_FILE")),
        "evaluator": lambda: probe_service(setting("evaluator_url", "STUDIO_EVALUATOR_URL"),
                                           setting("evaluator_token_file",
                                                   "STUDIO_EVALUATOR_TOKEN_FILE")),
        "ide": lambda: probe_web(setting("ide_probe_url", "STUDIO_IDE_PROBE_URL")),
        "preview": lambda: probe_web(setting("preview_probe_url", "STUDIO_PREVIEW_PROBE_URL"),
                                     require_csp=PREVIEW_CSP_MARK),
    }
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        return {name: future.result() for name, future in futures.items()}


# ---- readiness ---------------------------------------------------------------------------------

def _area(state: str, code: str, repair: str | None) -> dict[str, Any]:
    return {"state": state, "code": code, "repair": repair}


def _service_area(name: str, probe: dict[str, Any]) -> dict[str, Any]:
    """Area for a Studio service whose own ``/v1/status`` decides readiness."""
    if not probe.get("configured"):
        return _area("disabled", f"{name}_not_configured", SLICE_DISABLED)
    if probe.get("code") == "auth_failed":
        return _area("error", f"{name}_auth_failed", B_REPAIR[f"{name}_auth_failed"])
    if not probe.get("reachable"):
        return _area("error", f"{name}_unavailable", B_REPAIR[f"{name}_unavailable"])
    if probe.get("ready"):
        return _area("ready", "ok", None)
    code = str(probe.get("code") or f"{name}_unavailable")
    code = code if re.fullmatch(r"[a-z0-9_]{1,64}", code) else f"{name}_not_ready"
    return _area("error", code, B_REPAIR.get(code, GENERIC_REPAIR))


def _forge_area(probe: dict[str, Any]) -> dict[str, Any]:
    if not probe.get("configured") or probe.get("code") == "auth_failed" \
            or not probe.get("reachable"):
        return _service_area("projects", probe)
    payload = probe.get("payload") or {}
    forge = payload.get("forge") if isinstance(payload.get("forge"), dict) else {}
    if forge.get("reachable") is not True:
        area = _area("error", "forge_unavailable", B_REPAIR["forge_unavailable"])
    else:
        area = _service_area("projects", probe)
        count = forge.get("starters_repo_count")
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            area["starters_repo_count"] = count
    commit = payload.get("starter_commit")
    if isinstance(commit, str) and SHA_RE.match(commit):
        area["starter_commit"] = commit
    return area


def _web_area(name: str, probe: dict[str, Any]) -> dict[str, Any]:
    if not probe.get("configured"):
        return _area("disabled", f"{name}_not_configured", SLICE_DISABLED)
    if not probe.get("ready"):
        return _area("error", f"{name}_unavailable", B_REPAIR[f"{name}_unavailable"])
    return _area("ready", "ok", None)


def _authoring_area(forge: dict[str, Any], ide: dict[str, Any]) -> dict[str, Any]:
    if forge["state"] == "ready" and ide["state"] == "ready":
        area = _area("ready", "manual", None)
        area["detail"] = ("Manual authoring: edit your copy in the browser IDE, then save a "
                          "revision. Live agents are not configured.")
        return area
    if forge["state"] == "disabled" and ide["state"] == "disabled":
        return _area("disabled", "not_in_slice", SLICE_DISABLED)
    blocker = forge if forge["state"] != "ready" else ide
    return _area("disabled", blocker["code"], blocker["repair"])


def build_readiness(reg: Registry, personadesk_db: Path | None, runner: dict[str, Any],
                    upstreams: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Readiness per area. ``runner`` is the sidecar's probe of the runner's ``/v1/status``;
    ``upstreams`` the slice-B probes (``probe_upstreams``; probed from the environment if
    omitted)."""
    exercise = reg.exercises.get(REHEARSAL_EXERCISE)
    if reg.inventory_error:
        rehearsal = _area("disabled", reg.inventory_error, REPAIR[reg.inventory_error])
    elif exercise is None or not exercise.starter_revision:
        rehearsal = _area("disabled", "starter_revision_missing",
                          REPAIR["starter_revision_missing"])
    elif not runner.get("reachable") or not runner.get("ready"):
        code = runner.get("code") or "runner_unavailable"
        rehearsal = _area("error", code, REPAIR.get(code, REPAIR["runner_unavailable"]))
    elif (db_code := probe_personadesk_db(personadesk_db)) != "ok":
        rehearsal = _area("error", db_code, REPAIR[db_code])
    else:
        rehearsal = _area("ready", "ok", None)

    ups = probe_upstreams() if upstreams is None else upstreams
    none = _probe(False, code="not_configured")
    forge = _forge_area(ups.get("projects", none))
    ide = _web_area("ide", ups.get("ide", none))
    return {
        "release_id": reg.release_id,
        "rehearsal": rehearsal,
        "authoring": _authoring_area(forge, ide),
        "forge": forge,
        "ide": ide,
        "preview": _web_area("preview", ups.get("preview", none)),
        "evaluation": _service_area("evaluator", ups.get("evaluator", none)),
        "live": _area("disabled", "not_configured", NOT_CONFIGURED),
        "telemetry": _area("disabled", "not_configured", NOT_CONFIGURED),
        "quota": _area("disabled", "not_configured", NOT_CONFIGURED),
    }


# ---- catalog -----------------------------------------------------------------------------------

def _workshop_entry(w: dict[str, Any]) -> dict[str, Any]:
    reason = ("Planned workshop: nothing to run yet." if w["status"] == "planned"
              else "No curated run in this release; open the workshop in the Hub.")
    return {
        "exercise_id": None, "workshop_id": w["id"], "title": w["title"],
        "summary": w["summary"], "label": w["label"], "maturity": w["status"],
        "kind": "workshop", "capabilities": ["docs"], "launchable": False,
        "disabled_reason": reason, "mode": None, "starter_revision": None,
    }


def _starter_entry(starter: dict[str, Any], forge: dict[str, Any]) -> dict[str, Any]:
    extendable = forge.get("state") == "ready"
    return {
        "exercise_id": None, "starter_id": starter["starter_id"], "workshop_id": None,
        "title": starter["title"], "summary": starter["summary"], "label": "Studio starter",
        "maturity": starter["maturity"], "kind": "starter",
        "capabilities": starter["capabilities"], "launchable": False,
        "extendable": extendable,
        "disabled_reason": None if extendable else (
            forge.get("repair") or "Copies are unavailable until Forgejo and the projects "
                                   "service are ready."),
        "mode": None, "starter_revision": None,
        "starter_commit": forge.get("starter_commit"),
    }


def _internal_repos(forge: dict[str, Any]) -> dict[str, Any]:
    count = forge.get("starters_repo_count")
    if isinstance(count, int):
        return {"value": count}
    if forge.get("state") == "disabled":
        return {"value": None, "reason": NOT_CONFIGURED}
    return {"value": None, "reason": "unknown: Forgejo or the projects service is unavailable"}


def build_catalog(repo_root: Path, reg: Registry, readiness: dict[str, Any],
                  registry_path: Path = REGISTRY_PATH) -> dict[str, Any]:
    workshops = hub_workshops(repo_root)
    by_id = {w["id"]: w for w in workshops}
    exercises_by_workshop: dict[str, list] = {}
    for ex in reg.exercises.values():
        if ex.workshop_id in by_id:
            exercises_by_workshop.setdefault(ex.workshop_id, []).append(ex)

    rehearsal = readiness["rehearsal"]
    forge = readiness.get("forge") or _area("disabled", "projects_not_configured",
                                            SLICE_DISABLED)
    entries: list[dict[str, Any]] = []
    for w in workshops:
        exercises = exercises_by_workshop.get(w["id"])
        if not exercises:
            entries.append(_workshop_entry(w))
            continue
        for ex in exercises:
            launchable = (ex.kind == "live-demo" and ex.runnable and bool(ex.starter_revision)
                          and rehearsal["state"] == "ready")
            if launchable:
                reason = None
            elif ex.kind != "live-demo" or not ex.runnable:
                reason = "Not runnable in this release."
            else:
                reason = rehearsal["repair"] or "Rehearsal is not ready."
            entries.append({
                "exercise_id": ex.exercise_id, "workshop_id": w["id"], "title": ex.title,
                "summary": ex.summary, "label": w["label"], "maturity": w["status"],
                "kind": ex.kind if ex.runnable or ex.kind == "starter" else "workshop",
                "capabilities": list(ex.capabilities), "launchable": launchable,
                "disabled_reason": reason, "mode": "rehearsal" if ex.kind == "live-demo" else None,
                "starter_revision": ex.starter_revision,
            })
    # Starters exist only on a stack that has the projects service (slice B and later).
    if forge.get("code") != "projects_not_configured":
        entries.extend(_starter_entry(s, forge) for s in load_starters(registry_path))

    def count(pred) -> int:
        return sum(1 for e in entries if pred(e))

    return {
        "release_id": reg.release_id,
        "kpis": {
            "published": {"value": len(workshops)},
            "live_runnable": {"value": count(lambda e: e["launchable"])},
            "internal_repos": _internal_repos(forge),
        },
        "filters": [
            {"id": "all", "label": "All", "count": len(entries)},
            {"id": "live-demo", "label": "Live Demos",
             "count": count(lambda e: e["kind"] == "live-demo")},
            {"id": "starter", "label": "Starter", "count": count(lambda e: e["kind"] == "starter")},
            {"id": "planned", "label": "Planned",
             "count": count(lambda e: e["maturity"] == "planned")},
        ],
        "entries": entries,
    }
