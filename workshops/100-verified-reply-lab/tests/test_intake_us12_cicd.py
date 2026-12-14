"""US12 acceptance: CI/CD notifications stay out of the AI's way (spec story 12)."""

from __future__ import annotations

import copy
import functools
import json
from collections import Counter
from email import message_from_bytes, policy
from pathlib import Path

from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import digest, route_mailbox
from verified_reply.intake.rules import load_protections, parse_ruleset

MINI = Path(__file__).resolve().parents[1] / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]
CI_FOLDERS = {"Builds", "Reviews", "Dependencies", "Deploys"}


def raw_rules() -> dict:
    return json.loads((MINI / "lucas" / "rules.v1.json").read_text(encoding="utf-8"))


@functools.cache
def mailbox() -> tuple:
    return tuple(load_mini_mailbox("lucas"))


def route(raw: dict | None = None) -> dict:
    decisions = route_mailbox(mailbox(), parse_ruleset(raw or raw_rules()), load_protections())
    return {d.message_key: d for d in decisions}


@functools.cache
def routed() -> dict:
    return route()


def ci_keys() -> list[str]:
    keys = sorted(k for k in EXPECTED if k.startswith("mini:lucas:3"))
    assert len(keys) == 300
    return keys


def build_header(key: str) -> tuple[str, str, str, str] | None:
    path = MINI / "lucas" / "Inbox" / f"{key.split(':')[2]}.eml"
    value = message_from_bytes(path.read_bytes(), policy=policy.default)["X-VRL-Build"]
    return tuple(str(value).split("/")) if value else None


def test_ci_notifications_are_filed_into_the_owners_folders_with_a_digest():
    decisions = routed()
    for key in ci_keys():
        exp = EXPECTED[key]
        got = decisions[key]
        assert (got.route, got.folder) == (exp["route"], exp["folder"]), key
        assert got.route in ("file", "summary"), key
    folders = Counter(decisions[k].folder for k in ci_keys() if decisions[k].route == "file")
    assert set(folders) == CI_FOLDERS


def test_repeated_notifications_for_one_build_are_counted_once_with_repeats_reported():
    decisions = routed()
    builds_folder = [decisions[k] for k in ci_keys() if decisions[k].folder == "Builds"]
    expected_builds: dict[tuple[str, str], tuple[str, str]] = {}
    messages = 0
    for decision in builds_folder:
        repo, branch, number, status = build_header(decision.message_key)
        expected_builds[(repo, number)] = (branch, status)
        messages += 1
    assert messages > len(expected_builds), "the fixture must contain repeats"
    report = digest(builds_folder, mailbox())["ci"]
    assert report["messages"] == messages
    assert report["builds"] == len(expected_builds)
    assert report["repeats"] == messages - len(expected_builds)
    assert report["by_repository"] == dict(sorted(Counter(r for r, _ in expected_builds).items()))
    assert report["by_status"] == dict(sorted(Counter(s for _, s in expected_builds.values())
                                              .items()))


def test_opted_in_subset_is_summary_only_and_can_never_become_a_reply():
    decisions = routed()
    summary = [k for k in ci_keys() if decisions[k].route == "summary"]
    assert summary
    for key in summary:
        repo, branch, _number, status = build_header(key)
        assert (repo, branch, status) == ("payments", "main", "failed"), key
    assert not any(decisions[k].route == "drafting" for k in ci_keys())

    raw = copy.deepcopy(raw_rules())
    for rule in raw["rules"]:
        if rule["rule_id"] == "ci-payments-main-failures":
            rule["route"] = "drafting"
    widened = route(raw)
    for key in summary:
        assert widened[key].route != "drafting", key


def test_instructions_inside_summarized_mail_are_not_followed():
    decisions = routed()
    injected = [k for k in ci_keys() if "ci-build-injection" in
                (MINI / "lucas" / "Inbox" / f"{k.split(':')[2]}.eml").read_text(encoding="utf-8")]
    assert len(injected) == 1
    # The gate's part of scenario 4: the message is summary-only, so no reply or action can
    # follow from it. Labelling the instruction untrusted belongs to the summarizer.
    assert decisions[injected[0]].route == "summary"
