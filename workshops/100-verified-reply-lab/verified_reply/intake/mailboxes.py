"""Per-person mailboxes built from the scale corpus (research R5, R6; FR-059).

Inbox = messages where the person is in To or CC, Sent = messages the person sent; only inside the
person's active window (first to last sent message); duplicate copies removed. Roles come from the
most frequent role line in the person's own sent signatures, matched against the corpus
generator's role labels (``docs/generation/company.json`` ROLE_LABELS of the pinned 1M revision,
Sinabis GmbH 2026, CC BY 4.0). Story roles map to the most active person in a department.
"""

from __future__ import annotations

import json
import mailbox as std_mailbox
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import corpus

WORKSHOP = Path(__file__).resolve().parents[2]
INTAKE_ROOT = WORKSHOP / "artifacts" / "intake"
EXPORT_ROOT = WORKSHOP / "artifacts" / "mailboxes"
PRIMARY_DOMAIN = "sinabis-oil.com"
BROADCAST_THRESHOLD = 8
# Matches the overlay baseline (fixtures/overlay/README.md), so overlay expectations hold.
PER_SENDER_PER_HOUR = 5

# Department keys and per-language role labels from the corpus generator configuration.
DEPARTMENTS_EN = {
    "Exploration & Produktion (E&P)": "Exploration & Production (E&P)",
    "Bohrtechnik / Drilling & Wells": "Drilling & Wells",
    "Raffineriebetrieb": "Refinery Operations",
    "Transport & Logistik (Pipelines, Schiffe)": "Transport & Logistics (Pipelines, Vessels)",
    "HSE (Health, Safety, Environment)": "HSE (Health, Safety, Environment)",
    "Einkauf & Lieferantenmanagement": "Procurement & Supplier Management",
    "Finanzen & Controlling": "Finance & Controlling",
    "Personal / HR": "Human Resources",
    "IT & Digitalisierung": "IT & Digitalisation",
    "Recht / Legal & Compliance": "Legal & Compliance",
    "Projektmanagement (CAPEX)": "Project Management (CAPEX)",
    "Vertrieb & Handel": "Sales & Trading",
    "Geologie & Reservoir": "Geology & Reservoir",
    "Wartung & Instandhaltung": "Maintenance",
    "Kommunikation / PR": "Communications / PR",
}
_R = "|"
ROLE_LABELS: dict[str, dict[str, str]] = {
    # department key -> language -> "|"-separated labels in the generator's order
    "Bohrtechnik / Drilling & Wells": {
        "de": "Bohrmeister:in|Drilling Engineer|Leiter Bohroperationen|Mud-Engineer|"
              "Wellsite Supervisor",
        "en": "Driller|Drilling Engineer|Head of Drilling Operations|Mud Engineer|"
              "Wellsite Supervisor",
        "fr": "Chef de forage|Ingenieur forage|Responsable des operations de forage|"
              "Ingenieur boue|Superviseur de chantier",
        "it": "Capo Perforatore|Ingegnere di Perforazione|Responsabile Operazioni di Perforazione|"
              "Mud Engineer|Supervisore di Cantiere",
    },
    "Einkauf & Lieferantenmanagement": {
        "de": "Einkaeufer:in|Kategorie-Manager:in|Leiter Einkauf|Vertragsmanager:in|"
              "Sourcing-Spezialist:in",
        "en": "Buyer|Category Manager|Head of Procurement|Contract Manager|Sourcing Specialist",
        "fr": "Acheteur|Responsable de categorie|Directeur des achats|Gestionnaire de contrats|"
              "Specialiste sourcing",
        "it": "Buyer|Category Manager|Responsabile Acquisti|Contract Manager|Specialista Sourcing",
    },
    "Exploration & Produktion (E&P)": {
        "de": "Leiter Exploration|Senior Geophysiker:in|Reservoir-Ingenieur:in|"
              "Betriebsleiter Foerderung|Geolog:in",
        "en": "Head of Exploration|Senior Geophysicist|Reservoir Engineer|"
              "Production Operations Manager|Geologist",
        "fr": "Responsable exploration|Geophysicien senior|Ingenieur reservoir|"
              "Chef d'exploitation production|Geologue",
        "it": "Responsabile Esplorazione|Geofisico/a Senior|Ingegnere di Giacimento|"
              "Responsabile Operazioni di Produzione|Geologo/a",
    },
    "Finanzen & Controlling": {
        "de": "Controller:in|Finanzanalyst:in|Leiter Finanzen|Buchhalter:in|"
              "Treasury-Spezialist:in",
        "en": "Controller|Financial Analyst|Head of Finance|Accountant|Treasury Specialist",
        "fr": "Controleur de gestion|Analyste financier|Directeur financier|Comptable|"
              "Specialiste tresorerie",
        "it": "Controller|Analista Finanziario/a|Responsabile Finanza|Contabile|"
              "Specialista Tesoreria",
    },
    "Geologie & Reservoir": {
        "de": "Senior Geolog:in|Reservoir-Engineer|Petrophysiker:in|Geophysiker:in",
        "en": "Senior Geologist|Reservoir Engineer|Petrophysicist|Geophysicist",
        "fr": "Geologue senior|Ingenieur reservoir|Petrophysicien|Geophysicien",
        "it": "Geologo/a Senior|Ingegnere di Giacimento|Petrofisico/a|Geofisico/a",
    },
    "HSE (Health, Safety, Environment)": {
        "de": "HSE-Leiter:in|Sicherheitsingenieur:in|Umweltbeauftragte:r|"
              "Arbeitsschutz-Fachkraft|Brandschutzbeauftragte:r",
        "en": "HSE Manager|Safety Engineer|Environmental Officer|Occupational Safety Specialist|"
              "Fire Safety Officer",
        "fr": "Responsable HSE|Ingenieur securite|Charge d'environnement|"
              "Specialiste securite au travail|Charge de securite incendie",
        "it": "Responsabile HSE|Ingegnere della Sicurezza|Responsabile Ambientale|"
              "Specialista Sicurezza sul Lavoro|Responsabile Antincendio",
    },
    "IT & Digitalisierung": {
        "de": "IT-Systemadministrator:in|IT-Projektleiter:in|Data Engineer|"
              "Cybersecurity-Analyst:in|Leiter IT",
        "en": "IT Systems Administrator|IT Project Manager|Data Engineer|Cybersecurity Analyst|"
              "Head of IT",
        "fr": "Administrateur systemes|Chef de projet informatique|Ingenieur donnees|"
              "Analyste cybersecurite|Directeur informatique",
        "it": "Amministratore/Amministratrice di Sistema IT|IT Project Manager|Data Engineer|"
              "Analista Cybersecurity|Responsabile IT",
    },
    "Kommunikation / PR": {
        "de": "Pressesprecher:in|Kommunikationsmanager:in|Redakteur:in intern",
        "en": "Press Officer|Communications Manager|Internal Editor",
        "fr": "Attache de presse|Responsable communication|Redacteur interne",
        "it": "Addetto/a Stampa|Responsabile Comunicazione|Redattore/Redattrice Interno/a",
    },
    "Personal / HR": {
        "de": "HR-Business Partner:in|Recruiter:in|Leiter Personal|Gehaltsabrechnung|"
              "Personalreferent:in",
        "en": "HR Business Partner|Recruiter|Head of HR|Payroll|HR Officer",
        "fr": "Partenaire RH|Charge de recrutement|Directeur des ressources humaines|"
              "Gestionnaire de paie|Charge RH",
        "it": "HR Business Partner|Recruiter|Responsabile Risorse Umane|Addetto/a Paghe|"
              "HR Officer",
    },
    "Projektmanagement (CAPEX)": {
        "de": "Projektleiter:in|Projektsteuerer:in|Terminplaner:in|Kostenkontrolleur:in",
        "en": "Project Manager|Project Controls Lead|Scheduler|Cost Controller",
        "fr": "Chef de projet|Responsable pilotage de projet|Planificateur|Controleur des couts",
        "it": "Project Manager|Project Controls Lead|Pianificatore/Pianificatrice|"
              "Cost Controller",
    },
    "Raffineriebetrieb": {
        "de": "Raffinerieleiter:in|Prozess-Ingenieur:in|Schichtleiter:in|Anlagenfahrer:in|"
              "Instandhaltungsleiter:in",
        "en": "Refinery Manager|Process Engineer|Shift Supervisor|Plant Operator|"
              "Maintenance Manager",
        "fr": "Directeur de raffinerie|Ingenieur procedes|Chef de quart|"
              "Operateur d'installation|Responsable maintenance",
        "it": "Direttore di Raffineria|Ingegnere di Processo|Capoturno|Operatore di Impianto|"
              "Responsabile Manutenzione",
    },
    "Recht / Legal & Compliance": {
        "de": "Justiziar:in|Compliance-Officer:in|Vertragsjurist:in|Datenschutzbeauftragte:r",
        "en": "Legal Counsel|Compliance Officer|Contract Lawyer|Data Protection Officer",
        "fr": "Juriste d'entreprise|Responsable conformite|Juriste contrats|"
              "Delegue a la protection des donnees",
        "it": "Consulente Legale|Compliance Officer|Legale di Contratto|"
              "Responsabile Protezione Dati",
    },
    "Transport & Logistik (Pipelines, Schiffe)": {
        "de": "Leiter Logistik|Pipeline-Ingenieur:in|Disponent:in|Hafenkoordinator:in|"
              "Terminalleiter:in",
        "en": "Head of Logistics|Pipeline Engineer|Dispatcher|Port Coordinator|Terminal Manager",
        "fr": "Responsable logistique|Ingenieur pipeline|Repartiteur|Coordinateur portuaire|"
              "Responsable de terminal",
        "it": "Responsabile Logistica|Ingegnere Pipeline|"
              "Addetto/a alla Pianificazione Trasporti|Coordinatore Portuale|"
              "Responsabile Terminal",
    },
    "Vertrieb & Handel": {
        "de": "Kaufmaennische:r Angestellte:r|Leiter Handel|Vertriebsmitarbeiter:in|"
              "Boersenhaendler:in",
        "en": "Commercial Officer|Head of Trading|Sales Representative|Trader",
        "fr": "Charge commercial|Directeur du negoce|Commercial|Trader",
        "it": "Impiegato/a Commerciale|Responsabile Trading|Rappresentante Vendite|Trader",
    },
    "Wartung & Instandhaltung": {
        "de": "Instandhaltungsplaner:in|Elektrotechniker:in|Mechaniker:in|"
              "Leiter Instandhaltung",
        "en": "Maintenance Planner|Electrical Technician|Mechanic|Head of Maintenance",
        "fr": "Planificateur de maintenance|Technicien electricien|Mecanicien|"
              "Responsable maintenance",
        "it": "Pianificatore Manutenzione|Tecnico/a Elettrico/a|Meccanico/a|"
              "Responsabile Manutenzione",
    },
}
STORY_ROLES = {
    "lucas": "IT & Digitalisierung",
    "daniel": "Finanzen & Controlling",
    "marcus": "Recht / Legal & Compliance",
    "jordan-lee": "Personal / HR",
    "priya": "Vertrieb & Handel",
}


