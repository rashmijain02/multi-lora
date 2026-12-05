# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Validation for explicitly declared synthetic imports (Phase 1 subset of SYNTHETIC_DATA.md).

A synthetic declaration skips regeneration only. Every record must still pass:

* structure: already enforced by the canonical adapters;
* reserved fictional domains: every address, Message-ID domain, and URL host must be a
  reserved/documentation name (RFC 2606/6761: ``.test``, ``.example``, ``.invalid``,
  ``.localhost``, ``example.com|net|org``) or a documentation IP range;
* identifier/secret patterns: card numbers (Luhn), US SSNs (dashed, or 9 digits after an
  SSN/social security label), IBANs (mod 97, any case), non-fictional NANP and international
  (+CC) phone numbers, cloud/API keys, private keys, JWTs, password assignments, public IPv4
  addresses; obfuscated addresses (``name (at) host (dot) com``), bare ``host.tld/path``
  references, and URL hosts as a browser resolves them (userinfo, port, and ``\\`` handled);
* provenance/license: an operator-supplied manifest with a permitted SPDX license and an
  allowed derivation class.

Findings carry record number, field, and code only, never the matched value. These are
conservative, heuristic regular expressions (:data:`DETECTOR_NOTE`), not anonymization.
Phase 3 adds a copying gate against the account's real imports for declarations
(:func:`replyops.service.declared_report`) and, for converted data, Presidio plus the
leakage gates in :mod:`replyops.conversion`.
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
# Declarations cover original fictional fixtures or externally generated synthetic data.
# Source-derived synthesis is never declared: it is produced by conversion (Phase 3).
DERIVATIONS = ("original_fixture", "declared_synthetic")
PROVENANCE_REQUIRED = ("license", "derivation", "author", "generator", "created")
PROVENANCE_ALLOWED = set(PROVENANCE_REQUIRED) | {"notes"}

DETECTOR_NOTE = ("Identifier and secret detectors are heuristic regular expressions, not "
                 "anonymization; a passing report does not prove the content is synthetic.")
# Every pattern is linear-time on long input: repetition is bounded or anchored by a
# look-behind so a match can start only at the beginning of a token run (no ReDoS).
DOMAIN_CHARS = r"A-Za-z0-9.\-"
MAX_DOMAIN = 253
EMAIL_AT = re.compile(r"(?<=[A-Za-z0-9._%+'-])@([A-Za-z0-9-][A-Za-z0-9.-]{0,252})")
_BRACKET_AT = r"[\(\[\{<]\s{0,3}at\s{0,3}[\)\]\}>]"
_BRACKET_DOT = r"[\(\[\{<]\s{0,3}dot\s{0,3}[\)\]\}>]"
OBFUSCATED_EMAIL = (
    re.compile(rf"(?<=[A-Za-z0-9._%+'-])\s{{0,3}}{_BRACKET_AT}\s{{0,3}}([A-Za-z0-9-]{{1,63}}"
               rf"(?:\s{{0,3}}(?:{_BRACKET_DOT}|\.)\s{{0,3}}[A-Za-z0-9-]{{1,63}}){{1,10}})",
               re.IGNORECASE),
    re.compile(r"(?<=[A-Za-z0-9._%+'-])\s{1,3}AT\s{1,3}([A-Za-z0-9-]{1,63}"
               r"(?:\s{1,3}DOT\s{1,3}[A-Za-z0-9-]{1,63}){1,10})"),
)
OBFUSCATED_DOT = re.compile(rf"\s*(?:{_BRACKET_DOT}|\.|\bDOT\b)\s*", re.IGNORECASE)
# WHATWG URL parsing: for http(s)/ftp, "\" ends the authority like "/", and the host is what
# follows the last "@" (userinfo) with any ":port" removed.
URL = re.compile(r"\b(?:https?|ftp)://([^\s/?#\\<>\"']{0,2048})", re.IGNORECASE)
# The same authority as read by a parser that does not treat "\" as a delimiter. A URL passes
# only when both readings name a reserved host.
URL_LAX = re.compile(r"\b(?:https?|ftp)://([^\s/?#<>\"']{0,2048})", re.IGNORECASE)
BARE_HOST = re.compile(r"\bwww\.([A-Za-z0-9-][A-Za-z0-9.-]{0,252})", re.IGNORECASE)
HOST_WITH_PATH = re.compile(r"(?<![A-Za-z0-9.@/:\\-])([A-Za-z0-9-][A-Za-z0-9.-]{0,252})[/\\]")
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
SSN = re.compile(r"(?<!\d)(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?!\d)")
LABELLED_SSN = re.compile(
    r"\b(?:ssn|social[\s-]{1,3}security)\b[^\d\n]{0,30}(\d{3}[ -]?\d{2}[ -]?\d{4})(?!\d)",
    re.IGNORECASE)
IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?"
                  r"(?![A-Za-z0-9])", re.IGNORECASE)
