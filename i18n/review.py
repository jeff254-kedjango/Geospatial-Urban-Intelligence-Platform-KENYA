"""M17 closure (2026-12-24, assignment §9) — the translation REVIEW LEDGER and lifecycle.

    i18n/reviews/<locale>.json   {"locale": "...", "entries": {"<key>": [event, event, …]}}   (append-only history)

An event: {"event": "drafted" | "submitted" | "approved" | "rejected", "role": "language" | "subject" (approvals /
rejections), "reviewer", "origin" (machine | human | seller — drafts), "at", "source_version", "text_version",
"test_only", "note"}. ``source_version`` / ``text_version`` are content digests of the SOURCE message (text + class)
and of the locale's text at the time of the event — an approval covers exactly that pair.

THE STATE of (locale, key), computed — never stored:
    draft           no event for the current text, or a machine draft (machine drafts stay drafts until a PERSON
                    approves them)
    review_pending  submitted for review at the current versions, not yet decided
    approved        approved at the current versions: by a LANGUAGE reviewer; a PROTECTED message (security, privacy,
                    financial, legal, contractual) also by a SUBJECT / LEGAL reviewer — a different person
    rejected        the latest decision at the current versions is a rejection
    superseded      approved once, but the source message or the translation changed since (the approval does not
                    carry over) — shown as the approved ENGLISH fallback until re-approved

TEST-ONLY reviewers (an isolated test run: ``test_mode``) are accepted only there — never in a production render or a
release gate. Engineering records no approval by a real reviewer: designating language / subject reviewers is the
Owner's decision (owner-decision register, OD-40 / OD-40); the ledger ships with machine drafts only.

    python -m PE.i18n.review status   [--locale sw-TZ]       # state per message
    python -m PE.i18n.review coverage                        # per locale × interface × class: counts by state
    python -m PE.i18n.review submit   --locale L --key K --by NAME
    python -m PE.i18n.review approve  --locale L --key K --by NAME --role language|subject [--test-only]
    python -m PE.i18n.review reject   --locale L --key K --by NAME --role language|subject --note TEXT
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

from PE import i18n as I

REVIEWS = I.ROOT / "reviews"
STATES = ("draft", "review_pending", "approved", "rejected", "superseded")
EVENTS = ("drafted", "submitted", "approved", "rejected")
ROLES = ("language", "subject")
MACHINE_ORIGINS = ("machine", "engineering")


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def source_version(key: str) -> str:
    m = I.catalogues()[I.SOURCE_LOCALE]["messages"][key]
    return _digest(m["text"], m.get("class", "general"))


def text_version(locale: str, key: str) -> Optional[str]:
    m = I.catalogues().get(locale, {}).get("messages", {}).get(key)
    return None if m is None else _digest(m["text"])


def test_mode(env=None) -> bool:
    env = os.environ if env is None else env
    prod = (env.get("APP_ENV") or "").strip().lower().startswith("prod")
    return env.get("PE_I18N_TEST_MODE") == "1" and not prod


def ledger(locale: str, root: Optional[Path] = None) -> dict:
    p = (root or REVIEWS) / f"{locale}.json"
    if not p.is_file():
        return {"locale": locale, "entries": {}}
    return json.loads(p.read_text(encoding="utf-8"))


def _save(doc: dict, root: Optional[Path] = None) -> None:
    d = root or REVIEWS
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{doc['locale']}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                                             encoding="utf-8")


def record(locale: str, key: str, event: str, *, by: str, role: Optional[str] = None, origin: str = "human",
           note: str = "", test_only: bool = False, root: Optional[Path] = None, at: Optional[str] = None) -> dict:
    """Append ONE event (history is never rewritten). Refused: an approval by a machine / engineering origin, an
    unknown role, a reviewer in both roles of the same versions, a decision without a reviewer."""
    if locale == I.SOURCE_LOCALE:
        raise ValueError("the source locale is not reviewed as a translation")
    if event not in EVENTS:
        raise ValueError(f"event must be one of {', '.join(EVENTS)}")
    if key not in I.catalogues()[I.SOURCE_LOCALE]["messages"]:
        raise ValueError(f"unknown message {key}")
    if not (by or "").strip():
        raise ValueError("every event names who recorded it")
    if event in ("approved", "rejected"):
        if role not in ROLES:
            raise ValueError(f"a decision names its role ({', '.join(ROLES)})")
        if by.strip().lower() in MACHINE_ORIGINS or origin in MACHINE_ORIGINS:
            raise ValueError("a machine never approves or rejects a translation")
    doc = ledger(locale, root)
    sv, tv = source_version(key), text_version(locale, key)
    history = doc["entries"].setdefault(key, [])
    if event == "approved":
        for e in history:
            if e["event"] == "approved" and e["reviewer"] == by.strip() and e.get("role") != role \
                    and (e["source_version"], e["text_version"]) == (sv, tv):
                raise ValueError("the language reviewer and the subject reviewer are different people")
    history.append({"event": event, "role": role, "reviewer": by.strip(), "origin": origin, "note": note.strip()[:500],
                    "test_only": bool(test_only), "source_version": sv, "text_version": tv,
                    "at": at or time.strftime("%Y-%m-%d", time.gmtime())})
    _save(doc, root)
    return history[-1]


def state(locale: str, key: str, *, accept_test_only: bool = False, root: Optional[Path] = None,
          doc: Optional[dict] = None) -> dict:
    """{"state", "approval_version", "approvals": [...], "why"}."""
    if locale == I.SOURCE_LOCALE:
        return {"state": "approved", "approval_version": source_version(key), "approvals": [], "why": "source"}
    cls = I.catalogues()[I.SOURCE_LOCALE]["messages"][key].get("class", "general")
    sv, tv = source_version(key), text_version(locale, key)
    history = (doc or ledger(locale, root))["entries"].get(key, [])
    valid = [e for e in history if accept_test_only or not e.get("test_only")]
    current = [e for e in valid if (e["source_version"], e["text_version"]) == (sv, tv)]
    decisions = [e for e in current if e["event"] in ("approved", "rejected")]
    if decisions and decisions[-1]["event"] == "rejected":
        return {"state": "rejected", "approval_version": None, "approvals": [], "why": decisions[-1].get("note", "")}
    approvals = [e for e in current if e["event"] == "approved"]
    by_role = {r: {e["reviewer"] for e in approvals if e.get("role") == r} for r in ROLES}
    needed = ("language", "subject") if cls in I.PROTECTED else ("language",)
    if all(by_role[r] for r in needed) and not (cls in I.PROTECTED and by_role["language"] == by_role["subject"]
                                                 and len(by_role["language"]) == 1):
        av = _digest(sv, tv or "", *sorted(f"{e['role']}:{e['reviewer']}:{e['at']}" for e in approvals))
        return {"state": "approved", "approval_version": av, "approvals": approvals, "why": ""}
    if any(e["event"] == "approved" for e in valid) and not approvals:
        return {"state": "superseded", "approval_version": None, "approvals": [],
                "why": "the source or the translation changed since its approval"}
    if any(e["event"] == "submitted" for e in current) or approvals:
        missing = [r for r in needed if not by_role[r]]
        return {"state": "review_pending", "approval_version": None, "approvals": approvals,
                "why": "awaiting " + " and ".join(f"the {r} reviewer" for r in missing) if missing else ""}
    return {"state": "draft", "approval_version": None, "approvals": [],
            "why": "a draft (machine drafts stay drafts until a person approves them)"}


def interface_of(key: str) -> str:
    """The interface / workflow a message belongs to: its key's first segment (lang., location., otp., receipt. …)."""
    return key.split(".", 1)[0]


