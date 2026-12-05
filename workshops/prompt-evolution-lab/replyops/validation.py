# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Validation for explicitly declared synthetic imports (Phase 1 subset of SYNTHETIC_DATA.md).

A synthetic declaration skips regeneration only. Every record must still pass:

* structure: already enforced by the canonical adapters;
* reserved fictional domains: every address, Message-ID domain, and URL host must be a
  reserved/documentation name (RFC 2606/6761: ``.test``, ``.example``, ``.invalid``,
  ``.localhost``, ``example.com|net|org``) or a documentation IP range;
* identifier/secret patterns: card numbers (Luhn), US SSNs, IBANs (mod 97), non-fictional phone
  numbers, cloud/API keys, private keys, JWTs, password assignments, public IPv4 addresses;
* provenance/license: an operator-supplied manifest with a permitted SPDX license and an
  allowed derivation class.

Findings carry record number, field, and code only, never the matched value. These are
conservative regex heuristics, not anonymization: Presidio/custom recognizers, copying and
human-review gates (SYNTHETIC_DATA.md section 5) arrive in Phase 3.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any

from .records import EmailMessage, digest_json

RESERVED_TLDS = ("test", "example", "invalid", "localhost")
RESERVED_SECOND_LEVEL = ("example.com", "example.net", "example.org")
DOC_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32"))
PERMITTED_LICENSES = ("MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "PSF-2.0")
# Phase 1 drafts only original fictional fixtures or externally generated synthetic data.
# Source-derived synthesis (conversion of real input) is Phase 3.
DERIVATIONS = ("original_fixture", "declared_synthetic")
PROVENANCE_REQUIRED = ("license", "derivation", "author", "generator", "created")
PROVENANCE_ALLOWED = set(PROVENANCE_REQUIRED) | {"notes"}

EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+'-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
URL = re.compile(r"\b(?:https?|ftp)://([^\s/:?#<>\"']+)", re.IGNORECASE)
BARE_HOST = re.compile(r"\bwww\.([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", re.IGNORECASE)
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
SSN = re.compile(r"(?<!\d)(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?!\d)")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
PHONE = re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?\(?(\d{3})\)?[\s.-](\d{3})[\s.-](\d{4})(?![\w-])")
SECRETS = {
    "AWS_ACCESS_KEY": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "PRIVATE_KEY": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "API_KEY": re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}"
        r"|AIza[0-9A-Za-z_-]{35})\b"),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    "PASSWORD_ASSIGNMENT": re.compile(
        r"\b(?:password|passwd|pwd|passcode|api[_ -]?key|secret)\s*[:=]\s*\S{4,}",
        re.IGNORECASE),
}
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


def is_reserved_domain(domain: str) -> bool:
    domain = domain.strip().strip(".").lower()
    if not domain:
        return False
    labels = domain.split(".")
    if labels[-1] in RESERVED_TLDS:
        return True
    return any(domain == d or domain.endswith("." + d) for d in RESERVED_SECOND_LEVEL)


def _host_ok(host: str) -> bool:
    host = host.split("@")[-1].strip("[]").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return is_reserved_domain(host)
    return any(address in net for net in DOC_NETWORKS) or address.is_loopback


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _iban_ok(candidate: str) -> bool:
    compact = candidate.replace(" ", "")
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def scan_text(text: str) -> list[str]:
    """Return reason codes for identifier/secret patterns found in free text."""
    codes: list[str] = []
    for match in EMAIL_IN_TEXT.finditer(text):
        if not is_reserved_domain(match.group(1)):
            codes.append("NON_RESERVED_DOMAIN")
    for pattern in (URL, BARE_HOST):
        for match in pattern.finditer(text):
            if not _host_ok(match.group(1)):
                codes.append("NON_RESERVED_URL")
    for match in CARD.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            codes.append("CARD_NUMBER")
    if SSN.search(text):
        codes.append("NATIONAL_ID")
    for match in IBAN.finditer(text):
        if _iban_ok(match.group(0)):
            codes.append("BANK_ACCOUNT")
    for match in PHONE.finditer(text):
        exchange, line = match.group(2), match.group(3)
        if not (exchange == "555" and line.startswith("01")):  # 555-01xx is fictional
            codes.append("PHONE_NUMBER")
    for code, pattern in SECRETS.items():
        if pattern.search(text):
            codes.append(code)
    for match in IPV4.finditer(text):
        try:
            address = ipaddress.ip_address(match.group(0))
        except ValueError:
            continue
        if address.is_global and not any(address in net for net in DOC_NETWORKS):
            codes.append("PUBLIC_IP")
    return sorted(set(codes))


def validate_provenance(provenance: Any) -> list[str]:
    if not isinstance(provenance, dict):
        return ["PROVENANCE_MISSING"]
    codes = []
    if set(provenance) - PROVENANCE_ALLOWED:
        codes.append("PROVENANCE_UNKNOWN_FIELD")
    for key in PROVENANCE_REQUIRED:
        value = provenance.get(key)
        if not isinstance(value, str) or not value.strip():
            codes.append("PROVENANCE_INCOMPLETE")
            break
    if provenance.get("license") not in PERMITTED_LICENSES:
        codes.append("LICENSE_NOT_PERMITTED")
    if provenance.get("derivation") not in DERIVATIONS:
        codes.append("DERIVATION_NOT_SUPPORTED")
    return codes


@dataclass
class ValidationReport:
    passed: bool
    findings: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        return digest_json({"passed": self.passed, "findings": self.findings,
                            "counts": self.counts})

    def codes(self) -> list[str]:
        return sorted({f["code"] for f in self.findings})


def validate_synthetic(records: list[EmailMessage], provenance: Any) -> ValidationReport:
    findings: list[dict[str, Any]] = [
        {"record": None, "field": "provenance", "code": code}
        for code in validate_provenance(provenance)]
    for record in sorted(records, key=lambda r: r.record_number):
        n = record.record_number

        def flag(field_name: str, code: str, n: int = n) -> None:
            findings.append({"record": n, "field": field_name, "code": code})

        for field_name, values in (("from", (record.from_addr,)), ("to", record.to),
                                   ("cc", record.cc)):
            for address in values:
                if not is_reserved_domain(address.rsplit("@", 1)[-1]):
                    flag(field_name, "NON_RESERVED_DOMAIN")
        for field_name, values in (("message_id", (record.message_id,)),
                                   ("thread_id", (record.thread_id,)),
                                   ("in_reply_to", (record.in_reply_to or "",)),
                                   ("references", record.references)):
            for value in values:
                if "@" in value and not is_reserved_domain(value.strip("<>").rsplit("@", 1)[-1]):
                    flag(field_name, "NON_RESERVED_DOMAIN")
        for field_name, text in (("subject", record.subject), ("body", record.body_text)):
            for code in scan_text(text):
                flag(field_name, code)
    unique = {(f["record"], f["field"], f["code"]) for f in findings}
    findings = [{"record": r, "field": f, "code": c}
                for r, f, c in sorted(unique, key=lambda t: (t[0] or 0, t[1], t[2]))]
    counts = {"records": len(records), "findings": len(findings),
              "threads": len({r.thread_id for r in records})}
    return ValidationReport(passed=not findings, findings=findings, counts=counts)
