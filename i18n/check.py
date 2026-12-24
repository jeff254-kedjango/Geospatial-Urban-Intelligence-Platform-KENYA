"""M17-A — catalogue completeness and the release gate.

    python -m PE.i18n.check            # completeness: every locale has every source key, same placeholders, valid
                                       #   class / status / review records (exit 1 on a finding)
    python -m PE.i18n.check --release  # + the RELEASE GATE: every SHIPPED locale (i18n/shipped.json) has every
                                       #   protected message (security, privacy, financial, legal, contractual)
                                       #   human-reviewed (reviewer + date) — AC-17A-4
"""
from __future__ import annotations

import argparse
import sys

from PE import i18n as I


def findings(*, release: bool) -> list[str]:
    out: list[str] = []
    cats = I.catalogues()
    if I.SOURCE_LOCALE not in cats:
        return [f"the source catalogue {I.SOURCE_LOCALE} is missing"]
    src = cats[I.SOURCE_LOCALE]["messages"]
    for loc, doc in cats.items():
        meta = doc["meta"]
        for k in ("locale", "display_code", "language", "english_name", "flag", "dir", "order"):
            if k not in meta:
                out.append(f"{loc}: meta.{k} missing")
        if meta.get("dir") not in ("ltr", "rtl"):
            out.append(f"{loc}: meta.dir must be ltr or rtl")
        msgs = doc["messages"]
        for key, m in src.items():
            if key not in msgs:
                out.append(f"{loc}: untranslated key {key}")
                continue
            t = msgs[key]
            if t.get("class") != m.get("class"):
                out.append(f"{loc}: {key} class {t.get('class')} differs from the source's {m.get('class')}")
            if I.placeholders(t.get("text", "")) != I.placeholders(m.get("text", "")):
                out.append(f"{loc}: {key} placeholders {sorted(I.placeholders(t.get('text', '')))} differ from "
                           f"the source's {sorted(I.placeholders(m['text']))}")
            if t.get("status") not in I.STATUSES:
                out.append(f"{loc}: {key} status {t.get('status')!r}")
            if t.get("status") == "reviewed" and not (t.get("reviewer") and t.get("reviewed_at")):
                out.append(f"{loc}: {key} is 'reviewed' without a reviewer and a date")
            if loc != I.SOURCE_LOCALE and t.get("status") == "source":
                out.append(f"{loc}: {key} claims status 'source' (only {I.SOURCE_LOCALE} is the source)")
        for key in msgs:
            if key not in src:
                out.append(f"{loc}: key {key} is not in the source catalogue")
        for key, m in src.items():
            if m.get("class") not in I.CLASSES:
                out.append(f"{I.SOURCE_LOCALE}: {key} class {m.get('class')!r}")
    if release:
        for loc in I.shipped():
            if loc not in cats:
                out.append(f"shipped locale {loc} has no catalogue")
                continue
            if cats[loc]["meta"].get("pseudo"):
                out.append(f"shipped locale {loc} is a pseudo-locale")
            if loc == I.SOURCE_LOCALE:
                continue
            from PE.i18n import review as R
            doc = R.ledger(loc)
            for key, m in cats[loc]["messages"].items():
                # M17 closure: the ledger decides (i18n/review.py) — approved at the CURRENT source and text versions,
                # a protected message by a language AND a subject / legal reviewer; test-only approvals never count
                st = R.state(loc, key, doc=doc)
                if m.get("class") in I.PROTECTED and st["state"] != "approved":
                    out.append(f"RELEASE GATE: {loc} {key} ({m['class']}) is {st['state']}, not approved")
                elif m.get("status") == "reviewed" and st["state"] != "approved":
                    out.append(f"RELEASE GATE: {loc} {key} claims 'reviewed' without an approval in the ledger")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.i18n.check")
    ap.add_argument("--release", action="store_true")
    a = ap.parse_args(argv)
    f = findings(release=a.release)
    for line in f:
        print(line)
    print(f"{len(I.catalogues())} catalogues, {len(I.catalogues()[I.SOURCE_LOCALE]['messages'])} source messages, "
          f"{len(f)} finding(s); shipped: {', '.join(I.shipped())}")
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
