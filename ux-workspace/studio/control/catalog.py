"""Studio catalog and readiness (contract §1): Hub manifests ⨝ curated registry ⨝ readiness.

Both views are pure reads. Readiness opens the PersonaDesk state database **read-only** (the
review container mounts it read-only) and uses the runner probe the control sidecar made; it
never creates a file, a job or a run. Counts come from data: ``published`` is every valid Hub
manifest, ``live_runnable`` is the launchable entries, ``internal_repos`` is unknown and says so.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from contextlib import closing
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from registry import Registry

HUB_SIDECAR = Path(__file__).resolve().parents[2] / "hub" / "hub_sidecar.py"
REHEARSAL_EXERCISE = "priya-review"

SLICE_DISABLED = "not part of this release slice"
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


def _area(state: str, code: str, repair: str | None) -> dict[str, Any]:
    return {"state": state, "code": code, "repair": repair}


def build_readiness(reg: Registry, personadesk_db: Path | None,
                    runner: dict[str, Any]) -> dict[str, Any]:
    """Readiness per area. ``runner`` is the sidecar's probe of the runner's ``/v1/status``."""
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
    return {
        "release_id": reg.release_id,
        "rehearsal": rehearsal,
        "authoring": _area("disabled", "not_in_slice", SLICE_DISABLED),
        "evaluation": _area("disabled", "not_in_slice", SLICE_DISABLED),
        "live": _area("disabled", "not_in_slice", SLICE_DISABLED),
        "telemetry": _area("disabled", "not_configured", "not configured"),
        "quota": _area("disabled", "not_configured", "not configured"),
    }


def _workshop_entry(w: dict[str, Any]) -> dict[str, Any]:
    reason = ("Planned workshop: nothing to run yet." if w["status"] == "planned"
              else "No curated run in this release; open the workshop in the Hub.")
    return {
        "exercise_id": None, "workshop_id": w["id"], "title": w["title"],
        "summary": w["summary"], "label": w["label"], "maturity": w["status"],
        "kind": "workshop", "capabilities": ["docs"], "launchable": False,
        "disabled_reason": reason, "mode": None, "starter_revision": None,
    }


def build_catalog(repo_root: Path, reg: Registry, readiness: dict[str, Any]) -> dict[str, Any]:
    workshops = hub_workshops(repo_root)
    by_id = {w["id"]: w for w in workshops}
    exercises_by_workshop: dict[str, list] = {}
    for ex in reg.exercises.values():
        if ex.workshop_id in by_id:
            exercises_by_workshop.setdefault(ex.workshop_id, []).append(ex)

    rehearsal = readiness["rehearsal"]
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

    def count(pred) -> int:
        return sum(1 for e in entries if pred(e))

    return {
        "release_id": reg.release_id,
        "kpis": {
            "published": {"value": len(workshops)},
            "live_runnable": {"value": count(lambda e: e["launchable"])},
            "internal_repos": {"value": None, "reason": "not configured"},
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
