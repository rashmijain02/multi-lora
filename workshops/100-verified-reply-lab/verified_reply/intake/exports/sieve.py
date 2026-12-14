"""Sieve export and import (RFC 5228 with ``fileinto`` and the RFC 5173 ``body`` test).

Exported blocks file admitted mail into ``AI-Eligible`` and ``stop``. The importer reads a
practical subset: ``require``, ``if``/``elsif``/``else`` with ``allof``, ``anyof``, ``not``,
``true``, ``false``, ``exists``, ``header``, ``address``, and ``body`` tests, and the
``fileinto``, ``keep``, ``stop``, and ``discard`` actions. Anything else is refused with a
message rather than guessed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from . import Clause, HeaderTest, WordTest

META = "# vrl-rule:"
_TOKEN = re.compile(r"""
    (?P<meta>\#\ vrl-rule:[^\n]*)
  | (?P<comment>\#[^\n]*|/\*.*?\*/)
  | (?P<string>"(?:[^"\\]|\\.)*")
  | (?P<tag>:[A-Za-z_][A-Za-z0-9_]*)
  | (?P<number>\d+[KMGkmg]?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>[\[\](){},;])
  | (?P<space>\s+)
""", re.VERBOSE | re.DOTALL)


def _q(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _list(values: Sequence[str]) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _tests(clause: Clause) -> list[str]:
    tests: list[str] = []
    anchors = []
    if clause.senders:
        anchors.append(f'address :all :is "from" {_list(clause.senders)}')
    if clause.domains:
        anchors.append(f'address :domain :is "from" {_list(clause.domains)}')
    if clause.subdomain_of:
        anchors.append(
            f'address :domain :matches "from" {_list(["*." + d for d in clause.subdomain_of])}')
    if clause.sender_contains:
        anchors.append(f'address :all :contains "from" {_list(clause.sender_contains)}')
    if len(anchors) == 1:
        tests.append(anchors[0])
    elif anchors:
        tests.append("anyof (" + ",\n              ".join(anchors) + ")")
    for word in clause.words:
        tests.append(_word_test(word))
    for header in clause.header_require:
        tests.append(_header_test(header))
    if clause.exclude_senders:
        tests.append(f'not address :all :is "from" {_list(clause.exclude_senders)}')
    if clause.exclude_domains:
        tests.append(f'not address :domain :is "from" {_list(clause.exclude_domains)}')
    for word in clause.exclude_words:
        tests.append("not " + _word_test(word))
    for header in clause.exclude_headers:
        tests.append("not " + _header_test(header))
    return tests


def _word_test(word: WordTest) -> str:
    subject = f'header :contains "subject" {_list(word.terms)}'
    body = f"body :text :contains {_list(word.terms)}"
    if word.scope == "subject":
        return subject
    if word.scope == "body":
        return body
    return f"anyof ({subject}, {body})"


def _header_test(header: HeaderTest) -> str:
    name = header.name or "Authentication-Results"
    if all(v == "" for v in header.values):
        return f"exists {_q(name)}"
    return f"header :contains {_q(name)} {_list([v for v in header.values if v])}"


def render(clauses: Sequence[Clause], *, owner: str, version: int) -> str:
    lines = [f"# verified-reply-lab: {owner} rules v{version}. Files only mail the gate would",
             "# admit into AI-Eligible; everything else stays in the Inbox.",
             'require ["fileinto", "body"];', ""]
    for clause in clauses:
        if clause.anchored and not clause.has_anchor():
            continue
        tests = _tests(clause)
        lines.append(f"{META} {clause.rule_id} {clause.route}")
        condition = "true" if not tests else (
            tests[0] if len(tests) == 1 else "allof (" + ",\n       ".join(tests) + ")")
        lines.append(f"if {condition} {{")
        lines.append(f"    fileinto {_q(clause.folder)};")
        lines.append("    stop;")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- parser


@dataclass
class _Tok:
    kind: str
    value: str


def _tokenize(text: str) -> list[_Tok]:
    tokens, pos = [], 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match:
            if text.startswith("text:", pos):
                raise ValueError("Sieve multi-line strings (text:) are not supported.")
            raise ValueError(f"Unexpected Sieve input near {text[pos:pos + 20]!r}.")
        pos = match.end()
        kind = match.lastgroup or ""
        if kind in ("space", "comment"):
            continue
        value = match.group()
        if kind == "string":
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        elif kind == "meta":
            value = value[len(META):].strip()
        tokens.append(_Tok(kind, value))
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Tok]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> _Tok | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self, kind: str | None = None, value: str | None = None) -> _Tok:
        tok = self.peek()
        if tok is None or (kind and tok.kind != kind) or (value and tok.value != value):
            want = value or kind
            raise ValueError(f"Sieve syntax error: expected {want}, got "
                             f"{tok.value if tok else 'end of file'!r}.")
        self.pos += 1
        return tok

    def accept(self, value: str) -> bool:
        tok = self.peek()
        if tok is not None and tok.kind in ("punct", "ident") and tok.value == value:
            self.pos += 1
            return True
        return False

    def strings(self) -> list[str]:
        if self.accept("["):
            values = [self.take("string").value]
            while self.accept(","):
                values.append(self.take("string").value)
            self.take("punct", "]")
            return values
        return [self.take("string").value]

    def test(self) -> tuple:
        name = self.take("ident").value.lower()
        if name in ("allof", "anyof"):
            self.take("punct", "(")
            tests = [self.test()]
            while self.accept(","):
                tests.append(self.test())
            self.take("punct", ")")
            return (name, tests)
        if name == "not":
            return ("not", self.test())
        if name in ("true", "false"):
            return (name,)
        tags = []
        while (tok := self.peek()) is not None and tok.kind == "tag":
            tags.append(self.take().value.lower())
            if tags[-1] == ":comparator":
                self.take("string")
        if name == "exists":
            return ("exists", tags, self.strings())
        if name in ("header", "address"):
            return (name, tags, [h.lower() for h in self.strings()], self.strings())
        if name == "body":
            return ("body", tags, self.strings())
        raise ValueError(f"Unsupported Sieve test {name!r}; edit the file or write JSON rules.")

    def block(self) -> list[tuple]:
        self.take("punct", "{")
        actions = []
        while not self.accept("}"):
            actions.append(self.command())
        return actions

    def command(self) -> tuple:
        name = self.take("ident").value.lower()
        if name == "require":
            self.strings()
            self.take("punct", ";")
            return ("require",)
        if name in ("fileinto",):
            while (tok := self.peek()) is not None and tok.kind == "tag":
                self.take()
            folder = self.take("string").value
            self.take("punct", ";")
            return ("fileinto", folder)
        if name in ("keep", "stop", "discard"):
            self.take("punct", ";")
            return (name,)
        if name == "if":
            raise ValueError("Nested if blocks are not supported.")
        raise ValueError(f"Unsupported Sieve command {name!r}; edit the file or write JSON rules.")


def _nnf_dnf(test: tuple, negate: bool = False) -> list[list[tuple[bool, tuple]]]:
    kind = test[0]
    if kind == "not":
        return _nnf_dnf(test[1], not negate)
    if kind in ("true", "false"):
        truth = (kind == "true") != negate
        return [[]] if truth else []
    if kind in ("allof", "anyof"):
        children = [_nnf_dnf(child, negate) for child in test[1]]
        if (kind == "allof") != negate:
            result: list[list[tuple[bool, tuple]]] = [[]]
            for child in children:
                result = [a + b for a in result for b in child]
                if len(result) > 64:
                    raise ValueError("The Sieve condition expands to too many clauses.")
            return result
        return [conj for child in children for conj in child]
    return [[(negate, test)]]


def _literal(clause: Clause, negated: bool, test: tuple) -> bool:
    """Add one literal to ``clause``; False means the conjunction cannot be represented."""
    kind = test[0]
    match_type = next((t for t in test[1] if t in (":is", ":contains", ":matches")), ":is")
    if kind == "address":
        _, tags, headers, keys = test
        part = ":domain" if ":domain" in tags else (":localpart" if ":localpart" in tags else
                                                    ":all")
        if headers != ["from"] or part == ":localpart":
            return False
        keys = [k.lower() for k in keys]
        if negated:
            if part == ":all" and match_type == ":is":
                clause.exclude_senders.extend(keys)
                return True
            if part == ":domain" and match_type == ":is":
                clause.exclude_domains.extend(keys)
                return True
            return False
        if clause.has_anchor():
            return False
        if part == ":all" and match_type == ":is":
            clause.senders.extend(keys)
        elif part == ":all" and match_type == ":contains":
            clause.sender_contains.extend(keys)
        elif part == ":domain" and match_type == ":is":
            clause.domains.extend(keys)
        elif part == ":domain" and match_type == ":matches" and all(
                k.startswith("*.") and not any(c in k[2:] for c in "*?") for k in keys):
            clause.subdomain_of.extend(k[2:] for k in keys)
        else:
            return False
        clause.anchored = True
        return True
    if kind == "header":
        _, tags, headers, keys = test
        if match_type != ":contains":
            return False
        if headers == ["subject"]:
            (clause.exclude_words if negated else clause.words).append(
                WordTest("subject", tuple(keys)))
            return True
        for header in headers:
            (clause.exclude_headers if negated else clause.header_require).append(
                HeaderTest(_canonical(header), tuple(keys)))
        return True
    if kind == "exists":
        _, _, headers = test
        for header in headers:
            (clause.exclude_headers if negated else clause.header_require).append(
                HeaderTest(_canonical(header), ("",)))
        return True
    if kind == "body":
        _, tags, keys = test
        if match_type != ":contains":
            return False
        (clause.exclude_words if negated else clause.words).append(WordTest("body", tuple(keys)))
        return True
    return False


_CANONICAL = {"list-id": "List-Id", "list-unsubscribe": "List-Unsubscribe",
              "precedence": "Precedence", "auto-submitted": "Auto-Submitted",
              "authentication-results": "Authentication-Results", "content-type": "Content-Type"}


def _canonical(header: str) -> str:
    return _CANONICAL.get(header.lower(), header)


def parse(text: str) -> list[Clause]:
    parser = _Parser(_tokenize(text))
    clauses: list[Clause] = []
    meta: str | None = None
    previous: list[tuple] = []
    index = 0
    while parser.peek() is not None:
        tok = parser.peek()
        if tok.kind == "meta":
            meta = parser.take().value
            continue
        name = tok.value.lower() if tok.kind == "ident" else ""
        if name in ("elsif", "else") and not previous:
            raise ValueError(f"Sieve syntax error: {name} without if.")
        if name in ("if", "elsif", "else"):
            parser.take()
            test = parser.test() if name != "else" else ("true",)
            if name == "if":
                previous = []
            guarded = ("allof", [("not", p) for p in previous] + [test]) if previous else test
            previous = previous + [test]
            actions = parser.block()
        else:
            command = parser.command()
            previous, meta = [], None
            if command[0] == "require":
                continue
            guarded, actions = ("true",), [command]
        index += 1
        folder = next((a[1] for a in actions if a[0] == "fileinto"), None)
        rule_id, route = f"import-sieve-{index}", "summary"
        if meta:
            parts = meta.split()
            if len(parts) >= 2:
                rule_id, route = parts[0], parts[1]
        meta = None
        if folder is None:
            continue
        for literals in _nnf_dnf(guarded):
            clause = Clause(rule_id=rule_id, route=route, folder=folder)
            # A clause that cannot be represented is skipped, which only files less mail.
            if all(_literal(clause, negated, t) for negated, t in literals):
                clauses.append(clause)
    return clauses
