"""M4/M5a: Word, Excel, PowerPoint und OpenDocument bereinigen (PLAN.md Abschnitte 5.4 und 5.5)."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import fixtures_v4 as V4
import pytest
from lxml import etree

from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN, HINTS, SKIPPED
from remmeta.handlers import docparts, ooxml

O = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="' + O + '"'
CT = "application/vnd.openxmlformats-officedocument."


def package(path: Path, parts: dict[str, str | bytes], rels: dict[str, list[tuple[str, str, str]]],
            types: dict[str, str]) -> Path:
    """OOXML-Paket. ``rels``: Teil ("" = Wurzel) → [(Id, Typ-Ende oder ganze URL, Ziel)]."""
    ct = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/><Default Extension="jpeg" ContentType="image/jpeg"/>'
          '<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
          '<Default Extension="bin" ContentType="application/octet-stream"/>'
          + "".join(f'<Override PartName="/{n}" ContentType="{t}"/>' for n, t in types.items()) + "</Types>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", ct)
        for part, items in rels.items():
            body = "".join(
                f'<Relationship Id="{i}" Type="{t if ":" in t else O + "/" + t}" Target="{x}"'
                f'{" TargetMode=" + chr(34) + "External" + chr(34) if x.startswith(("file:", "http")) else ""}/>'
                for i, t, x in items)
            z.writestr(ooxml._rels_name(part), f'<?xml version="1.0"?><Relationships xmlns="{P}">{body}</Relationships>')
        for name, data in parts.items():
            z.writestr(name, data)
        z.comment = b"RMCANARY Kommentar am Archiv"
    return path


CORE = ('<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>RMCANARY Autorin</dc:creator></cp:coreProperties>')
CORE_REL = ("rId8", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml")


def docx(path: Path, body: str, **extra) -> Path:
    doc = f'<?xml version="1.0"?><w:document {W}><w:body>{body}</w:body></w:document>'
    comments = f'<w:comments {W}><w:comment w:id="0" w:author="RMCANARY"><w:p/></w:comment></w:comments>'
    settings = (f'<w:settings {W}><w:attachedTemplate r:id="rId1"/><w:trackRevisions/><w:rsids><w:rsid w:val="00AA11BB"/>'
                '</w:rsids></w:settings>')
    return package(
        path, {"word/document.xml": doc, "docProps/core.xml": CORE, "word/comments.xml": comments,
               "word/settings.xml": settings, "word/media/image1.jpeg": V4.jpeg_with_artist(),
               "customXml/item1.xml": "<a>RMCANARY</a>", "[trash]/0000.dat": b"RMCANARY Rest"} | extra,
        {"": [("rId1", "officeDocument", "word/document.xml"), CORE_REL],
         "word/document.xml": [("rId1", "comments", "comments.xml"), ("rId2", "settings", "settings.xml"),
                               ("rId3", "image", "media/image1.jpeg"), ("rId4", "customXml", "../customXml/item1.xml")],
         "word/settings.xml": [("rId1", "attachedTemplate", "file:///C:/Users/Max%20Mustermann/RMCANARY.dotm")]},
        {"word/document.xml": CT + "wordprocessingml.document.main+xml", "word/comments.xml":
         CT + "wordprocessingml.comments+xml", "word/settings.xml": CT + "wordprocessingml.settings+xml",
         "docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml"})


BODY = """
<w:p w:rsidR="00AA11BB"><w:pPr><w:rPr><w:del w:id="1" w:author="RMCANARY"/></w:rPr></w:pPr>
  <w:commentRangeStart w:id="0"/><w:r><w:t>Eins </w:t></w:r><w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r></w:p>
<w:p><w:ins w:id="2" w:author="RMCANARY"><w:r><w:rPr><w:b/><w:rPrChange w:id="3" w:author="RMCANARY"><w:rPr/></w:rPrChange></w:rPr>
  <w:t>zwei</w:t></w:r></w:ins><w:del w:id="4" w:author="RMCANARY"><w:r><w:delText>RMCANARY weg</w:delText></w:r></w:del></w:p>
