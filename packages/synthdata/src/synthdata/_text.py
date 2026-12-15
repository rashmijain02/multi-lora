"""Text normalization shared by detection and leakage checks (standard library only).

``canonical_text`` and the confusables map follow the leakage design of
``workshops/090-prompt-evolution-lab`` (``replyops/leakage.py``, documented in
``docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md`` section 5): NFKC, default-ignorable characters
removed, accents folded, and a small Cyrillic/Greek homoglyph map.
"""

from __future__ import annotations

import re
import unicodedata

TOKEN = re.compile(r"[a-z0-9]+")

CONFUSABLES = str.maketrans({
    "\u0430": "a", "\u0432": "b", "\u0435": "e", "\u0456": "i", "\u0458": "j",
    "\u043a": "k", "\u043c": "m", "\u043d": "h", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0442": "t", "\u0443": "y", "\u0445": "x", "\u0455": "s",
    "\u04bb": "h", "\u0501": "d", "\u051b": "q", "\u051d": "w",
    "\u0410": "A", "\u0412": "B", "\u0415": "E", "\u0406": "I", "\u0408": "J",
    "\u041a": "K", "\u041c": "M", "\u041d": "H", "\u041e": "O", "\u0420": "P",
    "\u0421": "C", "\u0422": "T", "\u0423": "Y", "\u0425": "X", "\u0405": "S",
    "\u03b1": "a", "\u03b2": "b", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k",
    "\u03bd": "v", "\u03bf": "o", "\u03c1": "p", "\u03c4": "t", "\u03c5": "u",
    "\u03c7": "x", "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z",
    "\u0397": "H", "\u0399": "I", "\u039a": "K", "\u039c": "M", "\u039d": "N",
    "\u039f": "O", "\u03a1": "P", "\u03a4": "T", "\u03a5": "Y", "\u03a7": "X",
})
_IGNORABLE_RANGES = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
                     (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0),
                     (0xE0000, 0xE0FFF))


def _ignorable(char: str) -> bool:
    if unicodedata.category(char) == "Cf":
        return True
    point = ord(char)
    return any(low <= point <= high for low, high in _IGNORABLE_RANGES)


def canonical_text(text: str) -> str:
    """Comparison form (case preserved): NFKC, ignorables removed, accents and homoglyphs folded."""
    if text.isascii():
        return text
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c) and not _ignorable(c))
    return unicodedata.normalize("NFKC", text.translate(CONFUSABLES))


def tokens(text: str) -> list[str]:
    return TOKEN.findall(canonical_text(text).casefold())


def fold_char(char: str) -> str:
    """One character folded to one lower-case base character (keeps string offsets stable)."""
    base = "".join(c for c in unicodedata.normalize("NFKD", char.translate(CONFUSABLES))
                   if not unicodedata.combining(c))
    return (base[:1] or char).lower()


def fold(text: str) -> str:
    """Length-preserving fold: lower case, accents removed, homoglyphs mapped."""
    if text.isascii():
        return text.lower()
    return "".join(fold_char(c) for c in text)


# Common English function words and generic email vocabulary (the Workshop 9 list).
COMMON_WORDS = frozenset("""
a about above after again against all also am an and any anyone anything are around as ask
asked at available back be because been before being below best between both but by can
cannot could day days did do does doing done down during each early either else end even
ever every few for from further get gets getting give given go going good got great had has
have having he hello her here hers herself hi him himself his how however i if in into is it
its itself just keep kind know last late later let like look looking made make many may me
might more most much must my myself need needed needs new next no nor not now of off ok okay
on once one only or other our ours ourselves out over own please quick re really regards
same see send sent she should since so some soon still such sure take than thank thanks that
the their theirs them themselves then there these they thing things this those though through
time to today tomorrow too under until up update us very via want was we week well were what
when where whether which while who whom why will with within would yes yesterday yet you your
yours yourself yourselves hey dear sincerely cheers morning afternoon evening noon tonight
monday tuesday wednesday thursday friday saturday sunday january february march april june
july august september october november december am pm
message email mail reply note thread subject attached attachment attach team customer client
order orders delivery deliver delivered window confirm confirmed confirmation status account
invoice invoices payment payments paid pay refund meeting meetings call schedule scheduled
question questions help issue issues problem problems request requested information details
detail document documents form forms copy please let know thanks again regards best kind
office week month year hour hours minute minutes number date dates price prices total
""".split())