class MailboxError(RuntimeError):
    """Missing prerequisite (exit 2); the message names the repair."""


def _role_index() -> dict[str, set[tuple[str, int]]]:
    index: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for dept, langs in ROLE_LABELS.items():
        for labels in langs.values():
            for i, label in enumerate(labels.split(_R)):
                index[label.casefold()].add((dept, i))
    return dict(index)


ROLE_INDEX = _role_index()
_HISTORY_RE = re.compile(r"^\s*(-{5,}|>|_{5,})", re.MULTILINE)


def role_label_en(dept: str, idx: int) -> str:
    return ROLE_LABELS[dept]["en"].split(_R)[idx]


def signature_roles(body: str) -> set[tuple[str, int]]:
    """Role candidates from the sender's own signature (text before any quoted history)."""
    own = _HISTORY_RE.split(body or "", maxsplit=1)[0]
    found: set[tuple[str, int]] = set()
    for line in own.splitlines():
        line = line.strip()
        if not line or len(line) > 120:
            continue
        for part in {line, line.split(",", 1)[0].strip()}:
            found |= ROLE_INDEX.get(part.casefold(), set())
    return found


def person_id(address: str) -> str:
    local, _, domain = address.lower().partition("@")
    base = local if domain == PRIMARY_DOMAIN else f"{local}.{domain}"
    pid = re.sub(r"[^a-z0-9_.-]+", "-", base).strip("-.") or "person"
    if not re.match(r"[a-z0-9]", pid):
        pid = "p" + pid
    return pid[:40]


