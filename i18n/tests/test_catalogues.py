"""M17-A — the shared catalogues (i18n/): completeness, the release gate, locales from files, plurals.

    CAT-1  every catalogue has every source key, the same placeholders and class, valid status / review records
           (AC-17A-3's catalogue half: 0 untranslated keys)
    CAT-2  the five initial locales are exactly the Owner's table (flag, display code, language name — Amharic, never
           "Ethiopian"); the pseudo-locale is test-only
    CAT-3  the RELEASE GATE refuses a shipped locale with an unreviewed protected message (AC-17A-4); the source
           ships; a reviewed record needs reviewer + date
    CAT-4  a sixth locale is added with a catalogue FILE only (AC-17A-8): no code change, it appears in the list
    CAT-5  plurals on a fixed table per locale (AC-17A-5, server side); placeholders filled; unknown locale → source
    CAT-6  production never returns an unreviewed protected translation; a locale is never inferred
"""
from __future__ import annotations

import json
import shutil

import pytest

from PE import i18n as I
from PE.i18n import check as C


def test_cat1_complete_and_consistent():
    assert C.findings(release=False) == []


def test_cat2_the_five_locales_are_the_owners_table():
    cats = I.catalogues()
    real = {k: v["meta"] for k, v in cats.items() if not v["meta"].get("pseudo")}
    assert {k: (m["flag"], m["display_code"], m["language"]) for k, m in real.items()} == {
        "en-KE": ("🇰🇪", "ENG-KE", "English"), "sw-TZ": ("🇹🇿", "SWA-TZ", "Kiswahili"),
        "fr-CD": ("🇨🇩", "FR-CD", "Français"), "so-SO": ("🇸🇴", "SOM-SO", "Soomaali"),
        "am-ET": ("🇪🇹", "AMH-ET", "Amharic — አማርኛ")}
    assert "Ethiopian" not in json.dumps(real, ensure_ascii=False) and "Amhara" not in json.dumps(real, ensure_ascii=False)
    assert [k for k, v in cats.items() if v["meta"].get("pseudo")] == ["en-XA"]


def test_cat3_the_release_gate_refuses_unreviewed_protected_text(monkeypatch):
    assert C.findings(release=True) == []                       # today: only the source ships
    monkeypatch.setattr(I, "shipped", lambda: ["en-KE", "sw-TZ"])
    gate = C.findings(release=True)
    protected = [k for k, m in I.catalogues()["en-KE"]["messages"].items() if m["class"] in I.PROTECTED]
    assert sorted(f.split()[3] for f in gate) == sorted(protected) and all("RELEASE GATE: sw-TZ" in f for f in gate)
    monkeypatch.setattr(I, "shipped", lambda: ["en-KE", "en-XA"])
    assert any("pseudo-locale" in f for f in C.findings(release=True))


def test_cat4_a_sixth_locale_is_a_catalogue_file_only(tmp_path, monkeypatch):
    cats = tmp_path / "catalogues"
    shutil.copytree(I.CATALOGUES, cats)
    doc = json.loads((cats / "en-KE.json").read_text(encoding="utf-8"))
    doc["meta"].update(locale="rn-BI", display_code="RUN-BI", language="Ikirundi", english_name="Kirundi", flag="🇧🇮",
                       order=6)
    for m in doc["messages"].values():
        m["status"] = "machine"
    (cats / "rn-BI.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(I, "CATALOGUES", cats)
    I.catalogues.cache_clear()
    try:
        assert "rn-BI" in I.catalogues() and C.findings(release=False) == []
        assert I.t("lang.selector.label", "rn-BI") == "Language"
    finally:
        I.catalogues.cache_clear()


@pytest.mark.parametrize("locale,n,expected", [
    ("en-KE", 0, "0 results"), ("en-KE", 1, "1 result"), ("en-KE", 2, "2 results"),
    ("fr-CD", 0, "0 résultat"), ("fr-CD", 1, "1 résultat"), ("fr-CD", 2, "2 résultats"),
    ("sw-TZ", 1, "tokeo 1"), ("sw-TZ", 3, "matokeo 3"),
    ("am-ET", 1, "1 ውጤት"), ("am-ET", 4, "4 ውጤቶች"),
    ("so-SO", 1, "1 natiijo"), ("so-SO", 9, "9 natiijo"),
])
def test_cat5_plurals_on_a_fixed_table(locale, n, expected):
    assert I.t("search.results.count", locale, count=n) == expected


def test_cat6_production_never_returns_an_unreviewed_protected_translation_and_never_infers():
    assert I.t("location.notice.vpn", "sw-TZ") != I.t("location.notice.vpn", "en-KE")
    assert I.t("location.notice.vpn", "sw-TZ", production=True) == I.t("location.notice.vpn", "en-KE")
    assert I.t("lang.selector.label", "sw-TZ", production=True) == "Language"   # not shipped → source
    assert I.resolve_locale(None, production=False) == I.resolve_locale("xx-YY", production=False) == "en-KE"