def coverage(*, accept_test_only: bool = False, root: Optional[Path] = None) -> dict:
    """{locale: {interface: {class: {state: count}}}} for every non-source, non-pseudo catalogue."""
    out: dict = {}
    src = I.catalogues()[I.SOURCE_LOCALE]["messages"]
    for loc, cat in I.catalogues().items():
        if loc == I.SOURCE_LOCALE or cat["meta"].get("pseudo"):
            continue
        doc = ledger(loc, root)
        for key, m in src.items():
            st = state(loc, key, accept_test_only=accept_test_only, doc=doc)["state"]
            cell = out.setdefault(loc, {}).setdefault(interface_of(key), {}).setdefault(m.get("class", "general"), {})
            cell[st] = cell.get(st, 0) + 1
    return out


def presentable(locale: str, key: str, *, production: bool, accept_test_only: bool = False,
                root: Optional[Path] = None) -> bool:
    """Whether the locale's text may be presented: in production only an APPROVED translation (otherwise the approved
    English source is shown); in development every draft (labelled unreviewed by the interface)."""
    if locale == I.SOURCE_LOCALE or not production:
        return True
    return state(locale, key, accept_test_only=accept_test_only, root=root)["state"] == "approved"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.i18n.review", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--locale")
    sub.add_parser("coverage")
    for name in ("submit", "approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("--locale", required=True)
        p.add_argument("--key", required=True)
        p.add_argument("--by", required=True)
        p.add_argument("--note", default="")
        if name != "submit":
            p.add_argument("--role", required=True, choices=ROLES)
        if name == "approve":
            p.add_argument("--test-only", action="store_true")
    a = ap.parse_args(argv)
    tm = test_mode()
    if a.cmd == "status":
        locs = [a.locale] if a.locale else [x for x, c in I.catalogues().items()
                                            if x != I.SOURCE_LOCALE and not c["meta"].get("pseudo")]
        for loc in locs:
            for key in I.catalogues()[I.SOURCE_LOCALE]["messages"]:
                s = state(loc, key, accept_test_only=tm)
                print(f"{loc}\t{key}\t{s['state']}\t{s['why']}")
        return 0
    if a.cmd == "coverage":
        print(json.dumps(coverage(accept_test_only=tm), indent=1, sort_keys=True))
        return 0
    if getattr(a, "test_only", False) and not tm:
        print("refused: a test-only approval is recorded only in an isolated test run (PE_I18N_TEST_MODE=1)",
              file=sys.stderr)
        return 2
    event = {"submit": "submitted", "approve": "approved", "reject": "rejected"}[a.cmd]
    try:
        record(a.locale, a.key, event, by=a.by, role=getattr(a, "role", None), note=a.note,
               test_only=getattr(a, "test_only", False))
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(state(a.locale, a.key, accept_test_only=tm)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
