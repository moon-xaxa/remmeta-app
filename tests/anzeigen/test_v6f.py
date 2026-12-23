"""V6f: Schriften (TTF/WOFF) und E-Books (EPUB, MOBI). Selbst gebaute Dateien mit ausgedachten Werten (Canary)."""

from __future__ import annotations

import base64
import json
import struct
import zipfile

from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN


def _vals(rep, group: str) -> dict[str, list]:
    out: dict[str, list] = {}
    for f in rep.groups.get(group, []):
        out.setdefault(f.name, []).append(f)
    return out


def _font(path, flavor=None, meta: bytes | None = None):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import newTable

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({0x41: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0)), pen.lineTo((500, 700)), pen.lineTo((1000, 0)), pen.closePath()
    glyph = pen.glyph()
    fb.setupGlyf({".notdef": glyph, "A": glyph})
    fb.setupHorizontalMetrics({".notdef": (1000, 0), "A": (1000, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "RmCanary Sans", "styleName": "Regular",
                       "copyright": "Created by rmcanaryuser with FontForge 2.0 (http://fontforge.sf.net)",
                       "uniqueFontIdentifier": "FontForge 2.0 : RmCanary Sans : 7-5-2024",
                       "version": "Version 1.000;ttfautohint (v1.8.4)", "designer": "RM Canary Designer"})
    fb.setupOS2(achVendID="PfEd", fsType=4)
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000, created=3797919000, modified=3798036000)  # 2024-05-07 09:30 / 2024-05-08 18:00
    fftm = newTable("FFTM")
    fftm.version, fftm.FFTimeStamp, fftm.sourceCreated, fftm.sourceModified = 1, 3700000000, 3797919000, 3798036000
    fb.font["FFTM"] = fftm
    if flavor:
        fb.font.flavor = flavor
        if meta:
            from fontTools.ttLib.woff2 import WOFFFlavorData
            fb.font.flavorData = WOFFFlavorData()
            fb.font.flavorData.metaData = meta
    fb.save(str(path))


def test_ttf_und_woff(tmp_path):
    p = tmp_path / "canary.ttf"
    _font(p)
    assert detect(p).kind == "ttf"
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors
    g = _vals(rep, "Schrift")
    n = _vals(rep, "Schrift: Namenstabelle")
    assert n["Benutzername (FontForge)"][0].value == "rmcanaryuser"
    assert n["Benutzername (FontForge)"][0].risk == RISK_WARN
    assert n["Gestaltung (Designer)"][0].value == "RM Canary Designer"
    assert g["Erstellt"][0].value.startswith("2024-05-07")
    assert g["Erstellt (laut Kennung)"][0].value == "2024-05-07"
    assert g["Erstellt (FontForge)"][0].value.startswith("2024-05-07")
    assert g["Einbetten erlaubt"][0].value == "Vorschau und Druck"
    tools = [f.value for f in g["Erstellt mit (Vermutung)"]]
    assert "FontForge 2.0" in tools and "ttfautohint 1.8.4" in tools
    assert "PfEd" in g["Hersteller-Kennung (OS/2)"][0].value

    w = tmp_path / "canary.woff"
    meta = (b'<?xml version="1.0"?><metadata version="1.0"><vendor name="RM Canary Foundry"/>'
            b'<licensee name="RM Canary Webshop GmbH"/></metadata>')
    _font(w, flavor="woff", meta=meta)
    assert detect(w).kind == "woff"
    rep = inspect_path(w, Options(engines=False))
    assert not rep.errors
    wm = _vals(rep, "Schrift: WOFF-Metadaten")
    assert wm["Lizenznehmer"][0].value == "RM Canary Webshop GmbH" and wm["Lizenznehmer"][0].risk == RISK_WARN
    assert _vals(rep, "Schrift")["Web-Schrift"][0].value.startswith("WOFF 1")


OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid_id" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>Das Canary-Buch</dc:title>
    <dc:creator opf:role="aut" opf:file-as="Canary, Rm">Rm Canary</dc:creator>
    <dc:contributor opf:file-as="calibre" opf:role="bkp">calibre (7.4.0) [https://calibre-ebook.com]</dc:contributor>
    <dc:publisher>Canary Verlag</dc:publisher>
    <dc:date>2024-05-06T22:00:00+00:00</dc:date>
    <dc:identifier opf:scheme="calibre" id="calibre_id">0f3c1a52-1111-4222-8333-944455556666</dc:identifier>
    <dc:identifier opf:scheme="uuid" id="uuid_id">a1b2c3d4-0000-4000-8000-000000000001</dc:identifier>
    <dc:identifier opf:scheme="ISBN">9783000000000</dc:identifier>
    <dc:language>de</dc:language>
    <meta name="calibre:timestamp" content="2024-05-07T08:15:00.123456+00:00"/>
    <meta name="calibre:rating" content="8"/>
    <meta name="calibre:user_metadata:#gelesen" content='{"name": "Gelesen", "#value#": "rmcanary-notiz"}'/>
    <meta name="cover" content="cover"/>
  </metadata>
  <manifest>
    <item id="t" href="text/kap1.xhtml" media-type="application/xhtml+xml"/>
    <item id="cover" href="cover.jpg" media-type="image/jpeg"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="t"/></spine>
</package>"""

XHTML = """<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>K</title>
</head><body><p class="calibre1">Text.</p><p style="font-size:2pt">Dieses E-Book ist lizenziert für rmcanary@example.org,
Transaktions-ID 4711</p></body></html>"""


def test_epub_calibre_und_kaufdaten(tmp_path):
    p = tmp_path / "buch.epub"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                   'full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/text/kap1.xhtml", XHTML)
        z.writestr("OEBPS/toc.ncx", '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><head>'
                   '<meta name="dtb:uid" content="a1b2c3d4-0000-4000-8000-000000000001"/></head></ncx>')
        z.writestr("META-INF/rights.xml", '<adept:rights xmlns:adept="http://ns.adobe.com/adept"><adept:licenseToken>'
                   '<adept:user>urn:uuid:99999999-aaaa-4bbb-8ccc-dddddddddddd</adept:user>'
                   '<adept:operatorURL>https://acs.example.com/fulfillment</adept:operatorURL>'
                   '</adept:licenseToken></adept:rights>')
        marks = [{"title": "Lieblingsstelle rmcanary", "pos_type": "epubcfi", "pos": "epubcfi(/6/2)"}]
        z.writestr("META-INF/calibre_bookmarks.txt",
                   "encoding=json+base64:\n" + base64.b64encode(json.dumps(marks).encode()).decode())
    assert detect(p).kind == "epub"
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors
    e = _vals(rep, "E-Book")
    assert e["Autor"][0].value.startswith("Rm Canary") and e["Autor"][0].risk == RISK_WARN
    assert "Calibre 7.4.0" in [f.value for f in e["Erstellt/bearbeitet mit (Vermutung)"]]
    c = _vals(rep, "E-Book: Calibre")
    assert c["Calibre-Buchkennung"][0].value.startswith("0f3c1a52")
    assert c["In die Calibre-Bibliothek aufgenommen"][0].value.startswith("2024-05-07")
    assert c["Eigene Spalte „Gelesen“"][0].value == "rmcanary-notiz"
    assert "Lieblingsstelle rmcanary" in c["Lesezeichen"][0].value
    b = _vals(rep, "E-Book: Kauf und Kopierschutz")
    assert b["Adobe-Konto des Käufers"][0].value.startswith("urn:uuid:9999")
    assert any("rmcanary@example.org" in f.value for f in b["Mögliches Wasserzeichen"])
    t = _vals(rep, "E-Book: Aufbau")
    assert "cover.jpg" in t["Fehlende Dateien"][0].value


def _mobi(path):
    enc = "utf-8"
    title = "Das Canary-Buch".encode(enc)

    def exth(t, v: bytes):
        return struct.pack(">II", t, len(v) + 8) + v

    recs = [exth(100, "Rm Canary".encode()), exth(108, b"calibre (7.4.0) [https://calibre-ebook.com]"),
            exth(112, b"calibre:0f3c1a52-1111-4222-8333-944455556666"), exth(113, b"B0CANARY01"),
            exth(501, b"PDOC"), exth(204, struct.pack(">I", 201)), exth(205, struct.pack(">I", 2)),
            exth(206, struct.pack(">I", 9)), exth(207, struct.pack(">I", 1028)), exth(208, b"rmcanary-wz-1234"),
            exth(9999, b"unbekannt")]
    exth_block = b"EXTH" + struct.pack(">II", 12 + sum(map(len, recs)), len(recs)) + b"".join(recs)
    mobi_len = 232
    mobi = bytearray(mobi_len)
    mobi[0:4] = b"MOBI"
    struct.pack_into(">IIIII", mobi, 4, mobi_len, 2, 65001, 0xCAFE01, 6)
    name_off = 16 + mobi_len + len(exth_block)
    struct.pack_into(">III", mobi, 84 - 16, name_off, len(title), 0x407)
    struct.pack_into(">I", mobi, 128 - 16, 0x50)
    struct.pack_into(">II", mobi, 168 - 16, 0xFFFFFFFF, 0)
    rec0 = struct.pack(">HHIHHH", 2, 0, 1234, 1, 4096, 0) + b"\x00\x00" + bytes(mobi) + exth_block + title + b"\x00\x00"
    header = bytearray(78)
    header[0:15] = b"Das_Canary-Buch"
    struct.pack_into(">HHIII", header, 32, 0, 0, 1715069700, 1715069700, 0)  # 2024-05-07 08:15 UTC (ab 1970)
    header[60:68] = b"BOOKMOBI"
    struct.pack_into(">H", header, 76, 1)
    data = bytes(header) + struct.pack(">II", 78 + 8 + 2, 0) + b"\x00\x00" + rec0
    path.write_bytes(data)


def test_mobi_exth(tmp_path):
    p = tmp_path / "buch.azw3"
    _mobi(p)
    assert detect(p).kind == "mobi"
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors
    m = _vals(rep, "Kindle-E-Book (MOBI)")
    assert m["Titel"][0].value == "Das Canary-Buch"
    assert m["Erstellt (PalmDB)"][0].value == "2024-05-07 08:15:00"
    assert m["Autor"][0].value == "Rm Canary" and m["Autor"][0].risk == RISK_WARN
    assert m["Calibre-Buchkennung"][0].value.startswith("calibre:0f3c1a52")
    assert m["Kindle-Dokumenttyp"][0].risk == RISK_WARN  # persönliches Dokument (Send to Kindle)
    assert m["Wasserzeichen"][0].value == "rmcanary-wz-1234"
    assert m["Erstell-Programm"][0].value == "KindleGen (Linux)"
    assert m["Programm-Version"][0].value == "2.9.1028"
    assert _vals(rep, "Kindle-E-Book: weitere EXTH-Einträge")["EXTH 9999"][0].value == "unbekannt"
