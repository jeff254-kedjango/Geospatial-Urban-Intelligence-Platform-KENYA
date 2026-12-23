"""M17-A4 — server-side messages in the RECIPIENT's chosen language (users.preferred_locale), from the shared catalogue
(i18n/). In production a protected message (financial, legal, contractual, privacy, security) is sent only in a
human-reviewed translation; otherwise the source text (en-KE) is sent — never an unreviewed protected text. The
language is never inferred (no IP, location, SIM or nationality)."""
from __future__ import annotations

from typing import Optional

from PE.weespas.core.config import settings


def production() -> bool:
    return (settings.app_env or "").strip().lower() not in {"development", "test"}


def text(key: str, locale: Optional[str], **vars) -> str:
    from PE import i18n
    return i18n.t(key, locale, production=production(), **vars)


def locale_of(db, user_id: str) -> Optional[str]:
    """The language this person chose, or None (the default)."""
    from PE.weespas.models.user import User
    row = db.query(User.preferred_locale).filter(User.id == str(user_id)).first()
    return row[0] if row else None
