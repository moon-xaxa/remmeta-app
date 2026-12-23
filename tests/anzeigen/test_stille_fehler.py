"""Was sich nicht lesen lässt, steht als Hinweis im Bericht; der Rest wird weiter gezeigt."""

from __future__ import annotations

import plistlib
import sqlite3
import zipfile
from pathlib import Path

import fixtures_v4 as V4
import fixtures_v5 as V5
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.ttLib import TTFont

from remmeta import i18n
from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import AnalyzerResult

UNREAD = "nicht lesbar, daher nicht untersucht: "


def _report(path: Path):
    r = inspect_path(path, Options(engines=False))
    assert not r.errors, r.errors
    return r


def _unread(report) -> list[str]:
    return [str(f.value) for fs in report.groups.values() for f in fs
            if f.name == "Hinweis" and str(f.value).startswith(UNREAD)]


def _break_entry(path: Path, name: str) -> Path:
    """Gepackte Daten eines ZIP-Eintrags zerstören; Verzeichnis und übrige Einträge bleiben heil."""
    with zipfile.ZipFile(path) as zf:
        zi = zf.getinfo(name)
    data = bytearray(path.read_bytes())
    start = zi.header_offset + 30 + int.from_bytes(data[zi.header_offset + 26:zi.header_offset + 28], "little") + \
        int.from_bytes(data[zi.header_offset + 28:zi.header_offset + 30], "little")
    data[start:start + zi.compress_size] = b"\xff" * zi.compress_size
    path.write_bytes(data)
    return path


def test_unread_text(monkeypatch) -> None:
    r = AnalyzerResult()
    r.unread("G", [])
    assert not r.groups
    r.unread("G", ["a", "a", "b", "c", "d", "e", "f", "g"])
    assert r.groups["G"][0].value == UNREAD + "a, b, c, d, e … (+2)"
    monkeypatch.setattr(i18n, "_lang", "en")
    assert i18n.tr(UNREAD + "Kommentar") == "not readable, therefore not examined: Comment"


@pytest.mark.parametrize("build, name, part, kept", [
    (V4.docx_full, "a.docx", "word/comments.xml", "Vorlage"),
    (V4.odt_full, "a.odt", "settings.xml", ""),
    (V5.iwork, "a.pages", "Metadata/BuildVersionHistory.plist", "Dokument-ID"),
])
def test_broken_part_of_document(tmp_path, build, name, part, kept) -> None:
    assert not _unread(_report(build(tmp_path / ("heil_" + name))))
    r = _report(_break_entry(build(tmp_path / name), part))
    assert any(part in x for x in _unread(r))
    assert not kept or any(kept in f.name or kept in str(f.value) for fs in r.groups.values() for f in fs)


def test_broken_content_types_still_detected(tmp_path) -> None:
    """Früher brach „Anzeigen“ hier ganz ab (zlib.error)."""
    p = _break_entry(V4.docx_full(tmp_path / "a.docx"), "[Content_Types].xml")
    assert detect(p).kind == "docx"
    assert any("[Content_Types].xml" in x for x in _unread(_report(p)))


def test_font_tables(tmp_path) -> None:
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    fb.setupGlyf({n: _empty_glyph() for n in (".notdef", "A")})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (500, 0)})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "RMCANARY", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    ok = tmp_path / "ok.ttf"
    fb.save(ok)
    assert not _unread(_report(ok))
    broken = tmp_path / "kaputt.ttf"
    data = bytearray(ok.read_bytes())
    with TTFont(ok, lazy=True) as f:
        for tag in ("OS/2", "cmap"):
            e = f.reader.tables[tag]
            data[e.offset:e.offset + e.length] = b"\xff" * e.length
    broken.write_bytes(data)
    r = _report(broken)
    assert any("OS/2" in x or "cmap" in x for x in _unread(r))
    assert any("RMCANARY" in str(f.value) for fs in r.groups.values() for f in fs)


def _empty_glyph():
    from fontTools.ttLib.tables._g_l_y_f import Glyph

    return Glyph()


def test_hidden_slide_of_large_part(tmp_path) -> None:
    """Folien über 4 KB wurden still übersprungen."""
    p = tmp_path / "a.pptx"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("ppt/presentation.xml", "<p/>")
        zf.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="p" show="0">' + "<p:x/>" * 2000 + "</p:sld>")
    assert "Folie 1" in [str(f.value) for f in _report(p).groups["Office-Dokument"]]


def test_unreadable_pieces_elsewhere(tmp_path) -> None:
    prov = tmp_path / "a.mobileprovision"
    prov.write_bytes(b"\x30\x82<?xml version='1.0'?><plist><dict><key>Name</dict></plist>")
    assert UNREAD + "plist" in _unread(_report(prov))

    aae = tmp_path / "a.aae"
    aae.write_bytes(plistlib.dumps({"adjustmentData": b"RMCANARY eigenes Format", "adjustmentFormatIdentifier": "x"}))
    r = _report(aae)
    assert not _unread(r) and "nicht ausgewertet" in str(r.field("plist-Inhalt", "Bearbeitungsdaten").value)


def test_mail_header_that_cannot_be_parsed(monkeypatch) -> None:
    import email
    import email.policy

    from remmeta.inspect.special import mail

    msg = email.message_from_bytes(b"From: Eva <eva@example.org>\n\nx", policy=email.policy.default)

    def broken(self, name):
        raise IndexError("string index out of range")

    monkeypatch.setattr(type(msg), "get_all", broken)
    assert mail._all(msg, "From") == ["Eva <eva@example.org>"]


def test_sqlite_table_that_cannot_be_read(tmp_path) -> None:
    p = tmp_path / "a.db"
    con = sqlite3.connect(p)
    con.execute("PRAGMA page_size=1024")
    con.execute("CREATE TABLE gut (t TEXT)")
    con.execute("CREATE TABLE schlecht (t TEXT)")
    con.execute("INSERT INTO gut VALUES ('rmcanary@example.org')")
    con.executemany("INSERT INTO schlecht VALUES (?)", [("x" * 400,)] * 40)
    con.commit()
    root = con.execute("SELECT rootpage FROM sqlite_master WHERE name='schlecht'").fetchone()[0]
    con.close()
    data = bytearray(p.read_bytes())
    data[(root - 1) * 1024:root * 1024] = b"\xff" * 1024
    p.write_bytes(data)
    r = _report(p)
    assert UNREAD + "schlecht" in _unread(r)
    assert any("rmcanary@example.org" in str(f.value) for fs in r.groups.values() for f in fs)