PHONE = re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?\(?(\d{3})\)?[\s.-](\d{3})[\s.-](\d{4})(?![\w-])")
INTL_PHONE = re.compile(r"(?<![\w+])\+[\d\s().-]{7,30}")
# Fictional ranges: NANP 555-0100..0199, Ofcom drama numbers (London, mobile).
FICTIONAL_INTL = ("1555010", "1555011", "1555012", "1555013", "1555014", "1555015",
                  "1555016", "1555017", "1555018", "1555019", "4420794600", "447700900")
SECRETS = {
    "AWS_ACCESS_KEY": re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])"),
    "PRIVATE_KEY": re.compile(r"-----BEGIN [A-Z ]{0,64}PRIVATE KEY-----"),
    "API_KEY": re.compile(
        r"(?<![A-Za-z0-9_-])(?:sk-[A-Za-z0-9_-]{20}|gh[pousr]_[A-Za-z0-9]{30}"
        r"|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35})"),
    "JWT": re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,4096}\.eyJ[A-Za-z0-9_-]{8,4096}"
                      r"\.[A-Za-z0-9_-]{8}"),
    "PASSWORD_ASSIGNMENT": re.compile(
        r"\b(?:password|passwd|pwd|passcode|api[_ -]?key|secret)\s{0,10}[:=]\s{0,10}\S{4}",
        re.IGNORECASE),
}
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
DOMAIN_CHAR = re.compile(rf"[{DOMAIN_CHARS}]")
FULLWIDTH_DOTS = str.maketrans({"。": ".", "．": ".", "｡": "."})


def is_reserved_domain(domain: str) -> bool:
    domain = domain.strip().translate(FULLWIDTH_DOTS).strip(".").lower()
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


def url_host(authority: str) -> str:
    """The host a browser would contact for this authority (userinfo and port removed)."""
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.split(":", 1)[0]


def _overlong(text: str, end: int) -> bool:
    """A bounded host match that stopped inside a longer host: fail closed."""
    return end < len(text) and DOMAIN_CHAR.match(text, end) is not None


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
    compact = candidate.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def _domain_codes(text: str) -> list[str]:
    codes = []
    for match in EMAIL_AT.finditer(text):
        domain = match.group(1).rstrip(".")
        if "." not in domain:
            continue
        if _overlong(text, match.end()) or not is_reserved_domain(domain):
            codes.append("NON_RESERVED_DOMAIN")
    for pattern in OBFUSCATED_EMAIL:
        for match in pattern.finditer(text):
            domain = OBFUSCATED_DOT.sub(".", match.group(1)).replace(" ", "")
            if not is_reserved_domain(domain):
                codes.append("NON_RESERVED_DOMAIN")
    for match in (*URL.finditer(text), *URL_LAX.finditer(text)):
        authority = match.group(1)
        if len(authority) >= 2048 or "%" in authority or not _host_ok(url_host(authority)):
            codes.append("NON_RESERVED_URL")
    for match in BARE_HOST.finditer(text):
        if _overlong(text, match.end()) or not _host_ok(match.group(1).rstrip(".")):
            codes.append("NON_RESERVED_URL")
    for match in HOST_WITH_PATH.finditer(text):
        host = match.group(1).rstrip(".")
        labels = host.split(".")
        if len(labels) < 2 or not labels[-1].isalpha() or len(labels[-1]) < 2:
            continue  # "v2.0/", "1.5/", "and/or": not a host name
        if not _host_ok(host):
            codes.append("NON_RESERVED_URL")
    return codes


def _phone_codes(text: str) -> list[str]:
    codes = []
    for match in PHONE.finditer(text):
        exchange, line = match.group(2), match.group(3)
        if not (exchange == "555" and line.startswith("01")):  # 555-01xx is fictional
            codes.append("PHONE_NUMBER")
    for match in INTL_PHONE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 8 <= len(digits) <= 15 and not digits.startswith(FICTIONAL_INTL):
            codes.append("PHONE_NUMBER")
    return codes


def scan_text(text: str) -> list[str]:
    """Return reason codes for identifier/secret patterns found in free text (heuristic)."""
    codes: list[str] = [*_domain_codes(text), *_phone_codes(text)]
    for match in CARD.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            codes.append("CARD_NUMBER")
    if SSN.search(text) or LABELLED_SSN.search(text):
        codes.append("NATIONAL_ID")
    for match in IBAN.finditer(text):
        if _iban_ok(match.group(0)):
            codes.append("BANK_ACCOUNT")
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
    findings += record_findings(records)
    unique = {(f["record"], f["field"], f["code"]) for f in findings}
    findings = [{"record": r, "field": f, "code": c}
                for r, f, c in sorted(unique, key=lambda t: (t[0] or 0, t[1], t[2]))]
    counts = {"records": len(records), "findings": len(findings),
              "threads": len({r.thread_id for r in records})}
    return ValidationReport(passed=not findings, findings=findings, counts=counts)


def record_findings(records: list[EmailMessage]) -> list[dict[str, Any]]:
    """Reserved-domain and identifier/secret findings for every record (no values)."""
    findings: list[dict[str, Any]] = []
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
    return findings