<w:tbl><w:tr><w:trPr><w:del w:id="5" w:author="RMCANARY"/></w:trPr><w:tc><w:p><w:r><w:t>RMCANARY Zeile</w:t></w:r></w:p></w:tc></w:tr>
  <w:tr><w:trPr><w:ins w:id="6" w:author="RMCANARY"/></w:trPr><w:tc><w:p><w:r><w:t>drei</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:r><w:drawing><pic:cNvPr xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" id="1"
  name="RMCANARY_IMG.jpg" descr="C:\\Users\\Max Mustermann\\haus.jpg"/></w:drawing></w:r></w:p>"""


def everything(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        return path.read_bytes() + b"\n".join(n.encode() + b"\n" + z.read(n) for n in z.namelist())


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_word(tmp_path: Path, exiftool) -> None:
    src = docx(tmp_path / "brief.docx", BODY)
    before = sha(src)
    rep = clean_file(src, CleanOptions(out_dir=tmp_path / "aus"), et=exiftool)
    assert rep.status == HINTS, rep.error  # „Änderungen wurden angenommen“
    out = Path(rep.output)
    data = everything(out)
    assert b"RMCANARY" not in data and b"Mustermann" not in data and b"rsid" not in data
    assert sha(src) == before
    with zipfile.ZipFile(out) as z:
        root = etree.fromstring(z.read("word/document.xml"))
        assert z.namelist()[0] == "[Content_Types].xml" and "docProps/core.xml" not in z.namelist()
        assert {i.date_time[0] for i in z.infolist()} == {1980}
    ns = {"w": root.nsmap["w"]}
    paras = ["".join(p.itertext("{*}t")) for p in root.iterfind(".//w:p", ns)]
    assert paras == ["Eins zwei", "drei", ""]  # Absatzmarke gelöscht: zusammengezogen; Zeile gelöscht
    assert root.find(".//w:b", ns) is not None
    assert len(root.findall(".//w:tr", ns)) == 1
    again = clean_file(out, CleanOptions(out_dir=tmp_path / "aus"), et=exiftool)
    assert again.status == SKIPPED


def test_word_without_changes_is_clean(tmp_path: Path, exiftool) -> None:
    rep = clean_file(docx(tmp_path / "a.docx", "<w:p><w:r><w:t>Text</w:t></w:r></w:p>"), et=exiftool)
    assert rep.status == CLEAN, rep.warnings
    assert any("Autor" in r for r in rep.removed) and any("eingebetteten Bildern" in r for r in rep.removed)


def test_excel(tmp_path: Path, exiftool) -> None:
    ns = ('xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="' + O + '" xmlns:mc="http://schemas.'
          'openxmlformats.org/markup-compatibility/2006" xmlns:x15ac="http://schemas.microsoft.com/office/spreadsheetml/'
          '2010/11/ac"')
    vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:x="urn:schemas-microsoft-com:office:excel"><v:shape>'
           '<x:ClientData ObjectType="Note"><x:Row>0</x:Row></x:ClientData></v:shape></xml>')
    src = package(
        tmp_path / "liste.xlsx",
        {"docProps/core.xml": CORE, "xl/workbook.xml":
         f'<workbook {ns}><fileSharing userName="RMCANARY"/><mc:AlternateContent><mc:Choice Requires="x15"><x15ac:absPath '
         'url="C:\\Users\\Max Mustermann\\"/></mc:Choice></mc:AlternateContent><customWorkbookViews><customWorkbookView '
         'name="RMCANARY"/></customWorkbookViews><sheets><sheet name="Tabelle1" sheetId="1" r:id="rId1"/></sheets></workbook>',
         "xl/worksheets/sheet1.xml": f'<worksheet {ns}><sheetData><row r="1"><c r="A1"><v>42</v></c></row></sheetData>'
         '<pageSetup orientation="portrait" r:id="rId3"/><legacyDrawing r:id="rId2"/></worksheet>',
         "xl/comments1.xml": f"<comments {ns}><authors><author>RMCANARY</author></authors></comments>",
         "xl/drawings/vmlDrawing1.vml": vml, "xl/printerSettings/printerSettings1.bin": "RMCANARY".encode("utf-16-le"),
         "xl/pivotCache/pivotCacheDefinition1.xml": f'<pivotCacheDefinition {ns} refreshedBy="RMCANARY"/>'},
        {"": [("rId1", "officeDocument", "xl/workbook.xml"), CORE_REL],
         "xl/workbook.xml": [("rId1", "worksheet", "worksheets/sheet1.xml"),
                             ("rId2", "pivotCacheDefinition", "pivotCache/pivotCacheDefinition1.xml")],
         "xl/worksheets/sheet1.xml": [("rId1", "comments", "../comments1.xml"), ("rId2", "vmlDrawing",
                                                                                "../drawings/vmlDrawing1.vml"),
                                      ("rId3", "printerSettings", "../printerSettings/printerSettings1.bin")]},
        {"xl/workbook.xml": CT + "spreadsheetml.sheet.main+xml"})
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, (rep.error, rep.warnings)
    data = everything(Path(rep.output))
    assert b"RMCANARY" not in data and "RMCANARY".encode("utf-16-le") not in data and b"Mustermann" not in data
    assert b"legacyDrawing" not in data and b'<pageSetup orientation="portrait"/>' in data and b"<v>42</v>" in data


def test_powerpoint(tmp_path: Path, exiftool) -> None:
    ns = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/'
          'drawingml/2006/main" xmlns:r="' + O + '" xmlns:p188="http://schemas.microsoft.com/office/powerpoint/2018/8/main"')
    ms = "http://schemas.microsoft.com/office/2018/10/relationships/"
    src = package(
        tmp_path / "vortrag.pptx",
        {"docProps/core.xml": CORE, "ppt/presentation.xml": f"<p:presentation {ns}/>", "ppt/authors.xml":
         f'<p188:authorLst {ns}><p188:author name="RMCANARY"/></p188:authorLst>', "ppt/slides/slide1.xml":
         f'<p:sld {ns}><p:cSld/><p:extLst><p:ext uri="x"><p188:commentRel r:id="rId1"/></p:ext></p:extLst></p:sld>',
         "ppt/comments/modernComment_1.xml": "<c>RMCANARY</c>", "ppt/changesInfos/changesInfo1.xml": "<c>RMCANARY</c>",
         "ppt/notesSlides/notesSlide1.xml": f"<p:notes {ns}><a:p><a:r><a:t>Notiz</a:t></a:r></a:p></p:notes>"},
        {"": [("rId1", "officeDocument", "ppt/presentation.xml"), CORE_REL],
         "ppt/presentation.xml": [("rId1", "slide", "slides/slide1.xml"), ("rId2", ms + "authors", "authors.xml"),
                                  ("rId3", "http://schemas.microsoft.com/office/2016/11/relationships/changesInfo",
                                   "changesInfos/changesInfo1.xml")],
         "ppt/slides/slide1.xml": [("rId1", ms + "comments", "../comments/modernComment_1.xml"),
                                   ("rId2", "notesSlide", "../notesSlides/notesSlide1.xml")]},
        {"ppt/presentation.xml": CT + "presentationml.presentation.main+xml"})
    rep = clean_file(src, et=exiftool)
    assert rep.status == HINTS and any("Sprechernotizen" in w for w in rep.warnings), (rep.error, rep.warnings)
    data = everything(Path(rep.output))
    assert b"RMCANARY" not in data and b"commentRel" not in data and b"extLst" not in data and b"Notiz" in data


def test_opendocument(tmp_path: Path, exiftool) -> None:
    rep = clean_file(V4.odt_full(tmp_path / "text.odt"), et=exiftool)
    assert rep.status == HINTS, rep.error
    data = everything(Path(rep.output))
    # Inhalt, der bleibt: verborgener Abschnitt, verknüpftes Bild (als Hinweis gemeldet), Makro
    for known in (b"RMCANARY verborgen", b"RMCANARY_bild.png", b'Shell("RMCANARY")'):
        assert known in data
        data = data.replace(known, b"")
    assert b"RMCANARY" not in data
    with zipfile.ZipFile(rep.output) as z:
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED


@pytest.mark.parametrize("build,name", [(V4.docx_full, "a.docx"), (V4.xlsx_full, "a.xlsx"), (V4.pptx_full, "a.pptx")])
def test_broken_package_is_no_crash(tmp_path: Path, exiftool, build, name: str) -> None:
    """Diese Testdateien haben keine Beziehung zum Hauptdokument: verständlicher Fehler, keine Kopie."""
    rep = clean_file(build(tmp_path / name), et=exiftool)
    assert rep.output is None and "beschädigt" in rep.error


def test_emf_description() -> None:
    head = bytearray(108)
    head[0:4], head[4:8], head[40:44] = b"\x01\0\0\0", (148).to_bytes(4, "little"), b" EMF"
    text = "RMCANARY\0Titel\0\0".encode("utf-16-le")
    head[60:64], head[64:68] = (len(text) // 2).to_bytes(4, "little"), (108).to_bytes(4, "little")
    data = bytes(head) + text.ljust(40, b"\0")
    new = docparts.blank_emf(data)
    assert len(new) == len(data) and "RMCANARY".encode("utf-16-le") not in new