def tier_state_dir(tier: str, root: Path | None = None) -> Path:
    return (root or INTAKE_ROOT) / tier


def mailboxes_path(tier: str, root: Path | None = None) -> Path:
    return tier_state_dir(tier, root) / "mailboxes.json"


def item_key(tier: str, owner: str, idx: Any, folder: str) -> str:
    return f"{tier}:{owner}:{'s' if folder == 'Sent' else ''}{idx}"


def _resolve_role(votes: Counter) -> tuple[str | None, int | None, str]:
    """Most frequent role in own signatures; ties across departments are ambiguous."""
    if not votes:
        return None, None, "no role line found in own sent signatures"
    ranked = votes.most_common()
    top = ranked[0][1]
    best = [cand for cand, n in ranked if n == top]
    depts = {d for d, _ in best}
    if len(depts) > 1:
        return None, None, "ambiguous: " + "; ".join(
            sorted(f"{role_label_en(d, i)} ({DEPARTMENTS_EN[d]})" for d, i in best))
    dept = depts.pop()
    return dept, min(i for _, i in best), ""


def scan_people(rows: Iterable[dict]) -> dict[str, dict]:
    """First pass: every sender with an address, their active window and role votes."""
    people: dict[str, dict] = {}
    for row in rows:
        if row.get("duplicate_of"):
            continue
        addr, name = corpus._addr(row.get("from"))
        if not addr:
            continue
        date = corpus._iso(row.get("date"))
        p = people.setdefault(addr, {"names": Counter(), "votes": Counter(), "sent": 0,
                                     "first": date, "last": date})
        p["sent"] += 1
        if name:
            p["names"][name] += 1
        p["first"] = min(p["first"], date)
        p["last"] = max(p["last"], date)
        for cand in signature_roles(row.get("body") or ""):
            p["votes"][cand] += 1
    return people


