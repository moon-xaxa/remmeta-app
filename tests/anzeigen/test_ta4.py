"""TA4: Randfälle Schriften, E-Books und SQLite. Selbst gebaute Dateien mit ausgedachten Werten (Canary)."""

from __future__ import annotations

import shutil
import sqlite3
import struct
import zipfile

from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.summary import damage_hints


def _vals(rep, group: str, name: str) -> list[str]:
    return [str(f.value) for f in rep.groups.get(group, []) if f.name == name]


def _names(rep, group: str) -> set[str]:
    return {f.name for f in rep.groups.get(group, [])}


# --- Schriften ---------------------------------------------------------------------------------------------------

def _font(path, family: str, copyright_: str = ""):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({0x41: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0)), pen.lineTo((500, 700)), pen.lineTo((1000, 0)), pen.closePath()
    fb.setupGlyf({".notdef": pen.glyph(), "A": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (1000, 0), "A": (1000, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    names = {"familyName": family, "styleName": "Regular"}
    if copyright_:
        names["copyright"] = copyright_
    fb.setupNameTable(names)
    fb.setupOS2(achVendID="RMCN")
    fb.setupPost()
    fb.save(str(path))
    return fb.font


def test_schrift_kaputt_sammlung_fontforge(tmp_path):
    from fontTools.ttLib import TTCollection, TTFont

    # Namenstabelle zeigt hinter das Dateiende, head zu kurz: der Rest der Schrift wird trotzdem gezeigt
    ok = tmp_path / "ok.ttf"
    _font(ok, "RmCanary")
    raw = bytearray(ok.read_bytes())
    for i in range(struct.unpack(">H", raw[4:6])[0]):
        o = 12 + 16 * i
        if raw[o:o + 4] == b"name":
            raw[o + 8:o + 12] = struct.pack(">I", len(raw) + 5000)
        if raw[o:o + 4] == b"head":
            raw[o + 12:o + 16] = struct.pack(">I", 10)
    bad = tmp_path / "kaputt.ttf"
    bad.write_bytes(raw)
    rep = inspect_path(bad, Options(engines=False))
    assert not rep.errors
    assert _vals(rep, "Schrift", "Umrisse") == ["TrueType (glyf)"]
    assert any("Namenstabelle nicht lesbar" in h for h in damage_hints(rep))

    # Sammlung mit 10 Schriften: 9 und 10 nur mit Namen; neues Copyright gelb
    parts = []
    for i in range(10):
        q = tmp_path / f"s{i}.ttf"
        _font(q, f"RmCanary{i}", "Copyright RM Canary Foundry" if i < 9 else "Copyright rmcanary Zweitfirma")
        parts.append(TTFont(str(q)))
    coll = TTCollection()
    coll.fonts = parts
    ttc = tmp_path / "sammlung.ttc"
    coll.save(str(ttc))
    rep = inspect_path(ttc, Options(engines=False))
    assert _vals(rep, "Schrift", "Schrift 9") == ["RmCanary8"]  # Copyright wie bei den ersten 8: nicht wiederholt
    last = [f for f in rep.groups["Schrift"] if f.name == "Schrift 10"][0]
    assert last.value == "RmCanary9; Copyright rmcanary Zweitfirma" and last.risk == RISK_WARN

    # FontForge unter Linux ohne vollen Namen („,,,“) bzw. mit vollem Namen („Name,,,“)
    for cr, want in (("Created by ,,, with FontForge 2.0 (http://fontforge.sf.net)", []),
                     ("Created by Rm Canary,,, with FontForge 2.0", ["Rm Canary"])):
        p = tmp_path / "ff.ttf"
        _font(p, "RmFF", cr)
        rep = inspect_path(p, Options(engines=False))
        assert _vals(rep, "Schrift: Namenstabelle", "Benutzername (FontForge)") == want


# --- E-Books -----------------------------------------------------------------------------------------------------

_CONT = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
         '<rootfiles>{}</rootfiles></container>')
_RF = '<rootfile full-path="{}" media-type="application/oebps-package+xml"/>'
_OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:1</dc:identifier>
<dc:title>RM Canary Roman</dc:title></metadata>
<manifest><item id="k" href="k.xhtml" media-type="application/xhtml+xml"/>
<item id="a" href="https://tracker.example.org/hoerprobe.mp3" media-type="audio/mpeg"/></manifest>
<spine><itemref idref="k"/></spine></package>"""
_NOVEL = """<html xmlns="http://www.w3.org/1999/xhtml"><body>
<p>Der Kommissar notierte die Bestellnummer des Pakets und hielt das Papier mit dem Wasserzeichen ins Licht.
Sie hatte die Ware gekauft von einem Händler am Markt. The watermark was faint.</p>
<img src="https://pixel.example.org/p.gif?b=1"/></body></html>"""


def _epub(path, files: dict, mimetype: bool = True):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        if mimetype:
            z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        for k, v in files.items():
            z.writestr(k, v)


def test_epub_wasserzeichen_paketdateien_internet(tmp_path):
    # Roman mit „Bestellnummer“, „Wasserzeichen“, „gekauft von“ ohne Kennung: kein Wasserzeichen-Fund.
    # container.xml nennt zuerst eine fehlende Paketdatei; das Buch lädt eine Hörprobe und ein Zählpixel nach.
    p = tmp_path / "roman.epub"
    _epub(p, {"META-INF/container.xml": _CONT.format(_RF.format("alt/fehlt.opf") + _RF.format("OPS/p.opf")),
              "OPS/p.opf": _OPF, "OPS/k.xhtml": _NOVEL})
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors
    assert "Mögliches Wasserzeichen" not in _names(rep, "E-Book: Kauf und Kopierschutz")
    assert _vals(rep, "E-Book: Aufbau", "Paketdatei") == ["OPS/p.opf"]
    assert _vals(rep, "E-Book", "Titel") == ["RM Canary Roman"]
    net = _vals(rep, "E-Book: Aufbau", "Lädt Inhalte aus dem Internet")
    assert "tracker.example.org" in net[0] and "pixel.example.org" in net[1]

    # Schwaches Wort mit Kennung zählt; EPUB ohne mimetype (mit ZIP-Programm neu gepackt) wird erkannt
    q = tmp_path / "gekauft.epub"
    _epub(q, {"META-INF/container.xml": _CONT.format(_RF.format("p.opf")), "p.opf": _OPF,
              "k.xhtml": "<html><body><p>Transaktions-ID: RM7F3A22C199B0</p></body></html>"}, mimetype=False)
    assert detect(q).kind == "epub"
    rep = inspect_path(q, Options(engines=False))
    assert any("RM7F3A22C199B0" in v for v in _vals(rep, "E-Book: Kauf und Kopierschutz", "Mögliches Wasserzeichen"))


def _mobi(path, exth: list[tuple[int, bytes]], count: int | None = None):
    blk = b"".join(struct.pack(">II", t, 8 + len(v)) + v for t, v in exth)
    blk = b"EXTH" + struct.pack(">II", 12 + len(blk), len(exth) if count is None else count) + blk
    rec0 = bytearray(16 + 0xE8)
    struct.pack_into(">HHIHHH", rec0, 0, 2, 0, 100, 1, 4096, 0)
    rec0[16:20] = b"MOBI"
    struct.pack_into(">IIIII", rec0, 20, 0xE8, 2, 65001, 1, 6)
    struct.pack_into(">I", rec0, 128, 0x40)
    struct.pack_into(">II", rec0, 168, 0xFFFFFFFF, 0)
    rec0 += blk
    hdr = bytearray(78)
    hdr[:6] = b"RmTest"
    hdr[60:68] = b"BOOKMOBI"
    struct.pack_into(">H", hdr, 76, 1)
    path.write_bytes(bytes(hdr) + struct.pack(">II", 88, 0) + b"\x00\x00" + bytes(rec0))


def test_mobi_viele_exth_kaputt_kfx(tmp_path):
    p = tmp_path / "viele.mobi"
    _mobi(p, [(100, b"RM Canary")] + [(105, f"Schlagwort {i}".encode()) for i in range(300)])
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors
    assert len(_vals(rep, "Kindle-E-Book (MOBI)", "Schlagwort")) == 25
    assert _vals(rep, "Kindle-E-Book (MOBI)", "Schlagwort: weitere") == ["275 nicht angezeigt"]
    assert not damage_hints(rep)

    q = tmp_path / "kaputt.mobi"
    _mobi(q, [(100, b"RM Canary")], count=500)
    rep = inspect_path(q, Options(engines=False))
    assert _vals(rep, "Kindle-E-Book (MOBI)", "Autor") == ["RM Canary"]
    assert any("EXTH-Kopf nennt 500" in h for h in damage_hints(rep))

    k = tmp_path / "buch.azw"
    k.write_bytes(b"\xeaDRMION\xee" + bytes(200))
    assert detect(k).kind == "kfx"
    rep = inspect_path(k, Options(engines=False))
    assert _vals(rep, "Kindle-E-Book (MOBI)", "Format") == ["KFX mit Kopierschutz (DRMION)"]
    assert not any("Endung" in w for w in rep.warnings) and not damage_hints(rep)


# --- SQLite ------------------------------------------------------------------------------------------------------

def test_sqlite_utf16_seitengroesse_textreste(tmp_path):
    for enc, ps in (("UTF-16be", 4096), ("UTF-8", 65536)):
        p = tmp_path / f"{enc}_{ps}.db"
        con = sqlite3.connect(p)
        con.executescript(f"PRAGMA encoding='{enc}'; PRAGMA page_size={ps}; PRAGMA secure_delete=OFF;"
                          "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT);")
        con.executemany("INSERT INTO t (s) VALUES (?)", [(f"RM Canary Eintrag Nummer {i:04d}",) for i in range(3000)])
        con.commit()
        con.execute("DELETE FROM t WHERE id BETWEEN 50 AND 200")
        con.commit()
        con.close()
        rep = inspect_path(p, Options(engines=False))
        assert not rep.errors
        texts = _vals(rep, "SQLite: gelöschte Reste", "Gelöschter Text")
        assert len(texts) == 40
        # ohne Kopfbyte des Datensatzes davor und ohne Bytes des nächsten Datensatzes dahinter, keine alten
        # Zellzeiger („zuzOz)z“) aus den 64-KB-Seiten; einzelne Reste sind von freien Blöcken angeschnitten
        exact = [t for t in texts if t.startswith("RM Canary Eintrag Nummer ") and len(t) == 29]
        assert len(exact) >= 35 and all(t.startswith(("RM C", "Canary")) for t in texts), texts


def test_sqlite_programme_zeiten_wal_shm(tmp_path):
    # WhatsApp (alte Fassung) mit Sekunden statt Millisekunden; allgemeine Tabellennamen ohne Fehltreffer
    p = tmp_path / "msgstore.db"
    con = sqlite3.connect(p)
    con.executescript("CREATE TABLE messages (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, timestamp INTEGER);"
                      "INSERT INTO messages VALUES (1, 'x', 1714995000), (2, 'y', 1715100000);")
    con.close()
    rep = inspect_path(p, Options(engines=False))
    assert _vals(rep, "SQLite: Inhalte", "Nachrichten")[0].startswith("2 Einträge vom 2024-05-06")
    g = tmp_path / "allgemein.db"
    con = sqlite3.connect(g)
    con.executescript("CREATE TABLE messages (id, body); CREATE TABLE jid (x); CREATE TABLE cookies (k);"
                      "CREATE TABLE meta (k, v); CREATE TABLE autofill (a);")
    con.close()
    assert not _vals(inspect_path(g, Options(engines=False)), "SQLite-Datenbank", "Programm (Vermutung)")

    # WAL mit abgebrochener Änderung (Seiten ausgelagert, aber nicht committet)
    src = tmp_path / "src"
    src.mkdir()
    con = sqlite3.connect(src / "w.db")
    con.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;"
                      "CREATE TABLE n (id INTEGER PRIMARY KEY, s TEXT);")
    con.execute("INSERT INTO n (s) VALUES ('RM Canary gespeichert')")
    con.commit()
    con.execute("PRAGMA cache_size=1")
    con.execute("BEGIN")
    con.executemany("INSERT INTO n (s) VALUES (?)", [(f"RM Canary abgebrochen {i:04d}",) for i in range(400)])
    out = tmp_path / "out"
    out.mkdir()
    for name in ("w.db", "w.db-wal"):
        shutil.copyfile(src / name, out / name)
    con.rollback()
    con.close()
    # WAL-Index (Little Endian, wie auf x86/ARM): 3 Frames gültig, 1 übernommen, 2 Seiten
    hdr = struct.pack("<IIIBBHII", 3007000, 0, 7, 1, 0, 4096, 3, 2) + bytes(24)
    (out / "w.db-shm").write_bytes(hdr + hdr + struct.pack("<I", 1) + bytes(32768 - 100))
    rep = inspect_path(out / "w.db", Options(engines=False))
    assert not rep.errors
    frames = _vals(rep, "SQLite: WAL-Datei", "Frames")[0]
    assert "in 2 abgeschlossenen Änderungen" in frames
    assert _vals(rep, "SQLite: WAL-Datei", "Nicht abgeschlossen")
    aborted = _vals(rep, "SQLite: WAL-Datei", "Text aus abgebrochener Änderung")
    assert aborted and all(t.startswith("RM Canary abgebrochen") for t in aborted)
    assert "Text in der WAL-Datei" not in _names(rep, "SQLite: WAL-Datei") or not any(
        "abgebrochen" in t for t in _vals(rep, "SQLite: WAL-Datei", "Text in der WAL-Datei"))
    assert _vals(rep, "SQLite: WAL-Index (-shm)", "Frames in der WAL-Datei") == [
        "3 gültig, davon 1 schon in die Hauptdatei übernommen"]
    shm = out / "w.db-shm"
    assert detect(shm).kind == "sqlite_shm"
    rep = inspect_path(shm, Options(engines=False))
    assert _vals(rep, "SQLite: WAL-Index (-shm)", "Hauptdatei daneben") == ["w.db"]
