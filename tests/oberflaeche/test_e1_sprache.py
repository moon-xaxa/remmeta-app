"""E1/E2: Übersetzung (``remmeta.i18n``), Einstellungen (``core/settings.py``) und Texte der Oberfläche."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

from remmeta import i18n
from remmeta.core import settings
from remmeta.inspect import Options, sections, summary
from remmeta.ui.api import Api
from remmeta.ui.window import build_html

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "uebersetzung"))
import berichte_pruefen  # noqa: E402
import oberflaeche_sammeln  # noqa: E402


@pytest.fixture
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("de")


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("REMMETA_CONFIG_DIR", str(tmp_path / "cfg"))
    yield tmp_path / "cfg" / "settings.json"
    i18n.set_language("de")


@pytest.mark.parametrize("de, en", [
    ("Verrät Standort, Namen und KI-Prompt.", "Reveals location, names and AI prompt."),
    ("Verrät Standort, Namen und Kommentare; eingebettete Dateien zusätzlich Seriennummern.",
     "Reveals location, names and comments; embedded files additionally serial numbers."),
    ("06.05.2024 07:08:09", "2024-05-06 07:08:09"),
    ("47,12340° N, 19,56780° O", "47,12340° N, 19,56780° E"),
    ("5 Einträge entfernt, 3 Teile der Datei", "5 entries removed, 3 file parts"),
    ("Eintrag „Titel“", "Entry “Titel”"),  # Wert in Anführungszeichen stammt aus der Datei
    ("97 B (Verhältnis 1.1 : 1)", "97 B (ratio 1.1 : 1)"),  # Bekanntes am Ende eines unbekannten Textes
    ("1 Objekte, 2 Bilder, 1 verknüpfte Dateien", "1 objects, 2 images, 1 linked files"),
    ("RTF-Objekt (Paket); auch: RTF-Objekt (Paket)", "RTF object (package); also: RTF object (package)"),
    ("Modul1 (Modul, 5 Zeilen), Modul2 (Klasse/Dokument, 8 Zeilen)",
     "Modul1 (Module, 5 lines), Modul2 (class/document, 8 lines)"),
    ("gemischt: 1× Windows (CRLF), 35× Unix/macOS (LF)", "mixed: 1× Windows (CRLF), 35× Unix/macOS (LF)"),
    ("3 Einträgen", "3 Einträgen"),  # kein Treffer mitten im Wort („3 entriesn“)
    ("Modern Art", "Modern Art"),
    ("Müller und Söhne", "Müller und Söhne"),  # Unbekanntes bleibt ganz, nicht halb übersetzt
])
def test_translate(english, de, en):
    assert i18n.tr(de) == en


def test_german_is_unchanged():
    assert i18n.tr("Verrät Standort.") == "Verrät Standort."


def test_file_values_stay(english):
    # Ein Autor namens „Titel“ und ein Feld von ExifTool bleiben, wie sie in der Datei stehen
    assert i18n.tr_value("PDF-Dokument", "Person", "Titel") == "Titel"
    assert i18n.tr_value("ExifTool: XMP", "", "Titel") == "Titel"
    assert i18n.tr_value("Dateityp", "", "JPEG-Bild") == "JPEG image"


def test_names_and_lines(english):
    assert i18n.tr_name("Zuhause: Adresse") == "Zuhause: Address"  # davor steht ein Name aus der Datei
    line = "0x59, 10 B – 10 B, gespeichert, 2024-05-06 09:08:10, UT-Zeit 2024-05-06 07:08:10 UTC, Unix-UID 501"
    assert i18n.tr_value("Struktur", "", line) == \
        "0x59, 10 B – 10 B, stored, 2024-05-06 09:08:10, UT time 2024-05-06 07:08:10 UTC, Unix UID 501"


def test_rare_types_in_english(english, tmp_path):
    """E2b: Berichte seltenerer Dateiarten ohne deutsche Reste (Werte aus der Datei ausgenommen)."""
    (tmp_path / "m.eml").write_bytes(
        b"From: A <a@example.org>\r\nTo: b@example.org\r\nSubject: RMCANARY\r\nDate: Mon, 6 May 2024 07:08:09 +0200\r\n"
        b"Message-ID: <1@example.org>\r\nReceived: from pc (pc [192.0.2.1]) by mx.example.org; Mon, 6 May 2024 07:08:10 +0200"
        b"\r\n\r\nHello\r\n")
    (tmp_path / "t.gpx").write_text(
        '<gpx version="1.1" creator="RMCANARY" xmlns="http://www.topografix.com/GPX/1/1"><trk><name>T</name><trkseg>'
        '<trkpt lat="48.1" lon="11.5"><time>2024-05-06T07:08:09Z</time></trkpt>'
        '<trkpt lat="48.2" lon="11.6"><time>2024-05-06T08:08:09Z</time></trkpt></trkseg></trk></gpx>', encoding="utf-8")
    con = sqlite3.connect(tmp_path / "d.sqlite")
    con.executescript("CREATE TABLE items(id INTEGER PRIMARY KEY, title TEXT); INSERT INTO items(title) VALUES ('x');")
    con.close()
    for name in ("m.eml", "t.gpx", "d.sqlite"):
        rep = json.loads(Api(Options(engines=False)).inspect(str(tmp_path / name)))["report"]
        rest = berichte_pruefen.leftovers(rep)
        assert rest == [], name


def test_report_in_english(english, canary_png):
    rep = json.loads(Api().inspect(str(canary_png)))["report"]
    assert rep["label"] == "PNG image"
    assert rep["summary"]["verdict"].startswith("Reveals ")
    assert "Datei" in rep["groups"] and any(s["title"] == "File" for s in rep["sections"])  # Schlüssel bleiben deutsch
    assert "RMCANARY_AUTHOR_Max_Mustermann" in json.dumps(rep)


def test_catalogs_complete():
    """Alle Texte der Oberfläche und alle festen Bezeichnungen der Zusammenfassung sind übersetzt."""
    ui = i18n.ui_catalog()
    assert [x for x in oberflaeche_sammeln.used() if x not in ui] == []
    en = json.loads((Path(i18n.__file__).parent / "en.json").read_text(encoding="utf-8"))
    assert [x for x in (*summary._CATEGORY_ORDER, *sections.TITLES.values()) if x not in en] == []
    holes = lambda s: set(re.findall(r"\{(\w+)", s))  # noqa: E731
    assert [k for k, v in (en | ui).items() if holes(k) != holes(v)] == []


def test_settings_roundtrip(config):
    assert settings.load() == {"language": "system", "theme": "system", "backup": "on"}
    res = Api().settings_set({"language": "en", "theme": "dark", "fremd": "x"})
    assert res["lang"] == "en" and i18n.language() == "en"
    assert json.loads(config.read_text(encoding="utf-8")) == {"language": "en", "theme": "dark", "backup": "on"}
    config.write_text('{"language": "en", "theme": "dark"}', encoding="utf-8")  # aus 0.1.2, noch ohne Sicherung
    assert settings.load()["backup"] == "on"
    assert Api().settings_set({"theme": "rosa"})["theme"] == "dark"  # ungültig: bleibt
    config.write_text("kaputt", encoding="utf-8")
    assert settings.load() == settings.DEFAULTS


def test_page_has_settings():
    html = build_html()
    assert 'id="settings"' in html and "__REMMETA_SETTINGS__" in html.split("</head>")[0]
    assert ':root[data-theme="dark"]' in html


def test_linux_window_without_system_library(monkeypatch, capsys):
    """Fehlt dem System eine Bibliothek für Qt, kommt eine verständliche Meldung statt eines Absturzes."""
    from remmeta.cli import main

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("PYWEBVIEW_GUI", "qt")
    monkeypatch.setitem(__import__("sys").modules, "PySide6", None)  # wie ein gescheiterter Import
    assert main(["app"]) == 1
    assert "eine Bibliothek fehlt" in capsys.readouterr().err