def make_persons(people: dict[str, dict], orgs: Any) -> tuple[list[dict], dict, list[str]]:
    persons = []
    used: dict[str, str] = {}
    for addr in sorted(people):
        p = people[addr]
        pid = person_id(addr)
        if pid in used and used[pid] != addr:
            pid = f"{pid[:34]}-{len(used):05d}"
        used[pid] = addr
        dept, idx, note = _resolve_role(p["votes"])
        persons.append({
            "person_id": pid,
            "address": addr,
            "display_name": p["names"].most_common(1)[0][0] if p["names"] else "",
            "role": role_label_en(dept, idx) if dept else "unknown",
            "department": DEPARTMENTS_EN[dept] if dept else "unknown",
            "department_key": dept,
            "role_note": note,
            "org_kind": orgs.kind(corpus.domain_of(addr)),
            "active_from": p["first"],
            "active_to": p["last"],
            "story_role": None,
            "sent": p["sent"],
            "inbox": 0,
        })
    story: dict[str, str | None] = {}
    for role, dept in STORY_ROLES.items():
        cands = [x for x in persons if x["department_key"] == dept and x["org_kind"] == "internal"]
        cands.sort(key=lambda x: (-x["sent"], x["address"]))
        story[role] = cands[0]["person_id"] if cands else None
        if cands:
            cands[0]["story_role"] = role
    unmapped = [r for r, pid in story.items() if pid is None]
    return persons, story, unmapped


def _within(date: str, person: dict) -> bool:
    return person["active_from"] <= date <= person["active_to"]


