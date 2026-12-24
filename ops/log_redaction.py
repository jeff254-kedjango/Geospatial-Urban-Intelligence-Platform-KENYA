"""M17 closure (2026-12-24, assignment §10) — no precise coordinates in log lines.

``CoordinateRedaction`` is a logging filter for the HTTP ACCESS LOG (uvicorn.access) of every service: a request line
that carries a position in its query string (``lat=… / lng=… / lon=… / latitude=… / longitude=…``) is logged with the
value replaced by ``[redacted]``. The proximity routes keep their GET contract (the web client already coarsens to
~1.1 km before a position enters a URL); the server logs nothing positional at all. ``install()`` attaches it once.
"""
from __future__ import annotations

import logging
import re

_COORD = re.compile(r"(?i)\b(lat|lng|lon|latitude|longitude)=(-?[\d.]+)")


def redact(text: str) -> str:
    return _COORD.sub(lambda m: f"{m.group(1)}=[redacted]", text)


class CoordinateRedaction(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        return True


def install(*names: str) -> None:
    for name in names or ("uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, CoordinateRedaction) for f in lg.filters):
            lg.addFilter(CoordinateRedaction())
