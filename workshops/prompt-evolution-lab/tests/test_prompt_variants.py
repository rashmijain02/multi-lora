# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Programs and prompt variants as API resources: CRUD with immutable revisions, validation
like the shipped files, the prompts scope, and drafting runs with a variant."""

from __future__ import annotations

import pytest
from test_api import batch, call, real_dataset, start  # noqa: F401 - fixture re-export

from replyops import prompts, triage_reply

TRIAGE_SKILL = "replyops-triage-reply/SKILL.md"
WRITE_SKILL = "replyops-write-reply/SKILL.md"
ALL = ("read", "draft", "prompts")


def with_marker(program: str, relative: str, marker: str) -> str:
    """The shipped file with one extra instruction line after its frontmatter."""
    text = prompts.shipped_files(program)[relative]
    head, sep, body = text.partition("\n---\n")
    return f"{head}{sep}{marker}\n{body}"


@pytest.fixture
def variants_server(home, tmp_path, real_dataset):  # noqa: F811
    recorder = triage_reply.FakeTriageLM()

    def lm_factory(program, name):
        if program == "triage_reply":
            return recorder
        from replyops.runner import resolve_lm

        return resolve_lm(program, name)

    srv, manager = start(home, tmp_path, scopes=ALL, lm_factory=lm_factory)
    yield srv, manager, real_dataset, recorder
    srv.shutdown()
    srv.server_close()


def create(srv, name, files=None, program="triage_reply", **extra):
    body = {"name": name, "description": "test variant", **extra}
    if files is not None:
        body["files"] = files
    return call(srv, f"/v1/programs/{program}/variants", "POST", body)


def test_programs_describe_their_shipped_prompt_files(variants_server):
    srv = variants_server[0]
    status, body = call(srv, "/v1/programs")
    assert status == 200
    listed = {p["name"]: p for p in body["programs"]}
    assert set(listed) == {"plan_write", "triage_reply"}
    triage = listed["triage_reply"]
    assert [s["file"] for s in triage["skills"]] == [f"prompts/{TRIAGE_SKILL}"]
    assert "body" not in triage["skills"][0]  # lists carry metadata, not prompt text
    assert triage["prompt_digest"] == prompts.program_prompt_digest("triage_reply")
    detail = call(srv, "/v1/programs/plan_write")[1]["program"]
    assert {s["component"] for s in detail["skills"]} == {"plan", "write"}
    assert all(s["body"] for s in detail["skills"]) and detail["references"]
    assert call(srv, "/v1/programs/nope")[0] == 404


def test_variant_lifecycle_keeps_every_revision(variants_server):
    srv = variants_server[0]
    marked = with_marker("triage_reply", TRIAGE_SKILL, "Variant marker one.")
    status, body = create(srv, "strict-high", {TRIAGE_SKILL: marked})
    assert status == 201
    created = body["variant"]
    assert created["revision"] == 1 and created["changed_files"] == [TRIAGE_SKILL]
    assert [v["name"] for v in call(srv, "/v1/programs/triage_reply/variants")[1][
        "variants"]] == ["strict-high"]
    got = call(srv, "/v1/programs/triage_reply/variants/strict-high")[1]["variant"]
    assert got["files"][TRIAGE_SKILL] == marked
    assert got["prompts"]["prompt_digest"] != prompts.program_prompt_digest("triage_reply")

    path = "/v1/programs/triage_reply/variants/strict-high"
    second = with_marker("triage_reply", TRIAGE_SKILL, "Variant marker two.")
    stale = call(srv, path, "PUT", {"base_revision": 0, "files": {TRIAGE_SKILL: second}})
    assert stale[0] == 409 and stale[1]["error"] == "VARIANT_STALE_REVISION"
    assert call(srv, path, "PUT", {"base_revision": 1, "files": {TRIAGE_SKILL: marked}})[1][
        "error"] == "VARIANT_UNCHANGED"
    status, body = call(srv, path, "PUT", {"base_revision": 1, "files": {TRIAGE_SKILL: second}})
    assert status == 200 and body["variant"]["revision"] == 2
    first = call(srv, path + "/revisions/1")[1]["variant"]
    assert first["files"][TRIAGE_SKILL] == marked and first["shown_revision"] == 1
    assert [h["revision"] for h in first["history"]] == [1, 2]

    assert call(srv, path, "DELETE")[0] == 200
    assert call(srv, path)[1]["error"] == "VARIANT_DELETED"
    assert call(srv, path + "/revisions/2")[0] == 200  # kept for the drafts that used it
    assert call(srv, "/v1/programs/triage_reply/variants")[1]["variants"] == []
    assert create(srv, "strict-high")[1]["error"] == "VARIANT_EXISTS"  # names are not reused


@pytest.mark.parametrize(("name", "files", "status", "code"), [
    ("baseline", None, 400, "VARIANT_INVALID_NAME"),
    ("Bad_Name", None, 400, "VARIANT_INVALID_NAME"),
    ("v1", {"references/reply-policy.md": "x"}, 400, "VARIANT_UNKNOWN_FILE"),
    ("v1", {TRIAGE_SKILL: "no frontmatter"}, 422, "PROMPT_CONFIG_INVALID"),
])
def test_invalid_variants_are_refused_with_a_rule(variants_server, name, files, status, code):
    got = create(variants_server[0], name, files)
    assert got[0] == status and got[1]["error"] == code and got[1]["detail"]


def test_a_template_without_its_placeholders_is_refused(variants_server):
    text = prompts.shipped_files("triage_reply")[TRIAGE_SKILL].replace("{{EMAIL}}", "")
    status, body = create(variants_server[0], "no-email", {TRIAGE_SKILL: text})
    assert status == 422 and "{{EMAIL}}" in body["detail"]


def test_writes_need_the_prompts_scope(home, tmp_path, real_dataset):  # noqa: F811
    srv, _ = start(home, tmp_path, scopes=("read", "draft"))
    try:
        assert create(srv, "v1") == (403, {"error": "SCOPE_NOT_ENABLED"})
        assert call(srv, "/v1/programs/triage_reply/variants/v1", "PUT", {})[0] == 405
        assert call(srv, "/v1/programs")[0] == 200  # reading stays in the read scope
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_orphan_revision_file_does_not_freeze_the_variant(variants_server, home):
    srv = variants_server[0]
    create(srv, "orphaned")
    folder = next(home.resolve().glob("prompt-variants/*/triage_reply/orphaned"))
    (folder / "rev-0002.json").write_text("{}", encoding="utf-8")  # an interrupted write
    text = with_marker("triage_reply", TRIAGE_SKILL, "After an orphan.")
    status, body = call(srv, "/v1/programs/triage_reply/variants/orphaned", "PUT",
                        {"base_revision": 1, "files": {TRIAGE_SKILL: text}})
    assert status == 200 and body["variant"]["revision"] == 2
    got = call(srv, "/v1/programs/triage_reply/variants/orphaned")[1]["variant"]
    assert got["files"][TRIAGE_SKILL] == text  # digest-checked: the orphan was replaced


def test_concurrent_saves_from_one_revision_keep_exactly_one(variants_server):
    import threading

    srv = variants_server[0]
    create(srv, "racy")
    results = []

    def save(marker):
        text = with_marker("triage_reply", TRIAGE_SKILL, marker)
        results.append(call(srv, "/v1/programs/triage_reply/variants/racy", "PUT",
                            {"base_revision": 1, "files": {TRIAGE_SKILL: text}})[0])

    threads = [threading.Thread(target=save, args=(f"Edit {n}.",)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert sorted(results) == [200, 409]
    assert call(srv, "/v1/programs/triage_reply/variants/racy")[1]["variant"]["revision"] == 2


def test_writes_are_audited_without_content(variants_server, ws):
    srv = variants_server[0]
    create(srv, "audited")
    create(srv, "baseline")
    actions = [(r["action"], r["subject"], r["outcome"]) for r in ws.conn.execute(
        "SELECT action, subject, outcome FROM audit WHERE action LIKE 'prompt_variant_%'")]
    assert ("prompt_variant_create", "triage_reply/audited@1", "created") in actions


def test_a_run_with_a_variant_drafts_new_jobs_with_its_prompt(variants_server, tmp_path):
    from hermes_plugin.store import open_store

    srv, manager, dataset_id, recorder = variants_server
    base = manager.wait(call(srv, "/v1/runs", "POST", batch(dataset_id))[1]["run"]["run_id"])
    assert not any("Variant marker" in p for p in recorder.prompts)
    create(srv, "marked", {TRIAGE_SKILL: with_marker("triage_reply", TRIAGE_SKILL,
                                                     "Variant marker run.")})
    run = manager.wait(call(srv, "/v1/runs", "POST", batch(dataset_id, variant="marked"))[1][
        "run"]["run_id"])
    assert run["status"] == "completed" and run["variant"] == "marked"
    assert run["counts"]["new_jobs"] == 2  # never the baseline's drafts
    assert {i["job_id"] for i in run["items"]}.isdisjoint({i["job_id"] for i in base["items"]})
    assert all("Variant marker run." in p for p in recorder.prompts[-2:])
    store = open_store(tmp_path / "state.db")
    try:
        writer = store.latest_draft(run["items"][0]["job_id"])["writer"]
    finally:
        store.conn.close()
    assert writer["prompt_variant"]["name"] == "marked"
    assert writer["prompt_variant"]["revision"] == 1
    evaluation = call(srv, "/v1/triage")[1]["triage"]
    assert {(m["lm"], m["variant"]) for m in evaluation["by_model"]} == {
        ("fake", "baseline"), ("fake", "marked@1")}
    jobs = {j["job_id"]: j for j in call(srv, "/v1/jobs")[1]["jobs"]}
    assert jobs[run["items"][0]["job_id"]]["prompt_variant"] == "marked@1"
    options = call(srv, "/v1/runs/options")[1]
    assert [v["name"] for v in options["variants"]["triage_reply"]] == ["marked"]


def test_unknown_or_deleted_variants_cannot_run(variants_server):
    srv, _, dataset_id, _ = variants_server
    assert call(srv, "/v1/runs", "POST", batch(dataset_id, variant="ghost"))[1][
        "error"] == "VARIANT_NOT_FOUND"
    create(srv, "gone")
    call(srv, "/v1/programs/triage_reply/variants/gone", "DELETE")
    assert call(srv, "/v1/runs", "POST", batch(dataset_id, variant="gone"))[1][
        "error"] == "VARIANT_DELETED"


def test_a_plan_write_variant_runs_its_own_write_skill(variants_server):
    pytest.importorskip("dspy")
    srv, manager, dataset_id, _ = variants_server
    marked = with_marker("plan_write", WRITE_SKILL, "Keep replies under 120 words.")
    assert create(srv, "short", {WRITE_SKILL: marked}, program="plan_write")[0] == 201
    request = batch(dataset_id, program="plan_write", variant="short", limit=1)
    run = manager.wait(call(srv, "/v1/runs", "POST", request)[1]["run"]["run_id"])
    assert run["status"] == "completed" and run["counts"]["drafted"] == 1


def test_cli_creates_a_variant_from_prompt_files(home, tmp_path, ws, real_dataset):  # noqa: F811
    import argparse
    import json

    from replyops import cli

    out: list[str] = []

    def store():
        from hermes_plugin.store import open_store

        return open_store(tmp_path / "state.db")

    cc = cli.CommandContext(profile="ro-demo", principal="alice",
                            workspace_factory=lambda verify_config=True: ws,
                            store_factory=store, out=out.append, home=home)
    parser = argparse.ArgumentParser()
    cli.setup_parser(parser)
    skill = tmp_path / "SKILL.md"
    skill.write_text(with_marker("triage_reply", TRIAGE_SKILL, "From the CLI."), encoding="utf-8")
    args = ["api", "variants.create", "triage_reply", "--json", json.dumps({"name": "cli-made"}),
            "--prompt-file", f"{TRIAGE_SKILL}={skill}"]
    assert cli.dispatch(cc, parser.parse_args(args)) == 0
    created = json.loads(out[-1])
    assert created["status"] == 201 and created["variant"]["changed_files"] == [TRIAGE_SKILL]
