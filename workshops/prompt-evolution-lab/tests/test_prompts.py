# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Prompt skills: prompts live in SKILL.md files read through prompts/programs.json, never in
code; the code checks them against its contract, and any prompt edit is a new prompt digest
(and a new draft job)."""

from __future__ import annotations

import shutil

import pytest
from conftest import DEMO, THREAD_ROOT, import_csv

from replyops import drafting, dspy_program, prompts
from replyops.errors import ReplyOpsError


def copy_prompts(tmp_path, monkeypatch):
    """A writable copy of the shipped prompts folder, used instead of the real one."""
    target = tmp_path / "prompts"
    shutil.copytree(prompts.PROMPTS_DIR, target)
    monkeypatch.setattr(prompts, "PROMPTS_DIR", target)
    return target


def code(fn, *args):
    with pytest.raises(ReplyOpsError) as err:
        fn(*args)
    return err.value.code


def test_every_configured_skill_is_a_valid_hermes_skill():
    config = prompts.load_config()
    for program, entry in config["programs"].items():
        for component in entry["skills"]:
            found = prompts.skill(program, component)
            assert found.file.endswith(f"/{found.name}/SKILL.md")
            assert found.frontmatter["license"] == "MIT"
            assert found.frontmatter["platforms"] == ["linux", "macos", "windows"]
            assert found.frontmatter["metadata"]["hermes"]["tags"]
            for section in ("## When to Use", "## Procedure", "## Pitfalls", "## Verification"):
                if component != "template":
                    assert section in found.body, (found.file, section)
        for name in entry["references"]:
            assert prompts.reference(program, name)


def test_frontmatter_parser_handles_the_skill_subset():
    front, body = prompts.parse_frontmatter(
        '---\nname: x\nflag: true\nitems: [a, "b"]\nmeta:\n  inner:\n    k: "q \\"t\\""\n'
        "---\n# Body\n")
    assert front == {"name": "x", "flag": True, "items": ["a", "b"],
                     "meta": {"inner": {"k": 'q "t"'}}}
    assert body == "# Body\n"
    for bad in ("name: x\n---\n", "---\nname x\n---\nb", "---\nname: x\n", "---\n a: 1\n---\nb",
                "---\na: 1\na: 2\n---\nb"):
        assert code(prompts.parse_frontmatter, bad) == "PROMPT_CONFIG_INVALID"


def test_plan_write_prompts_come_from_the_skills_not_code(tmp_path, monkeypatch):
    root = copy_prompts(tmp_path, monkeypatch)
    write = root / "replyops-write-reply" / "SKILL.md"
    base_digest = dspy_program.prompt_digest()
    assert dspy_program.baseline_instructions()["write"].startswith("# Write a Reply")
    write.write_text(write.read_text(encoding="utf-8").replace(
        "# Write a Reply", "# Write a Careful Reply"), encoding="utf-8")
    assert dspy_program.baseline_instructions()["write"].startswith("# Write a Careful Reply")
    assert dspy_program.prompt_digest() != base_digest
    program = dspy_program.build_program()
    assert program.write.signature.instructions.startswith("# Write a Careful Reply")
    desc = program.plan.signature.output_fields["disposition"].json_schema_extra["desc"]
    assert desc.startswith("Only one bare word")
    policy = root / "references" / "reply-policy.md"
    policy.write_text("Edited policy.\n", encoding="utf-8")
    assert dspy_program.policy() == "Edited policy."


def test_a_skill_that_breaks_the_code_contract_is_refused(tmp_path, monkeypatch):
    root = copy_prompts(tmp_path, monkeypatch)
    plan = root / "replyops-plan-reply" / "SKILL.md"
    plan.write_text(plan.read_text(encoding="utf-8").replace("      cautions:", "      risks:"),
                    encoding="utf-8")
    assert code(dspy_program.build_program) == "PROMPT_CONFIG_INVALID"
    plan.write_text("no frontmatter", encoding="utf-8")
    assert code(dspy_program.baseline_instructions) == "PROMPT_CONFIG_INVALID"
    (root / "programs.json").write_text('{"schema": "other"}', encoding="utf-8")
    assert code(prompts.load_config) == "PROMPT_CONFIG_INVALID"


def test_a_prompt_path_cannot_leave_the_prompts_folder(tmp_path, monkeypatch):
    root = copy_prompts(tmp_path, monkeypatch)
    config = (root / "programs.json").read_text(encoding="utf-8")
    (root / "programs.json").write_text(config.replace(
        "references/reply-policy.md", "../outside.md"), encoding="utf-8")
    assert code(prompts.reference, "plan_write", "policy") == "PROMPT_CONFIG_INVALID"


def test_editing_a_prompt_creates_a_new_draft_job(ws, store, tmp_path, monkeypatch):
    root = copy_prompts(tmp_path, monkeypatch)
    _, receipt = import_csv(ws)

    def draft():
        return drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                    dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT)

    first = draft()
    assert draft()["job_id"] == first["job_id"]  # same prompts: the job is reused
    assert store.latest_draft(first["job_id"])["writer"]["prompt_digest"] == \
        dspy_program.prompt_digest()
    (root / "references" / "reply-policy.md").write_text("Edited policy.\n", encoding="utf-8")
    second = draft()
    assert second["created"] and second["job_id"] != first["job_id"]
