"""Registry, starter revision, readiness and catalog derivation (T-A11, T-A20, T-A21)."""

from __future__ import annotations

import json
from pathlib import Path

import catalog
import pytest
import registry
from studio_testlib import REPO_ROOT, copy_workshop, write_inventory


def test_registry_has_only_priya_review_runnable() -> None:
    reg = registry.load_registry(inventory_path=None)
    runnable = [e for e in reg.exercises.values() if e.runnable]
    # Slice C adds the live-only safety exercise; priya-review stays the only rehearsal one.
    assert [e.exercise_id for e in runnable] == ["priya-review", "priya-safety-live"]
    assert [e.exercise_id for e in runnable if "rehearsal" in e.modes] == ["priya-review"]
    ex = reg.exercises["priya-review"]
    assert (ex.workshop_id, ex.fixture_id, ex.profile, ex.task, ex.kind) == (
        "040-personal-agent-multilora", "priya-001", "pd-priya", "draft_reply", "live-demo")
    assert ex.modes == ("rehearsal", "live")
    safety = reg.exercises["priya-safety-live"]
    assert (safety.fixture_id, safety.profile, safety.task, safety.modes) == (
        "priya-003", "pd-priya", "draft_reply", ("live",))


def test_starter_revision_comes_only_from_inventory(tmp_path: Path) -> None:
    reg = registry.load_registry(inventory_path=tmp_path / "missing.json")
    assert reg.exercises["priya-review"].starter_revision is None
    assert reg.release_id is None and reg.inventory_error == "release_inventory_missing"

    workshop = copy_workshop(tmp_path / "w")
    inv = tmp_path / "inventory.json"
    revision = write_inventory(inv, workshop, release_id="rel-abc")
    reg = registry.load_registry(inventory_path=inv)
    assert reg.exercises["priya-review"].starter_revision == revision
    assert reg.release_id == "rel-abc" and reg.inventory_error is None


@pytest.mark.parametrize("content", ["{not json", json.dumps({"schema": 1}),
                                     json.dumps({"schema": 1, "release_id": "bad id!",
                                                 "exercises": {}})])
def test_malformed_inventory_is_reported_not_faked(tmp_path: Path, content: str) -> None:
    inv = tmp_path / "inventory.json"
    inv.write_text(content, encoding="utf-8")
    reg = registry.load_registry(inventory_path=inv)
    assert reg.exercises["priya-review"].starter_revision is None
    assert reg.inventory_error == "release_inventory_invalid"


def test_inventory_path_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("STUDIO_RELEASE_INVENTORY", str(tmp_path / "x.json"))
    assert registry.default_inventory_path() == tmp_path / "x.json"


def test_starter_revision_is_deterministic_and_content_bound(tmp_path: Path) -> None:
    ex = registry.load_registry(inventory_path=None).exercises["priya-review"]
    a = copy_workshop(tmp_path / "a")
    b = copy_workshop(tmp_path / "b")
    rev_a = registry.compute_starter_revision(a, ex)
    assert rev_a == registry.compute_starter_revision(a, ex)
    assert rev_a == registry.compute_starter_revision(b, ex)  # location-independent
    assert rev_a.startswith("sha256:") and len(rev_a) == 71

    # operators.json and unrelated files are not starter inputs
    (b / "config" / "operators.json").write_text("{}", encoding="utf-8")
    (b / "notes.txt").write_text("x", encoding="utf-8")
    assert registry.compute_starter_revision(b, ex) == rev_a

    # any byte of a starter input changes it; so does adding a file under a listed folder
    policy = b / "policies" / "priya-raman-support" / "support-escalation.md"
    policy.write_bytes(policy.read_bytes() + b"\n")
    rev_b = registry.compute_starter_revision(b, ex)
    assert rev_b != rev_a
    (b / "profiles" / "pd-priya" / "extra.md").write_text("x", encoding="utf-8")
    assert registry.compute_starter_revision(b, ex) not in (rev_a, rev_b)


def test_starter_manifest_lists_sorted_relative_paths(tmp_path: Path) -> None:
    ex = registry.load_registry(inventory_path=None).exercises["priya-review"]
    w = copy_workshop(tmp_path / "w")
    manifest = registry.starter_manifest(w, ex)
    paths = [line.split("  ", 1)[1] for line in manifest.splitlines()]
    assert paths == sorted(paths)
    assert "fixtures/priya-raman-support/priya-001.json" in paths
    assert "config/persona_permissions.json" in paths
    assert "scripts/fake_hermes.py" in paths
    assert "profiles/pd-priya/SOUL.md" in paths
    assert any(p.startswith("policies/") for p in paths)
    assert not any(p.startswith("fixtures/priya-raman-support/priya-002") for p in paths)
    assert all(not Path(p).is_absolute() and "\\" not in p for p in paths)


def test_missing_starter_input_raises(tmp_path: Path) -> None:
    ex = registry.load_registry(inventory_path=None).exercises["priya-review"]
    w = copy_workshop(tmp_path / "w")
    (w / "scripts" / "fake_hermes.py").unlink()
    with pytest.raises(FileNotFoundError):
        registry.compute_starter_revision(w, ex)


# ---- readiness and catalog ------------------------------------------------------------------