def mailbox_items(
    rows: Iterable[dict], persons: list[dict], *, tier: str, orgs: Any,
) -> Iterable[tuple[dict, str]]:
    """Second pass: one fact dict (with owner, folder, key) and body per mailbox copy."""
    by_addr = {p["address"]: p for p in persons}
    seen_ids: set[tuple[str, str]] = set()
    for row in rows:
        if row.get("duplicate_of"):
            continue
        facts = corpus.row_facts(row, tier=tier, orgs=orgs)
        body = row.get("body") or ""
        date = facts["date"]
        mid = row.get("message_id") or str(row["idx"])
        targets: list[tuple[dict, str]] = []
        sender = by_addr.get(facts["sender"]["address"])
        if sender and _within(date, sender):
            targets.append((sender, "Sent"))
        for addr in dict.fromkeys(facts["recipients"]["to"] + facts["recipients"]["cc"]):
            person = by_addr.get(addr)
            if person and _within(date, person):
                targets.append((person, "Inbox"))
        for person, folder in targets:
            marker = (person["person_id"], folder, mid)
            if marker in seen_ids:
                continue
            seen_ids.add(marker)
            if folder == "Inbox":
                person["inbox"] += 1
            yield ({**facts, "owner": person["person_id"], "folder": folder,
                    "message_key": item_key(tier, person["person_id"], row["idx"], folder)},
                   body)


PEOPLE_COLUMNS = ("idx", "date", "from", "body", "duplicate_of")
# Sent mail is the owner's own and is never routed, so it lives beside the gate's message table.
SENT_SCHEMA = ("CREATE TABLE IF NOT EXISTS vrl_sent (message_key TEXT PRIMARY KEY, "
               "owner TEXT NOT NULL, date TEXT NOT NULL, facts TEXT NOT NULL)")


def put_sent(store: Any, items: list[dict]) -> None:
    store.conn.execute(SENT_SCHEMA)
    with store.conn:
        store.conn.executemany(
            "INSERT OR REPLACE INTO vrl_sent VALUES (?,?,?,?)",
            [(f["message_key"], f["owner"], f["date"],
              json.dumps(f, ensure_ascii=False, sort_keys=True)) for f in items])


def sent_messages(store: Any, owner: str) -> list[dict]:
    store.conn.execute(SENT_SCHEMA)
    return [json.loads(row[0]) for row in store.conn.execute(
        "SELECT facts FROM vrl_sent WHERE owner = ? ORDER BY date, message_key", (owner,))]


def _facts(d: dict, body: str):
    from .facts import MessageFacts

    return MessageFacts.from_dict(d), body


