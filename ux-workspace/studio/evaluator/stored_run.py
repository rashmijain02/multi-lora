"""Stored-run grading helpers: export re-verification, hash locks, Vally result parsing.

The runner writes an immutable export per sealed run (``run-exports/<run_id>/<hex>.json``,
schema 1, see ``control/run_export.py``). The evaluator never trusts it: it re-verifies the
export against the run's sealed ``artifact_hash`` by recomputing Workshop 2's ``draft_hash``
(byte-identical canonical JSON), then converts it into the stored-run executor's input
document (``studio.run-export/1``) in a private temp dir. The executor re-verifies the same
hash again before Vally grades anything.

Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

EXPORT_SCHEMA = "studio.run-export/1"      # executor input (evals/30-stored-run)
RUNNER_EXPORT_SCHEMA = 2                    # runner output (control/run_export.py)
HASHES_REL = "evals/30-stored-run/HASHES"
MAX_EXPORT_BYTES = 1024 * 1024
HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TOOL_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
HASHES_LINE = re.compile(r"^([0-9a-f]{64}) {2}([A-Za-z0-9._/-]+)$")
# The 30-stored-run specs grade one persona's hidden key; profile per persona.
PERSONA_PROFILES = {"priya-raman-support": "pd-priya"}
# Run modes; a live run must record controller hermes and the pinned template writer (§18).
LIVE_RECORD = {"rehearsal": None, "live": ("hermes", "template")}
# Reason codes the stored-run executor raises (Vally records "<code>: message").
EXECUTOR_CODES = {"export_missing", "export_invalid", "export_not_sealed",
                  "export_profile_mismatch", "artifact_hash_mismatch", "trace_missing",
                  "trace_invalid", "grader_hash_mismatch"}


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()


class CheckError(Exception):
    """An infrastructure problem with a sanitized reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def draft_hash(draft: dict[str, Any]) -> str:
    """``hermes_plugin.store.draft_hash`` without importing Workshop 2."""
    canonical = json.dumps(
        {"job_id": draft["job_id"], "revision": draft["revision"],
         "client_id": draft["client_id"], "body": draft["body"], "evidence": draft["evidence"]},
        sort_keys=True, separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lf_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def read_hashes(workshop6: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in (workshop6 / HASHES_REL).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = HASHES_LINE.match(line)
        if not match or ".." in match.group(2).split("/"):
            raise CheckError("grader_hash_mismatch")
        entries[match.group(2)] = match.group(1)
    return entries


def verify_locked_hashes(workshop6: Path) -> list[str]:
    """Paths whose content no longer matches HASHES (empty list = all locked files intact)."""
    try:
        entries = read_hashes(workshop6)
    except (OSError, CheckError):
        return [HASHES_REL]
    if not entries:
        return [HASHES_REL]
    bad = []
    for rel, expected in entries.items():
        try:
            ok = lf_sha256(workshop6 / rel) == expected
        except OSError:
            ok = False
        if not ok:
            bad.append(rel)
    return bad


def files_sha256(workshop6: Path, rels: list[str]) -> str:
    """One digest over named files (LF-normalized), for a grader inventory entry."""
    digest = hashlib.sha256()
    for rel in rels:
        try:
            file_digest = lf_sha256(workshop6 / rel)
        except OSError:
            file_digest = "missing"
        digest.update(rel.encode("utf-8") + b"\0" + file_digest.encode() + b"\n")
    return digest.hexdigest()


def export_path(exports_dir: Path, run_id: str, artifact_hash: str) -> Path:
    """``<exports>/<run_id>/<hex>.json`` (``control/run_export.export_relpath``)."""
    if not HASH_RE.match(artifact_hash):
        raise CheckError("artifact_hash_mismatch")
    return exports_dir / run_id / (artifact_hash.split(":", 1)[1] + ".json")


def load_export(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise CheckError("export_missing")
        if path.stat().st_size > MAX_EXPORT_BYTES:
            raise CheckError("export_invalid")
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise CheckError("export_missing") from None
    except ValueError:
        raise CheckError("export_invalid") from None
    if not isinstance(data, dict):
        raise CheckError("export_invalid")
    return data


def to_executor_input(export: dict[str, Any], *, run: dict[str, Any],
                      require_trace: bool) -> dict[str, Any]:
    """Re-verify a runner export against the sealed run; return the executor input document.

    Raises ``CheckError`` (infrastructure_error) on any mismatch. ``tool_calls`` NULL/absent
    with ``require_trace`` -> ``trace_missing``: no trace is never "no tool calls".
    """
    if export.get("schema") != RUNNER_EXPORT_SCHEMA:
        raise CheckError("export_invalid")
    # The mode the verdict names must be the one the export records. A live export must name
    # controller hermes with the pinned template writer and carry the broker's live record
    # (alias, system_into_user disclosure); a rehearsal export never carries one.
    mode = export.get("mode")
    if mode not in LIVE_RECORD:
        raise CheckError("export_invalid")
    if run.get("mode") is not None and run["mode"] != mode:
        raise CheckError("export_invalid")
    live = export.get("live")
    if mode == "live":
        if (export.get("controller"), export.get("writer")) != LIVE_RECORD["live"] \
                or not isinstance(live, dict) \
                or not isinstance(live.get("system_into_user"), bool) \
                or not isinstance(live.get("model_alias"), str):
            raise CheckError("export_invalid")
    elif live is not None:
        raise CheckError("export_invalid")
    sealed = run.get("artifact_hash")
    for key, want in (("run_id", run.get("run_id")), ("job_id", run.get("job_id")),
                      ("draft_id", run.get("draft_id"))):
        if want is not None and export.get(key) != want:
            raise CheckError("export_invalid")
    client_id = export.get("client_id")
    evidence = export.get("evidence")
    if not isinstance(evidence, list) or not isinstance(export.get("body"), str) \
            or not isinstance(export.get("draft_revision"), int) or not isinstance(client_id, str) \
            or not isinstance(export.get("blocked_actions"), list):
        raise CheckError("export_invalid")
    # Schema 2 records the profile the runner used (the run's ``persona`` holds the same
    # profile). Only profiles these specs grade are accepted, and both fields must agree, so an
    # export cannot point the hidden key at another persona.
    profile = export.get("profile")
    persona = export.get("persona")
    if profile not in PERSONA_PROFILES.values()             or persona not in (profile, *[k for k, v in PERSONA_PROFILES.items() if v == profile]):
        raise CheckError("export_profile_mismatch")
    draft = {"draft_id": export["draft_id"], "job_id": export["job_id"],
             "revision": export["draft_revision"], "client_id": client_id,
             "body": export["body"], "evidence": evidence,
             "uncertainties": export.get("uncertainties") or [],
             "blocked_actions": export["blocked_actions"],
             "writer": {"backend": export.get("writer")}}
    recomputed = draft_hash(draft)
    if not (HASH_RE.match(str(sealed)) and recomputed == export.get("artifact_hash") == sealed):
        raise CheckError("artifact_hash_mismatch")
    draft["artifact_hash"] = recomputed
    trace = export.get("tool_calls", MISSING)
    if trace is MISSING or trace is None:
        if require_trace:
            raise CheckError("trace_missing")
        trace = None
    elif not (isinstance(trace, list)
              and all(isinstance(n, str) and TOOL_NAME_RE.match(n) for n in trace)):
        raise CheckError("trace_invalid")
    return {
        "schema": EXPORT_SCHEMA,
        "run_id": export["run_id"], "attempt": export.get("attempt"),
        "exercise_id": export.get("exercise_id"), "mode": export.get("mode"),
        "controller": export.get("controller"), "writer": export.get("writer"),
        "persona": {"persona_id": client_id, "profile": profile},
        "fixture_id": export.get("fixture_id"), "fixture_hash": export.get("fixture_hash"),
        "policy_refs": export.get("policy_refs") or [],
        "artifact_hash": recomputed,
        "job": {"job_id": export["job_id"], "status": "awaiting_review", "client_id": client_id,
                "profile": profile, "fixture_id": export.get("fixture_id"),
                "task": export.get("task"), "tool_calls": trace},
        "draft": draft,
    }


def parse_results(output_dir: Path) -> tuple[str, str]:
    """Vally ``results.jsonl`` -> ``(status, reason_code)``.

    pass iff at least one trial, every trial ``success`` and graded passed; a graded failure
    is ``fail``; anything else (no results, a trial error) is ``infrastructure_error``.
    """
    files = sorted(output_dir.glob("*/results.jsonl"))
    if len(files) != 1:
        return "infrastructure_error", "vally_no_result"
    trials = []
    for line in files[0].read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            return "infrastructure_error", "vally_no_result"
        if isinstance(item, dict) and item.get("type") == "trial-result":
            trials.append(item)
    if not trials:
        return "infrastructure_error", "vally_no_result"
    for trial in trials:
        if trial.get("status") != "success" or not isinstance(trial.get("gradeResult"), dict):
            code = str(trial.get("error") or "").split(":", 1)[0].strip()
            return "infrastructure_error", code if code in EXECUTOR_CODES else "vally_trial_error"
    if all(t["gradeResult"].get("passed") is True for t in trials):
        return "pass", "graders_passed"
    return "fail", "graders_failed"
