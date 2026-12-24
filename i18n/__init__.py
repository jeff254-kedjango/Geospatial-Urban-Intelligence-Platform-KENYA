"""M17-A1 — the ONE message-catalogue format of PE, shared by the frontends (weespas-frontend, the twin web client)
and the Python services (server-side messages: OTP, security notices, receipts, user-facing errors).

    i18n/catalogues/<locale>.json   {"meta": {...}, "messages": {"<key>": {"text", "class", "status", ...}}}

meta: locale (BCP 47, e.g. "sw-TZ"), display_code ("SWA-TZ"), language (in its own script), english_name, flag
(emoji: a LOCALE COMBINATION, not a statement that a language belongs to one country), dir ("ltr" | "rtl"), order,
pseudo (true: a test locale, never shipped).
message: text (ICU-lite: {name} placeholders; {count, plural, one {…} other {…}}), class (general | security |
privacy | financial | legal | contractual — the last five are PROTECTED), status (source | machine | reviewed),
reviewer + reviewed_at (required for status "reviewed"), note (context for translators).

THE LOCALES ARE THE FILES: adding a locale is adding a catalogue file (AC-17A-8). `en-KE` is the source and the
default. The RELEASE GATE (`python -m PE.i18n.check --release`) refuses a shipped locale in which a protected
message is not human-reviewed (AC-17A-4; OD-40 safe default); which locales a release ships is
`i18n/shipped.json`. Nothing here derives a language from IP, location or nationality (AC-17A-2).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
CATALOGUES = ROOT / "catalogues"
SOURCE_LOCALE = "en-KE"
PROTECTED = ("security", "privacy", "financial", "legal", "contractual")
CLASSES = ("general",) + PROTECTED
STATUSES = ("source", "machine", "reviewed")
_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\s*(?=[},])")
_PLURAL = re.compile(r"\{(\w+),\s*plural,\s*((?:[a-z=0-9]+\s*\{[^{}]*\}\s*)+)\}")
_BRANCH = re.compile(r"([a-z=0-9]+)\s*\{([^{}]*)\}")


@lru_cache(maxsize=None)
def catalogues() -> dict[str, dict]:
    out = {}
    for p in sorted(CATALOGUES.glob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        out[doc["meta"]["locale"]] = doc
    return out


def shipped() -> list[str]:
    return json.loads((ROOT / "shipped.json").read_text(encoding="utf-8"))["shipped"]


def placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER.findall(text or ""))


def _plural_category(locale: str, n: float) -> str:
    """CLDR cardinal categories for the catalogue locales (en, sw, so: one / other; fr: one for 0 and 1; am: one for
    0 and 1). A new locale without its own rule uses one / other."""
    lang = locale.split("-")[0]
    if lang in ("fr", "am"):
        return "one" if 0 <= n < 2 and float(n).is_integer() else "other"
    return "one" if n == 1 else "other"


def _format(text: str, locale: str, vars: dict) -> str:
    def plural(m):
        name, branches = m.group(1), dict(_BRANCH.findall(m.group(2)))
        n = vars.get(name, 0)
        chosen = branches.get(f"={n}") or branches.get(_plural_category(locale, n)) or branches.get("other", "")
        return chosen.replace("#", str(n))
    text = _PLURAL.sub(plural, text)
    return re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", lambda m: str(vars.get(m.group(1), m.group(0))), text)


def resolve_locale(preferred: Optional[str], *, production: bool) -> str:
    """The locale a message is written in: the person's CHOSEN one when it exists (and, in production, is shipped);
    otherwise the source. Never inferred."""
    cats = catalogues()
    if preferred in cats and (not production or (preferred in shipped() and not cats[preferred]["meta"].get("pseudo"))):
        return preferred                                   # (the pseudo-locale: development only)
    return SOURCE_LOCALE


def t(key: str, locale: Optional[str] = None, *, production: bool = False, **vars) -> str:
    """The message `key` in `locale` (resolved as above), with its placeholders filled. A key missing in that
    locale falls back to the source text (the completeness check refuses such a catalogue before it ships)."""
    loc = resolve_locale(locale, production=production)
    cats = catalogues()
    msg = cats[loc]["messages"].get(key) or cats[SOURCE_LOCALE]["messages"][key]
    if production and loc != SOURCE_LOCALE:
        # M17 closure (2026-12-24): in production a translation is presented only when the review ledger says it is
        # APPROVED at the current source and text versions (i18n/review.py — a protected message also by a subject /
        # legal reviewer); otherwise the approved ENGLISH source. Machine drafts stay drafts.
        from PE.i18n import review as R
        if not R.presentable(loc, key, production=True):
            msg, loc = cats[SOURCE_LOCALE]["messages"][key], SOURCE_LOCALE
    return _format(msg["text"], loc, vars)