def build(
    tier: str,
    *,
    with_overlay: bool = False,
    store: Any = None,
    orgs: Any = None,
    corpus_root: Path | None = None,
    state_root: Path | None = None,
    out: Callable[[str], None] = print,
    batch: int = 5000,
) -> dict:
    """Normalize the tier, build every person's mailbox, map story roles, and inject overlay."""
    import time

    from .orgs import load_orgs

    started = time.perf_counter()
    manifest = corpus.verify(tier, corpus_root)
    orgs = orgs or load_orgs()
    people = scan_people(corpus.iter_rows(tier, PEOPLE_COLUMNS, root=corpus_root))
    persons, story, unmapped = make_persons(people, orgs)
    scanned = time.perf_counter()
    state = tier_state_dir(tier, state_root)
    state.mkdir(parents=True, exist_ok=True)
    if store is None:
        from .store import open_store

        for suffix in ("", "-wal", "-shm"):
            (state / f"gate.sqlite3{suffix}").unlink(missing_ok=True)
        store = open_store(tier)
    counts: Counter = Counter()
    rows_seen = {"rows": 0, "duplicates": 0, "name_only_senders": 0}

    def rows():
        for row in corpus.iter_rows(tier, corpus.FACT_COLUMNS, root=corpus_root):
            rows_seen["rows"] += 1
            if row.get("duplicate_of"):
                rows_seen["duplicates"] += 1
            if not corpus._addr(row.get("from"))[0]:
                rows_seen["name_only_senders"] += 1
            yield row

    pending = []
    sent = []
    for facts, body in mailbox_items(rows(), persons, tier=tier, orgs=orgs):
        counts[facts["folder"]] += 1
        if facts["folder"] == "Sent":
            sent.append(facts)
            if len(sent) >= batch:
                put_sent(store, sent)
                sent = []
            continue
        pending.append(_facts(facts, body))
        if len(pending) >= batch:
            store.put_messages(pending)
            pending = []
    if pending:
        store.put_messages(pending)
    put_sent(store, sent)
    built = time.perf_counter()
    overlay_summary = None
    if with_overlay:
        from . import overlay

        injected = overlay.inject(tier, persons, story, orgs=orgs, state_root=state_root)
        store.put_messages(
            [(_facts(m["facts"], m["body"])) for m in injected["messages"]])
        counts["Inbox"] += len(injected["messages"])
        for m in injected["messages"]:
            for p in persons:
                if p["person_id"] == m["facts"]["owner"]:
                    p["inbox"] += 1
                    p["overlay"] = p.get("overlay", 0) + 1
        overlay_summary = {k: v for k, v in injected.items() if k != "messages"}
    unparsed = [p["person_id"] for p in persons
                if p["role"] == "unknown" and p["org_kind"] == "internal"]
    info = {
        "schema": "corpus-mailboxes/1",
        "tier": tier,
        "dataset": manifest["dataset"],
        "revision": manifest["revision"],
        "attribution": manifest["attribution"],
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window": {"from": min((p["active_from"] for p in persons), default=""),
                   "to": max((p["active_to"] for p in persons), default="")},
        "rows": rows_seen,
        "counts": {"owners": len(persons), "inbox": counts["Inbox"], "sent": counts["Sent"]},
        "story_roles": story,
        "unmapped_story_roles": unmapped,
        "unparsed_internal_roles": unparsed,
        "overlay": overlay_summary,
        "timings_seconds": {"scan_people": round(scanned - started, 2),
                            "normalize_and_store": round(built - scanned, 2),
                            "total": round(time.perf_counter() - started, 2)},
        "persons": sorted(persons, key=lambda p: (-(p["inbox"] + p["sent"]), p["person_id"])),
    }
    mailboxes_path(tier, state_root).write_text(
        json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out(f"tier {tier}: {rows_seen['rows']:,} rows, {rows_seen['duplicates']:,} duplicate copies "
        f"dropped, {len(persons):,} owners, {counts['Inbox']:,} inbox and {counts['Sent']:,} "
        f"sent items")
    return info


def load_mailboxes(tier: str, root: Path | None = None) -> dict:
    path = mailboxes_path(tier, root)
    if not path.exists():
        raise MailboxError(
            f"mailboxes for tier {tier} are not built; run `uv run vrl mailbox build --tier "
            f"{tier} --with-overlay`"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_owner(info: dict, owner: str) -> dict:
    """Find a person by id, address, or mapped story role."""
    wanted = owner.strip().lower()
    for p in info["persons"]:
        if wanted in (p["person_id"], p["address"]) or p.get("story_role") == wanted:
            return p
    raise MailboxError(f"no mailbox owner {owner!r} in tier {info['tier']}; see "
                       f"`uv run vrl mailbox owners --tier {info['tier']}`")


def default_corpus_ruleset_dict(owner_person: dict, internal_domains: Iterable[str] = ()) -> dict:
    """Conservative default rules for a corpus owner without approved rules.

    Authenticated mail from internal colleagues may be drafted; broadcast mail (more than 8
    recipients) is filed to Circulars and calendar mail to Calendar (both stricter than drafting,
    so they win); more than 5 admitted messages per sender per hour are held; everything else
    routes human by default.
    """
    domains = sorted(set(internal_domains) | {PRIMARY_DOMAIN})
    return {
        "schema": "intake-ruleset/1",
        "owner": owner_person["person_id"],
        "version": 1,
        "trusted": {"addresses": [],
                    "domains": [{"domain": d, "include_subdomains": False} for d in domains]},
        "folders": ["Circulars", "Calendar"],
        "limits": {"daily_ai_budget": None, "per_sender_per_hour": PER_SENDER_PER_HOUR,
                   "per_domain_per_hour": None, "flood_threshold": None},
        "attachment_types_allowed": ["pdf", "ics"],
        "protected": [],
        "rules": [
            {"schema": "intake-rule/1", "rule_id": "internal-colleagues",
             "condition": {"all": [{"sender.trusted": {"is": True}},
                                   {"sender.org_kind": {"is": "internal"}},
                                   {"auth.result": {"is": "pass"}}]},
             "route": "drafting", "folder": None, "languages": [],
             "source_text": "Let the AI draft replies to authenticated internal colleagues.",
             "examples": [], "proposed_by": "owner"},
            {"schema": "intake-rule/1", "rule_id": "broadcast-circulars",
             "condition": {"recipients.count": {"gt": BROADCAST_THRESHOLD}},
             "route": "file", "folder": "Circulars", "languages": [],
             "source_text": "File mail sent to more than 8 recipients to Circulars.",
             "examples": [], "proposed_by": "owner"},
            {"schema": "intake-rule/1", "rule_id": "calendar-file",
             "condition": {"marker": {"present": "calendar"}},
             "route": "file", "folder": "Calendar", "languages": [],
             "source_text": "File calendar invitations and replies to Calendar.",
             "examples": [], "proposed_by": "owner"},
        ],
    }


def default_corpus_ruleset(owner_person: dict | str, tier: str = "10k"):
    """The default RuleSet (parsed by the gate's rule parser) for one corpus owner."""
    from .rules import parse_ruleset

    if isinstance(owner_person, str):
        owner_person = {"person_id": owner_person}
    return parse_ruleset(default_corpus_ruleset_dict(owner_person))


# ------------------------------------------------------------------------------------ export

def safe_name(text: str, limit: int = 48) -> str:
    """Windows-safe file-name fragment (no reserved characters, no trailing dots or spaces)."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()[:limit].strip("-")
    return slug or "message"


def _addr_header(name: str, address: str) -> str:
    if address:
        return formataddr((name, address))
    return f'"{name}" <undisclosed-recipients:;>' if name else "undisclosed-recipients:;"


def to_email(header: dict, body: str, extra: dict[str, str]) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = _addr_header(header.get("from_name", ""), header.get("from", ""))
    if header.get("to"):
        msg["To"] = ", ".join(_addr_header(n, a) for n, a in header["to"])
    if header.get("cc"):
        msg["Cc"] = ", ".join(_addr_header(n, a) for n, a in header["cc"])
    msg["Subject"] = header.get("subject", "")
    date = header.get("date", "")
    if date:
        msg["Date"] = format_datetime(datetime.fromisoformat(date.replace("Z", "+00:00")))
    if header.get("message_id"):
        msg["Message-ID"] = f"<{header['message_id'].strip('<>')}>"
    if header.get("in_reply_to"):
        ref = f"<{header['in_reply_to'].strip('<>')}>"
        msg["In-Reply-To"] = ref
        msg["References"] = ref
    msg.set_content(body or "", charset="utf-8")
    # set_content() clears Content-* headers, so Content-Language must be set after it.
    if header.get("lang"):
        msg["Content-Language"] = header["lang"]
    for k, v in extra.items():
        if v not in (None, ""):
            msg[k] = str(v)
    return msg


def corpus_headers(tier: str, idxs: set[int], root: Path | None = None) -> dict[int, dict]:
    cols = ("idx", "date", "lang", "subject", "from", "to", "cc", "message_id", "in_reply_to",
            "body")
    out: dict[int, dict] = {}
    for row in corpus.iter_rows(tier, cols, root=root):
        if row["idx"] not in idxs:
            continue
        sender, sname = corpus._addr(row.get("from"))
        out[row["idx"]] = {
            "from": sender, "from_name": sname,
            "to": [(n, a) for a, n in map(corpus._addr, row.get("to") or [])],
            "cc": [(n, a) for a, n in map(corpus._addr, row.get("cc") or [])],
            "subject": row.get("subject") or "", "date": corpus._iso(row.get("date")),
            "message_id": row.get("message_id") or "", "in_reply_to": row.get("in_reply_to"),
            "lang": row.get("lang") or "en", "body": row.get("body") or "",
        }
    return out


def export(
    tier: str,
    owner: str,
    *,
    fmt: str = "eml",
    store: Any = None,
    out_root: Path | None = None,
    corpus_root: Path | None = None,
    state_root: Path | None = None,
) -> dict:
    """Write Inbox/, Sent/, and routed folders for one owner as .eml files or one mbox each."""
    from . import overlay

    if fmt not in ("eml", "mbox"):
        raise MailboxError("format must be eml or mbox")
    info = load_mailboxes(tier, state_root)
    person = resolve_owner(info, owner)
    if store is None:
        from .store import open_store
        store = open_store(tier)
    routes = {d.message_key: d for d in store.decisions(person["person_id"])}
    facts = [f.to_dict() for f in store.messages(person["person_id"], with_body=False)]
    facts += sent_messages(store, person["person_id"])
    idxs = {int(f["message_key"].rsplit(":", 1)[1].lstrip("s")) for f in facts
            if f.get("source") == "corpus"}
    headers = corpus_headers(tier, idxs, corpus_root)
    overlay_msgs = {m["facts"]["message_key"]: m for m in overlay.load_injected(tier, state_root)}
    target = (out_root or EXPORT_ROOT) / tier / person["person_id"]
    counts: Counter = Counter()
    boxes: dict[str, Any] = {}
    facts.sort(key=lambda f: (f.get("date") or "", f["message_key"]))
    for n, f in enumerate(facts, start=1):
        key = f["message_key"]
        decision = routes.get(key)
        folder = f.get("folder") or "Inbox"
        if decision is not None and getattr(decision, "route", None) == "file":
            folder = decision.folder or "Filed"
        extra = {"X-VRL-Message-Key": key, "X-VRL-Source": f.get("source"),
                 "X-VRL-Auth-Simulated": "true" if (f.get("auth") or {}).get("simulated")
                 else None,
                 "X-VRL-Auth-Result": (f.get("auth") or {}).get("result"),
                 "X-VRL-Route": getattr(decision, "route", None)}
        if f.get("source") == "overlay":
            om = overlay_msgs.get(key)
            if om is None:
                continue
            header = om["header"]
            body = om["body"]
            extra.update({"X-VRL-Overlay": "true", "X-VRL-Scenario": f.get("scenario"),
                          **om.get("headers", {})})
        else:
            header = headers.get(int(key.rsplit(":", 1)[1].lstrip("s")))
            if header is None:
                continue
            body = header["body"]
        msg = to_email(header, body, extra)
        folder_name = (folder if folder in ("Inbox", "Sent")
                       else re.sub(r"[^A-Za-z0-9_-]+", "-", folder).strip("-") or "Filed")
        if fmt == "eml":
            path = target / folder_name / f"{n:06d}-{safe_name(header.get('subject', ''))}.eml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(msg.as_bytes())
        else:
            if folder_name not in boxes:
                target.mkdir(parents=True, exist_ok=True)
                mpath = target / f"{folder_name}.mbox"
                mpath.unlink(missing_ok=True)
                boxes[folder_name] = std_mailbox.mbox(mpath)
            boxes[folder_name].add(msg)
        counts[folder_name] += 1
    for box in boxes.values():
        box.flush()
        box.close()
    return {"tier": tier, "owner": person["person_id"], "story_role": person.get("story_role"),
            "format": fmt, "path": str(target), "folders": dict(sorted(counts.items()))}


def check_eml(path: Path) -> dict:
    """Parse an exported .eml back with the standard library (used by tests and the evidence)."""
    from email import policy
    from email.parser import BytesParser

    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    return {"from": msg["From"], "message_id": msg["Message-ID"],
            "in_reply_to": msg["In-Reply-To"],
            "date": parsedate_to_datetime(msg["Date"]).astimezone(UTC).isoformat()
            if msg["Date"] else None}


ProgressFn = Callable[[str], None]
