"""Outlook rule export and import (Microsoft Graph ``messageRule`` JSON).

The file is ``{"value": [messageRule, ...]}``, the shape Graph returns for
``GET /me/mailFolders/inbox/messageRules``. ``fromAddresses`` is exact; ``senderContains``,
``subjectContains``, ``bodyContains``, ``bodyOrSubjectContains``, and ``headerContains`` are
substring tests. ``moveToFolder`` holds the folder display name; Graph needs the folder id, so
replace it when creating the rules (live import is unverified).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from . import Clause, HeaderTest, WordTest

PREFIX = "vrl:"
_SCOPE_KEY = {"subject": "subjectContains", "body": "bodyContains",
              "text": "bodyOrSubjectContains"}


def _addresses(values: Sequence[str]) -> list[dict]:
    return [{"emailAddress": {"address": a}} for a in values]


def _header_values(tests: Sequence[HeaderTest]) -> list[str]:
    values: list[str] = []
    for test in tests:
        for value in test.values:
            spelled = value if test.name is None else (
                f"{test.name}: {value}" if value else f"{test.name}:")
            if spelled not in values:
                values.append(spelled)
    return values


def render(clauses: Sequence[Clause], *, owner: str, version: int) -> str:
    rules: list[dict[str, Any]] = []
    for sequence, clause in enumerate(clauses, start=1):
        if clause.anchored and not clause.has_anchor():
            continue
        conditions: dict[str, Any] = {}
        if clause.senders:
            conditions["fromAddresses"] = _addresses(clause.senders)
        if clause.sender_contains:
            conditions["senderContains"] = list(clause.sender_contains)
        for test in clause.words:
            conditions[_SCOPE_KEY[test.scope]] = list(test.terms)
        if clause.header_require:
            conditions["headerContains"] = _header_values(clause.header_require)
        exceptions: dict[str, Any] = {}
        if clause.exclude_senders:
            exceptions["fromAddresses"] = _addresses(clause.exclude_senders)
        for test in clause.exclude_words:
            key = _SCOPE_KEY[test.scope]
            exceptions[key] = sorted(set(exceptions.get(key, [])) | set(test.terms))
        if clause.exclude_headers:
            exceptions["headerContains"] = _header_values(clause.exclude_headers)
        rule: dict[str, Any] = {
            "displayName": f"{PREFIX}{clause.rule_id}:{clause.route}:{sequence}",
            "sequence": sequence,
            "isEnabled": True,
            "conditions": conditions,
            "actions": {"moveToFolder": clause.folder, "stopProcessingRules": True},
        }
        if exceptions:
            rule["exceptions"] = exceptions
        rules.append(rule)
    document = {"@vrl.note": f"verified-reply-lab {owner} rules v{version}; moveToFolder holds "
                             "the folder display name, replace it with the folder id for Graph.",
                "value": rules}
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _address_list(raw: Any) -> list[str]:
    out = []
    for item in raw or []:
        address = (item.get("emailAddress") or {}).get("address") if isinstance(item, dict) \
            else item
        if isinstance(address, str) and address:
            out.append(address.lower())
    return out


def _strings(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ValueError("Outlook rule string predicates must be lists of strings.")
    return list(raw)


def _header_tests(values: list[str]) -> list[HeaderTest]:
    return [HeaderTest(None, (value,)) for value in values]


def parse(text: str) -> list[Clause]:
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Not an Outlook messageRule JSON file: {exc}") from None
    rules = document.get("value") if isinstance(document, dict) else document
    if not isinstance(rules, list):
        raise ValueError("An Outlook rules file must be a list or an object with 'value'.")
    clauses: list[Clause] = []
    ordered = sorted(enumerate(rules, start=1),
                     key=lambda item: (item[1].get("sequence", item[0])
                                       if isinstance(item[1], dict) else item[0]))
    for index, rule in ordered:
        if not isinstance(rule, dict) or rule.get("isEnabled") is False:
            continue
        actions = rule.get("actions") or {}
        folder = actions.get("moveToFolder") or actions.get("copyToFolder")
        if not isinstance(folder, str) or not folder:
            continue
        name = str(rule.get("displayName") or "")
        rule_id, route = f"import-outlook-{index}", "summary"
        if name.startswith(PREFIX):
            parts = name[len(PREFIX):].split(":")
            if len(parts) >= 2:
                rule_id, route = parts[0], parts[1]
        conditions = rule.get("conditions") or {}
        exceptions = rule.get("exceptions") or {}
        clause = Clause(rule_id=rule_id, route=route, folder=folder)
        clause.senders = _address_list(conditions.get("fromAddresses"))
        clause.sender_contains = [v.lower() for v in _strings(conditions.get("senderContains"))]
        clause.anchored = clause.has_anchor()
        for scope, key in _SCOPE_KEY.items():
            terms = _strings(conditions.get(key))
            if terms:
                clause.words.append(WordTest(scope, tuple(terms)))
            excluded = _strings(exceptions.get(key))
            if excluded:
                clause.exclude_words.append(WordTest(scope, tuple(excluded)))
        required = _strings(conditions.get("headerContains"))
        if required:
            clause.header_require.append(HeaderTest(None, tuple(required)))
        clause.exclude_senders = _address_list(exceptions.get("fromAddresses"))
        clause.exclude_headers = _header_tests(_strings(exceptions.get("headerContains")))
        clauses.append(clause)
    return clauses
