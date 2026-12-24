"""M17 closure (2026-12-24) — listing translations, ORIGINAL FIRST (OD-41 decided by the Owner's direction of
2026-12-24, assignment §9.3; AC-17A-6).

What a viewer gets for a listing in another language (``view``):
  * the ORIGINAL, always, exactly as the seller wrote it (never modified by this feature — byte-identical);
  * a SELLER translation (written by the seller, or a machine draft the seller approved) for that locale when one
    exists for the CURRENT original — labelled as the seller's (origin + version);
  * otherwise an AUTOMATIC translation, computed on request (never stored, never filed as the seller's words),
    labelled "Automatic translation — view original", ``seller_authored: false``;
  * ``default_view`` is "original" for an automatic translation (the viewer chooses to read it) and "translation"
    for the seller's own.
Guarantees of an automatic translation:
  * prices, quantities, units, identifiers, model / variant codes and specifications (every numeric or code token)
    are carried over unchanged — masked before translation and verified after; a translation that altered one is
    refused (the original is shown);
  * a WARRANTY / GUARANTEE / REFUND / LEGAL sentence is never machine-translated: it is kept in the seller's original
    words and flagged (a machine never puts a legal claim in the seller's mouth);
  * no human translation is required to publish a listing.
The translation ADAPTER: development uses a deterministic fake (no external call — labelled development data);
production has no adapter configured until the Owner selects a provider, so production shows originals only.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional, Protocol

from sqlalchemy.orm import Session

from PE.commerce.core.config import settings
from PE.commerce.models.listing import Listing
from PE.commerce.models.listing_translation import ListingTranslation

LABEL_AUTOMATIC = "Automatic translation — view original"
LABEL_SELLER = "Translated by the seller"
# numbers (1,200 · 12.5 · 3/4), with an attached unit or currency (2kg, 500ml, KES 1,200, 15%), and codes (SKU-12A,
# XL, A4, iPhone 13, 5G): every such token is carried over unchanged
# a UNIT is one of a closed list (a following ordinary word — "230 per pack" — is not a unit and is translated)
_UNITS = (r"(?:%|(?:kg|g|mg|t|l|ml|cl|m|cm|mm|km|m2|m²|in|ft|pcs|pc|pack|packs|kes|ksh|tzs|ugx|usd|eur|cdf|etb|sos|"
          r"w|kw|v|mah|gb|tb|mb|hz|ghz)\b)")
_TOKEN = re.compile(r"(?:\b[A-Z]{2,4}\s?)?\d[\d,.\/]*(?:\s?" + _UNITS + r")?|\b[A-Z0-9]+(?:[-_][A-Z0-9]+)+\b|"
                    r"\b(?=[A-Z0-9]*\d)[A-Z0-9]{2,}\b|\b[A-Z]{2,3}\b")
_LEGAL = re.compile(r"\b(warrant\w*|guarantee\w*|refund\w*|return polic\w*|returns?\b|liabil\w*|certif\w*|"
                    r"dhamana|garantie|rembourse\w*|dammaanad|ዋስትና)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


class Adapter(Protocol):
    name: str

    def translate(self, text: str, *, source: str, target: str) -> str: ...


class DevFakeAdapter:
    """DEVELOPMENT ONLY: a deterministic stand-in (no external call) — prefixes each segment with the target locale and
    keeps every masked token. Its output is labelled development data."""
    name = "dev-fake-mt"

    def translate(self, text: str, *, source: str, target: str) -> str:
        return f"«{target.lower()}» {text}" if text.strip() else text


class TranslationRefused(ValueError):
    pass


def adapter() -> Optional[Adapter]:
    """The configured adapter: the fake in development / test; none in production (no provider selected)."""
    return None if settings.is_production() else DevFakeAdapter()


def digest(title: str, description: Optional[str]) -> str:
    return hashlib.sha256(f"{title}\x1f{description or ''}".encode()).hexdigest()


def tokens(text: str) -> list[str]:
    return sorted(m.group(0).strip() for m in _TOKEN.finditer(text or "") if m.group(0).strip())


def _translate_text(text: str, ad: Adapter, *, target: str) -> tuple[str, list[str]]:
    """(translated text, sentences kept in the original because they carry a legal / warranty claim)."""
    kept: list[str] = []
    out: list[str] = []
    for sentence in [s for s in _SENTENCE.split(text or "") if s is not None]:
        if not sentence.strip():
            continue
        if _LEGAL.search(sentence):
            kept.append(sentence.strip())
            out.append(sentence.strip())                    # verbatim, in the seller's language
            continue
        found = [m.group(0) for m in _TOKEN.finditer(sentence)]
        masked = sentence
        for i, tok in enumerate(found):
            masked = masked.replace(tok, f"⟪{i}⟫", 1)
        translated = ad.translate(masked, source="und", target=target)
        for i, tok in enumerate(found):
            translated = translated.replace(f"⟪{i}⟫", tok, 1)
        out.append(translated.strip())
    result = " ".join(out)
    if tokens(result) != tokens(" ".join(s for s in _SENTENCE.split(text or "") if s)):
        raise TranslationRefused("a price, quantity, unit or identifier would change")
    return result, kept


def automatic(listing: Listing, locale: str, ad: Optional[Adapter] = None) -> Optional[dict]:
    ad = ad if ad is not None else adapter()
    if ad is None:
        return None
    try:
        title, kept_t = _translate_text(listing.title, ad, target=locale)
        desc, kept_d = _translate_text(listing.description or "", ad, target=locale)
    except TranslationRefused:
        return None
    return {"locale": locale, "title": title, "description": desc or None, "origin": "machine",
            "provider": ad.name, "label": LABEL_AUTOMATIC, "seller_authored": False, "version": None,
            "kept_in_original": kept_t + kept_d, "development_data": ad.name.startswith("dev-")}


def latest_seller(db: Session, listing_id: str, locale: str) -> Optional[ListingTranslation]:
    return (db.query(ListingTranslation).filter(ListingTranslation.listing_id == listing_id,
                                                ListingTranslation.locale == locale)
            .order_by(ListingTranslation.version.desc()).first())


def view(db: Session, listing: Listing, locale: Optional[str], ad: Optional[Adapter] = None) -> dict:
    original = {"title": listing.title, "description": listing.description, "digest": digest(listing.title,
                                                                                             listing.description)}
    out = {"listing_id": listing.id, "original": original, "translation": None, "default_view": "original",
           "stale_seller_translation": False}
    if not locale:
        return out
    seller = latest_seller(db, listing.id, locale)
    if seller is not None and seller.source_digest == original["digest"]:
        out["translation"] = {"locale": locale, "title": seller.title, "description": seller.description,
                              "origin": seller.origin, "label": LABEL_SELLER, "seller_authored": True,
                              "version": seller.version, "kept_in_original": [], "development_data": False}
        out["default_view"] = "translation"
        return out
    out["stale_seller_translation"] = seller is not None
    out["translation"] = automatic(listing, locale, ad)
    return out


def provide(db: Session, listing: Listing, *, locale: str, by: str, title: Optional[str] = None,
            description: Optional[str] = None, approve_automatic: bool = False,
            ad: Optional[Adapter] = None) -> ListingTranslation:
    """The SELLER's translation (its own text, or the current automatic draft it approves): a new version. Its
    numeric / code tokens must equal the original's (a price never differs between languages). Does not commit."""
    if approve_automatic:
        auto = automatic(listing, locale, ad)
        if auto is None:
            raise TranslationRefused("no automatic translation is available to approve")
        if auto["kept_in_original"]:
            raise TranslationRefused("the listing has legal / warranty sentences: write that translation yourself")
        title, description, origin = auto["title"], auto["description"], "seller_approved_machine"
    else:
        origin = "seller"
        if not (title or "").strip():
            raise TranslationRefused("a translation has a title")
    if tokens(f"{title} {description or ''}") != tokens(f"{listing.title} {listing.description or ''}"):
        raise TranslationRefused("prices, quantities, units and identifiers must stay exactly as in the original")
    prev = latest_seller(db, listing.id, locale)
    row = ListingTranslation(listing_id=listing.id, locale=locale, version=(prev.version + 1) if prev else 1,
                             origin=origin, title=title.strip()[:200], description=description,
                             source_digest=digest(listing.title, listing.description), approved_by=by)
    db.add(row)
    db.flush()
    return row