def _ready_inputs(tmp_path: Path):
    workshop = copy_workshop(tmp_path / "w")
    inv = tmp_path / "inventory.json"
    write_inventory(inv, workshop, release_id="rel-cat")
    reg = registry.load_registry(inventory_path=inv)
    return reg


def _db(tmp_path: Path) -> Path:
    import sqlite3

    db = tmp_path / "pd" / "pd-priya.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE jobs (job_id TEXT)")
    conn.commit()
    conn.close()
    return db


RUNNER_OK = {"reachable": True, "ready": True, "code": "ok", "busy": False}


def test_readiness_ready_only_with_db_and_runner(tmp_path: Path) -> None:
    reg = _ready_inputs(tmp_path)
    db = _db(tmp_path)
    ready = catalog.build_readiness(reg, db, RUNNER_OK)
    assert ready["release_id"] == "rel-cat"
    assert ready["rehearsal"]["state"] == "ready"
    for area in ("authoring", "evaluation", "live", "telemetry", "quota"):
        assert ready[area]["state"] == "disabled"
        assert ready[area]["code"] and ready[area]["repair"]
        assert "value" not in ready[area]  # unknown telemetry is never shown as zero

    down = catalog.build_readiness(reg, db, {"reachable": False, "code": "runner_unavailable"})
    assert down["rehearsal"]["state"] == "error"
    assert down["rehearsal"]["code"] == "runner_unavailable"

    no_db = catalog.build_readiness(reg, tmp_path / "absent.db", RUNNER_OK)
    assert no_db["rehearsal"]["state"] == "error"
    assert no_db["rehearsal"]["code"] == "personadesk_state_unavailable"
    assert not (tmp_path / "absent.db").exists()  # the probe never creates the database

    no_inv = catalog.build_readiness(registry.load_registry(inventory_path=tmp_path / "nope"),
                                     db, RUNNER_OK)
    assert no_inv["rehearsal"]["state"] == "disabled"
    assert no_inv["rehearsal"]["code"] == "release_inventory_missing"
    assert no_inv["release_id"] is None

    not_ready = catalog.build_readiness(reg, db, {"reachable": True, "ready": False,
                                                  "code": "starter_changed"})
    assert not_ready["rehearsal"]["state"] == "error"
    assert not_ready["rehearsal"]["code"] == "starter_changed"


def test_catalog_joins_hub_registry_and_readiness(tmp_path: Path) -> None:
    import subprocess
    import sys

    # Independent count: the Hub's own --check output, one "ok" line per valid manifest.
    out = subprocess.run([sys.executable, "ux-workspace/hub/hub_sidecar.py", "--check"],
                         cwd=REPO_ROOT, capture_output=True, text=True, check=False).stdout
    hub_ids = [line.split()[2] for line in out.splitlines() if line.startswith("ok")]
    hub_workshops = [w for w in catalog.hub_workshops(REPO_ROOT) if w["id"] in hub_ids]
    assert len(hub_workshops) == len(hub_ids)

    reg = _ready_inputs(tmp_path)
    readiness = catalog.build_readiness(reg, _db(tmp_path), RUNNER_OK)
    cat = catalog.build_catalog(REPO_ROOT, reg, readiness)

    assert cat["kpis"]["published"]["value"] == len(hub_workshops)
    assert cat["kpis"]["internal_repos"] == {"value": None, "reason": "not configured"}
    launchable = [e for e in cat["entries"] if e["launchable"]]
    assert [e["exercise_id"] for e in launchable] == ["priya-review"]
    assert cat["kpis"]["live_runnable"]["value"] == 1

    live = launchable[0]
    assert live["kind"] == "live-demo" and live["mode"] == "rehearsal"
    assert live["workshop_id"] == "040-personal-agent-multilora"
    assert live["starter_revision"] == reg.exercises["priya-review"].starter_revision
    assert live["disabled_reason"] is None

    hub_status = {w["id"]: w["status"] for w in hub_workshops}
    for entry in cat["entries"]:
        assert entry["maturity"] == hub_status[entry["workshop_id"]]
        assert entry["kind"] in ("live-demo", "starter", "workshop")
        if not entry["launchable"]:
            assert entry["disabled_reason"]
    workshops_without_exercise = set(hub_status) - {"040-personal-agent-multilora"}
    assert {e["workshop_id"] for e in cat["entries"] if e["kind"] == "workshop"} \
        == workshops_without_exercise

    filters = {f["id"]: f["count"] for f in cat["filters"]}
    assert filters["all"] == len(cat["entries"])
    assert filters["live-demo"] == sum(e["kind"] == "live-demo" for e in cat["entries"])
    assert filters["starter"] == 0
    assert filters["planned"] == sum(e["maturity"] == "planned" for e in cat["entries"])


def test_catalog_not_launchable_when_rehearsal_not_ready(tmp_path: Path) -> None:
    reg = _ready_inputs(tmp_path)
    readiness = catalog.build_readiness(reg, _db(tmp_path), {"reachable": False,
                                                             "code": "runner_unavailable"})
    cat = catalog.build_catalog(REPO_ROOT, reg, readiness)
    assert cat["kpis"]["live_runnable"]["value"] == 0
    live = next(e for e in cat["entries"] if e.get("exercise_id") == "priya-review")
    assert not live["launchable"] and live["disabled_reason"]
