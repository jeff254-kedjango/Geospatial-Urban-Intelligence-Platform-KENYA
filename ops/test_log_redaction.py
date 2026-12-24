"""M17 closure (§10): coordinates in a request line never reach a log line (ops/log_redaction.py), and both service
applications install the filter at import."""
from __future__ import annotations

import logging

from PE.ops import log_redaction as LR


def test_access_log_lines_lose_their_coordinates(caplog):
    LR.install("pe.test.access")
    lg = logging.getLogger("pe.test.access")
    with caplog.at_level(logging.INFO, logger="pe.test.access"):
        lg.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1", "GET",
                "/api/v1/feed?lat=-1.292066&lng=36.821946&radius=5", "1.1", 200)
        lg.info("GET /search?latitude=-1.3&longitude=36.8&q=unga")
    text = caplog.text
    assert "-1.292066" not in text and "36.821946" not in text and "36.8&" not in text
    assert "lat=[redacted]" in text and "longitude=[redacted]" in text and "radius=5" in text and "q=unga" in text


def test_install_is_idempotent():
    LR.install("pe.test.idem")
    LR.install("pe.test.idem")
    assert sum(isinstance(f, LR.CoordinateRedaction) for f in logging.getLogger("pe.test.idem").filters) == 1


def test_both_services_install_it():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for main in ("commerce/main.py", "weespas/main.py"):
        assert "log_redaction.install(" in (root / main).read_text(), main
