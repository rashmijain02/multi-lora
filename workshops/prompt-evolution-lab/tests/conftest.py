# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
from __future__ import annotations

import json
import socket
import ssl
from pathlib import Path

import pytest

from replyops.registry import Workspace

LAB = Path(__file__).resolve().parents[1]
DEMO = "ro-demo-owner"
OTHER = "ro-other-owner"
OWNER = "owner@mailbox.replyops.test"
PROVENANCE = {
    "license": "MIT", "derivation": "original_fixture", "author": "ReplyOps test suite",
    "generator": "hand-written", "created": "2026-12-05",
}
CSV_MAPPING = {
    "format": "csv",
    "fields": {"message_id": "Message-ID", "in_reply_to": "In-Reply-To", "from": "From",
               "to": "To", "cc": "Cc", "sent_at": "Date", "subject": "Subject",
               "body": "Body"},
}
JSONL_MAPPING = {
    "format": "jsonl",
    "fields": {"message_id": "id", "thread_id": "thread", "from": "sender.address",
               "to": "recipients", "sent_at": "sent", "subject": "subject", "body": "text"},
}


class NetworkAttempt(AssertionError):
    pass


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Every test runs with outbound networking disabled; attempts are recorded and fail."""
    attempts: list[str] = []

    def deny(name):
        def _deny(*args, **kwargs):
            attempts.append(name)
            raise NetworkAttempt(f"network call attempted: {name}")
        return _deny

    monkeypatch.setattr(socket.socket, "connect", deny("connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", deny("connect_ex"))
    monkeypatch.setattr(socket.socket, "sendto", deny("sendto"))
    monkeypatch.setattr(socket, "create_connection", deny("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", deny("getaddrinfo"))
    monkeypatch.setattr(socket, "gethostbyname", deny("gethostbyname"))
    monkeypatch.setattr(socket, "gethostbyname_ex", deny("gethostbyname_ex"))
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", deny("ssl_wrap_socket"))
    yield attempts
    assert attempts == [], f"network calls attempted: {attempts}"


@pytest.fixture(autouse=True)
def fixed_family_secret(monkeypatch):
    """Pin the per-account family secret (normally random, created once per registry) so a
    test's split handles, generator seeds and converted candidates are identical on every run
    and every fresh runtime home. ``test_conversion`` covers the stored secret itself."""
    monkeypatch.setattr("replyops.conversion.account_secret",
                        lambda ws, account_id: bytes(range(32)))


@pytest.fixture
def config(tmp_path, monkeypatch) -> Path:
    """Accounts from the lab config plus a second account; alice, bob and dave operate the
    demo (dave is the independent approver for sealed-test conversions)."""
    directory = tmp_path / "config"
    directory.mkdir()
    accounts = json.loads((LAB / "config" / "accounts.json").read_text(encoding="utf-8"))
    accounts["accounts"][OTHER] = {
        "enabled": True, "hermes_profile": "ro-other",
        "owned_addresses": ["other@mailbox.replyops.test"],
        "tools": ["pd_ro_dataset_status", "pd_ro_job_status"],
    }
    (directory / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    (directory / "operators.json").write_text(json.dumps({"operators": {
        "alice": [DEMO, OTHER], "bob": [DEMO], "carol": [OTHER], "dave": [DEMO], "mallory": [],
    }}), encoding="utf-8")
    # Explicit test seam (there is no environment override for the authorization config).
    monkeypatch.setattr("replyops.paths.DEFAULT_CONFIG", directory)
    return directory


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "home"
    monkeypatch.setenv("REPLYOPS_HOME", str(path))
    return path


@pytest.fixture
def ws(home, config):
    workspace = Workspace.open(home, config)
    yield workspace
    workspace.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    from hermes_plugin.store import open_store

    path = tmp_path / "state.db"
    monkeypatch.setenv("PERSONADESK_STATE_DB", str(path))
    s = open_store(path)
    yield s
    s.conn.close()


def csv_bytes(rows: list[dict[str, str]]) -> bytes:
    import csv
    import io

    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=["Message-ID", "In-Reply-To", "From", "To", "Cc",
                                             "Date", "Subject", "Body"])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in writer.fieldnames})
    return out.getvalue().encode("utf-8")


def thread_rows(body: str = "Could you confirm the delivery window for order SYN-1001?",
                sender: str = "dana.lee@client.replyops.test") -> list[dict[str, str]]:
    return [
        {"Message-ID": "<m1@mailbox.replyops.test>", "From": f"Dana Lee <{sender}>",
         "To": OWNER, "Date": "2026-11-02T09:15:00+00:00", "Subject": "Delivery window",
         "Body": body},
        {"Message-ID": "<m2@mailbox.replyops.test>", "In-Reply-To": "<m1@mailbox.replyops.test>",
         "From": OWNER, "To": sender, "Date": "2026-11-02T10:00:00+00:00",
         "Subject": "Re: Delivery window", "Body": "Checking with the warehouse now."},
        {"Message-ID": "<m3@mailbox.replyops.test>", "In-Reply-To": "<m2@mailbox.replyops.test>",
         "From": sender, "To": OWNER, "Date": "2026-11-03T08:30:00+00:00",
         "Subject": "Re: Delivery window", "Body": "Any update?\nThanks, Dana"},
    ]


THREAD_ROOT = "<m1@mailbox.replyops.test>"


def import_csv(ws, rows=None, *, principal="alice", account=DEMO, **kwargs):
    from replyops.mapping import FieldMapping
    from replyops.service import import_file

    data = csv_bytes(rows if rows is not None else thread_rows())
    return data, import_file(ws, principal=principal, account_id=account, data=data,
                             mapping=FieldMapping.from_dict(CSV_MAPPING), **kwargs)


def declared_synthetic(ws, rows=None, *, provenance=None):
    """Import and declare synthetic as alice; returns the pending dataset receipt."""
    from replyops.records import sha256_bytes

    data = csv_bytes(rows if rows is not None else thread_rows())
    _, receipt = import_csv(ws, rows, declare="synthetic", confirm_digest=sha256_bytes(data),
                            provenance=PROVENANCE if provenance is None else provenance)
    return receipt


def approved_dataset(ws, rows=None):
    from replyops.service import approve_import

    pending = declared_synthetic(ws, rows)
    return approve_import(ws, principal="bob", account_id=DEMO,
                          import_id=pending["dataset_id"],
                          confirm_digest=pending["records_digest"])


FUTURE_BODY = "The courier confirmed Thursday afternoon; hidden-future-answer."
TARGET = "<m3@mailbox.replyops.test>"
FUTURE = "<m4@mailbox.replyops.test>"


def rows_with_future_reply() -> list[dict[str, str]]:
    """Phase 2 thread: m1 in, m2 out, m3 in (target), m4 out (the later, hidden answer)."""
    return [*thread_rows(), {
        "Message-ID": FUTURE, "In-Reply-To": TARGET, "From": OWNER,
        "To": "dana.lee@client.replyops.test", "Date": "2026-11-03T12:00:00+00:00",
        "Subject": "Re: Delivery window", "Body": FUTURE_BODY}]
