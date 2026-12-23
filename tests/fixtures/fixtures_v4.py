"""Testdateien für V4 (PDF, Office, OpenDocument, RTF). Nur ausgedachte Daten (Canary-Werte), nie echte Dateien."""

from __future__ import annotations

import io
import re
import struct
import zipfile
from pathlib import Path

from remmeta.inspect.special.olewrite import build_ole

CANARY_USER_PATH = r"C:\Users\Max Mustermann\Dokumente\RMCANARY_vorlage.dotm"


def jpeg_with_artist(artist: str = "RMCANARY Fotograf") -> bytes:
    from PIL import Image

    im = Image.new("RGB", (40, 30), (200, 80, 40))
    exif = Image.Exif()
    exif[0x013B] = artist
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80, exif=exif.tobytes())
    return buf.getvalue()


def fake_cert(cn: str = "RMCANARY Signiererin", email: str = "rmcanary@example.org") -> bytes:
    """Kein echtes Zertifikat: nur die DER-Bausteine, die remmeta zum Anzeigen der Namen sucht."""
    def name(oid: bytes, value: bytes, tag: int = 0x0C) -> bytes:
        return b"\x31" + bytes([len(oid) + len(value) + 6]) + b"\x30" + bytes([len(oid) + len(value) + 4]) + \
            b"\x06" + bytes([len(oid)]) + oid + bytes([tag, len(value)]) + value
    issuer = name(b"\x55\x04\x03", b"RMCANARY Test-CA") + name(b"\x55\x04\x0a", b"RMCANARY Org")
    subject = name(b"\x55\x04\x03", cn.encode()) + name(b"\x2a\x86\x48\x86\xf7\x0d\x01\x09\x01", email.encode(), 0x16)
    return b"\x30\x82\x00\x00" + issuer + subject


def pdf_full(path: Path) -> Path:
    """PDF mit Kommentaren, Formular, Signatur, Anhang, JavaScript, Launch, Links, Schriften, PieceInfo, Ebenen,
    Bild mit EXIF und einer zweiten (inkrementell angehängten) Fassung."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))  # Letter
    page = pdf.pages[0]
    pdf.docinfo["/Author"] = "RMCANARY Erstautorin"
    pdf.docinfo["/Producer"] = "RMCANARY PDF-Werk 1.0"
    pdf.docinfo["/ModDate"] = "D:20240102030405+01'00'"
    pdf.Root.Lang = String("de-DE")

    font_file = pdf.make_stream(b"\x00\x01\x00\x00" + b"\x00" * 60)
    descriptor = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name("/ABCDEF+RMCanarySans"),
                                              FontFile2=font_file, Flags=32))
    tt = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/ABCDEF+RMCanarySans"),
                                      FontDescriptor=descriptor))
    helv = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    img = pdf.make_stream(jpeg_with_artist(), Type=Name.XObject, Subtype=Name.Image, Width=40, Height=30,
                          ColorSpace=Name.DeviceRGB, BitsPerComponent=8, Filter=Name.DCTDecode)
    page.obj.Resources = Dictionary(Font=Dictionary(F1=helv, F2=tt), XObject=Dictionary(Im1=img))
    page.obj.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (Hallo) Tj ET q 40 0 0 30 72 600 cm /Im1 Do Q")

    note = Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=[100, 100, 120, 120],
                      T=String("RMCANARY Kommentator"), Contents=String("RMCANARY geheime Notiz"),
                      M=String("D:20240305101112Z"))
    redact = Dictionary(Type=Name.Annot, Subtype=Name.Redact, Rect=[10, 10, 50, 20])
    launch = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5],
                        A=Dictionary(S=Name.Launch, F=String(r"C:\Users\Max Mustermann\RMCANARY_tool.exe")))
    uri = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5],
                     A=Dictionary(S=Name.URI, URI=String("https://rmcanary.example.org/verfolgt")))
    mail = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5],
                      A=Dictionary(S=Name.URI, URI=String("mailto:rmcanary@example.org")))

    der = fake_cert()
    sig_value = pdf.make_indirect(Dictionary(Type=Name.Sig, Filter=Name("/Adobe.PPKLite"),
                                             SubFilter=Name("/adbe.pkcs7.detached"), Name=String("RMCANARY Signiererin"),
                                             M=String("D:20240401120000+02'00'"), Reason=String("RMCANARY Freigabe"),
                                             Location=String("RMCANARY Stadt"), Contents=String(der),
                                             ByteRange=Array([0, 10, 20, 30])))
    sig_field = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Sig,
                                             T=String("Unterschrift"), V=sig_value, Rect=[0, 0, 0, 0]))
    text_field = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T=String("Name"),
                                              V=String("RMCANARY Formularwert"), Rect=[0, 0, 50, 10]))
    page.obj.Annots = pdf.make_indirect(Array([pdf.make_indirect(note), redact, launch, uri, mail, sig_field,
                                               text_field]))
    pdf.Root.AcroForm = Dictionary(Fields=[sig_field, text_field], SigFlags=3)

    js = pdf.make_indirect(Dictionary(S=Name.JavaScript, JS=String("app.alert('RMCANARY');")))
    pdf.Root.Names = Dictionary(JavaScript=Dictionary(Names=[String("start"), js]))
    pdf.Root.OpenAction = Dictionary(S=Name.JavaScript, JS=String("this.submitForm('https://rmcanary.example.org');"))
    from pikepdf import AttachedFileSpec

    pdf.attachments["RMCANARY_anhang.txt"] = AttachedFileSpec(pdf, b"RMCANARY Anhangsinhalt\n",
                                                              description="RMCANARY Beschreibung")
    priv = pdf.make_stream(b"\x00" * 20_000)
    page.obj.PieceInfo = Dictionary(Illustrator=Dictionary(Private=Dictionary(AIPrivateData1=priv),
                                                           LastModified=String("D:20240101000000Z")))
    visible = pdf.make_indirect(Dictionary(Type=Name.OCG, Name=String("RMCANARY sichtbar")))
    hidden = pdf.make_indirect(Dictionary(Type=Name.OCG, Name=String("RMCANARY versteckt")))
    pdf.Root.OCProperties = Dictionary(OCGs=[visible, hidden], D=Dictionary(OFF=[hidden]))

    buf = io.BytesIO()
    pdf.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable, static_id=True)
    base = buf.getvalue()
    path.write_bytes(base + _incremental_info(base, {"/Author": "RMCANARY Zweitautor",
                                                     "/Producer": "RMCANARY Nachbearbeiter 2.0"}))
    return path


def _incremental_info(base: bytes, info: dict[str, str]) -> bytes:
    """Hängt eine Fassung an, die nur den Info-Bereich ersetzt (wie es PDF-Programme beim Speichern tun)."""
    m = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", base)
    prev = int(m.group(1))
    trailer = base[base.rfind(b"trailer"):]
    size = int(re.search(rb"/Size (\d+)", trailer).group(1))
    root = re.search(rb"/Root (\d+ \d+ R)", trailer).group(1)
    ident = re.search(rb"/ID \[.*?\]", trailer, re.S)
    body = "<< " + " ".join(f"{k} ({v})" for k, v in info.items()) + " >>"
    obj_off = len(base) + 1
    obj = f"\n{size} 0 obj\n{body}\nendobj\n".encode()
    xref_off = len(base) + len(obj)
    xref = f"xref\n0 1\n0000000000 65535 f \n{size} 1\n{obj_off:010d} 00000 n \n".encode()
    tr = (f"trailer\n<< /Size {size + 1} /Root ".encode() + root + f" /Info {size} 0 R /Prev {prev} ".encode()
          + (ident.group(0) if ident else b"") + f" >>\nstartxref\n{xref_off}\n%%EOF\n".encode())
    return obj + xref + tr


# --- OOXML -------------------------------------------------------------------------------------------------------

_CT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
       '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
       '<Default Extension="xml" ContentType="application/xml"/>'
       '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
       'wordprocessingml.document.main+xml"/></Types>')
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
    'xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"'
R = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'


def _zip(path: Path, parts: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return path


def docx_full(path: Path, vba: bytes | None = None) -> Path:
    doc = (f'<?xml version="1.0" encoding="UTF-8"?><w:document {W}><w:body>'
           '<w:p><w:r><w:t>Sichtbar</w:t></w:r></w:p>'
           '<w:p><w:ins w:id="1" w:author="RMCANARY Prüferin" w:date="2024-02-03T04:05:06Z"><w:r><w:t>neu</w:t></w:r>'
           '</w:ins><w:del w:id="2" w:author="RMCANARY Prüferin" w:date="2024-02-03T04:06:00Z"><w:r>'
           '<w:delText>RMCANARY gelöschter Satz</w:delText></w:r></w:del></w:p>'
           '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>RMCANARY versteckter Text</w:t></w:r></w:p>'
           '<w:p><w:r><w:rPr><w:color w:val="FFFFFF"/></w:rPr><w:t>weiß</w:t></w:r></w:p>'
           '<w:p><w:fldSimple w:instr="INCLUDEPICTURE &quot;C:\\\\Users\\\\Max Mustermann\\\\Bilder\\\\RMCANARY.png&quot;"/>'
           '</w:p></w:body></w:document>')
    comments = (f'<?xml version="1.0" encoding="UTF-8"?><w:comments {W}><w:comment w:id="0" '
                'w:author="RMCANARY Kommentatorin" w:initials="RK" w:date="2024-01-02T03:04:05Z">'
                '<w:p><w:r><w:t>RMCANARY Kommentartext</w:t></w:r></w:p></w:comment></w:comments>')
    people = (f'<?xml version="1.0" encoding="UTF-8"?><w15:people {W}><w15:person w15:author="RMCANARY Kommentatorin">'
              '<w15:presenceInfo w15:providerId="AD" w15:userId="S::rmcanary@example.org::1234"/></w15:person>'
              '</w15:people>')
    settings = (f'<?xml version="1.0" encoding="UTF-8"?><w:settings {W}><w:attachedTemplate r:id="rIdT"/>'
                '<w:docVars><w:docVar w:name="Kunde" w:val="RMCANARY Kundin"/></w:docVars>'
                '<w:rsids><w:rsidRoot w:val="00A1B2C3"/><w:rsid w:val="00A1B2C3"/><w:rsid w:val="00D4E5F6"/>'
                '<w:rsid w:val="00112233"/></w:rsids></w:settings>')
    settings_rels = (f'<?xml version="1.0" encoding="UTF-8"?><Relationships {R}><Relationship Id="rIdT" '
                     'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate" '
                     f'Target="file:///{CANARY_USER_PATH.replace(chr(92), "/")}" TargetMode="External"/>'
                     '</Relationships>')
    doc_rels = (f'<?xml version="1.0" encoding="UTF-8"?><Relationships {R}>'
                '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                'hyperlink" Target="https://rmcanary.example.org/intranet" TargetMode="External"/>'
                '<Relationship Id="rId8" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                'image" Target="file:///\\\\RMCANARY-SERVER\\freigabe\\logo.png" TargetMode="External"/>'
                '</Relationships>')
    styles = (f'<?xml version="1.0" encoding="UTF-8"?><w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr>'
              '<w:lang w:val="de-DE" w:eastAsia="en-US" w:bidi="ar-SA"/></w:rPr></w:rPrDefault></w:docDefaults>'
              '</w:styles>')
    app = ('<?xml version="1.0" encoding="UTF-8"?><Properties xmlns="http://schemas.openxmlformats.org/'
           'officeDocument/2006/extended-properties"><Template>RMCANARY_vorlage.dotm</Template>'
           '<TotalTime>42</TotalTime><Company>RMCANARY GmbH</Company><Application>Microsoft Office Word</Application>'
           '</Properties>')
    custom = ('<?xml version="1.0" encoding="UTF-8"?><ds:datastoreItem xmlns:ds="http://schemas.openxmlformats.org/'
              'officeDocument/2006/customXml"><p:properties xmlns:p="http://schemas.microsoft.com/office/2006/'
              'metadata/properties"><documentManagement><Bearbeiter>rmcanary@example.org</Bearbeiter>'
              '</documentManagement></p:properties></ds:datastoreItem>')
    parts = {"[Content_Types].xml": _CT, "_rels/.rels": f'<?xml version="1.0"?><Relationships {R}/>',
             "word/document.xml": doc, "word/comments.xml": comments, "word/people.xml": people,
             "word/settings.xml": settings, "word/_rels/settings.xml.rels": settings_rels,
             "word/_rels/document.xml.rels": doc_rels, "word/styles.xml": styles, "docProps/app.xml": app,
             "customXml/item1.xml": custom, "docProps/thumbnail.jpeg": jpeg_with_artist()}
    if vba:
        parts["word/vbaProject.bin"] = vba
    return _zip(path, parts)


def xlsx_full(path: Path) -> Path:
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' \
         'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
         'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" ' \
         'xmlns:x15ac="http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac"'
    wb = (f'<?xml version="1.0" encoding="UTF-8"?><workbook {ns}><fileVersion appName="xl" lastEdited="7"/>'
          '<mc:AlternateContent><mc:Choice Requires="x15"><x15ac:absPath url="C:\\Users\\Max Mustermann\\Desktop\\"/>'
          '</mc:Choice></mc:AlternateContent><sheets><sheet name="Tabelle1" sheetId="1" r:id="rId1"/>'
          '<sheet name="RMCANARY geheim" sheetId="2" state="hidden" r:id="rId2"/>'
          '<sheet name="RMCANARY sehr geheim" sheetId="3" state="veryHidden" r:id="rId3"/></sheets>'
          '<definedNames><definedName name="RMCANARY_name" hidden="1">Tabelle1!$A$1</definedName></definedNames>'
          '</workbook>')
    sheet = (f'<?xml version="1.0" encoding="UTF-8"?><worksheet {ns}><cols><col min="2" max="3" hidden="1"/></cols>'
             '<sheetData><row r="1"><c r="A1"/></row><row r="2" hidden="1"><c r="A2"/></row></sheetData></worksheet>')
    comments = (f'<?xml version="1.0" encoding="UTF-8"?><comments {ns}><authors><author>RMCANARY Rechnerin</author>'
                '</authors><commentList><comment ref="A1" authorId="0"><text><r><t>RMCANARY Zellnotiz</t></r></text>'
                '</comment></commentList></comments>')
    printer = "RMCANARY Drucker 3. OG".encode("utf-16-le").ljust(64, b"\x00") + b"\x01\x04" + b"\x00" * 200
    ext_rels = (f'<?xml version="1.0"?><Relationships {R}><Relationship Id="rId1" Type="http://schemas.'
                'openxmlformats.org/officeDocument/2006/relationships/externalLinkPath" '
                'Target="file:///C:\\Users\\Max%20Mustermann\\RMCANARY_quelle.xlsx" TargetMode="External"/>'
                '</Relationships>')
    parts = {"[Content_Types].xml": _CT.replace("word/document", "xl/workbook"), "xl/workbook.xml": wb,
             "xl/worksheets/sheet1.xml": sheet, "xl/comments1.xml": comments,
             "xl/printerSettings/printerSettings1.bin": printer,
             "xl/externalLinks/externalLink1.xml": f'<?xml version="1.0"?><externalLink {ns}/>',
             "xl/externalLinks/_rels/externalLink1.xml.rels": ext_rels}
    return _zip(path, parts)


def pptx_full(path: Path) -> Path:
    p = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    slide_hidden = f'<?xml version="1.0"?><p:sld {p} show="0"><p:cSld/></p:sld>'
    notes = (f'<?xml version="1.0"?><p:notes {p}><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>'
             '<a:t>RMCANARY Sprechernotiz</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>')
    authors = (f'<?xml version="1.0"?><p:cmAuthorLst {p}><p:cmAuthor id="0" name="RMCANARY Vortragender" '
               'initials="RV" lastIdx="1" clrIdx="0"/></p:cmAuthorLst>')
    cm = (f'<?xml version="1.0"?><p:cmLst {p}><p:cm authorId="0" dt="2024-05-06T07:08:09" idx="1">'
          '<p:text>RMCANARY Folienkommentar</p:text></p:cm></p:cmLst>')
    parts = {"[Content_Types].xml": _CT.replace("word/document", "ppt/presentation"),
             "ppt/presentation.xml": f'<?xml version="1.0"?><p:presentation {p}/>',
             "ppt/slides/slide1.xml": f'<?xml version="1.0"?><p:sld {p}><p:cSld/></p:sld>',
             "ppt/slides/slide2.xml": slide_hidden, "ppt/notesSlides/notesSlide1.xml": notes,
             "ppt/commentAuthors.xml": authors, "ppt/comments/comment1.xml": cm}
    return _zip(path, parts)


# --- VBA / OLE ---------------------------------------------------------------------------------------------------

def vba_compress_raw(data: bytes) -> bytes:
    """VBA-Container ohne echte Kompression (Blöcke als „unkomprimiert“ markiert; gültig laut [MS-OVBA])."""
    out = bytearray(b"\x01")
    for i in range(0, len(data), 4096):
        chunk = data[i:i + 4096].ljust(4096, b" ")
        out += struct.pack("<H", 0x3000 | (4096 + 2 - 3)) + chunk  # Bit 15 = 0: unkomprimiert
    return bytes(out)


def vba_dir(modules: list[tuple[str, int]]) -> bytes:
    def rec(rid: int, data: bytes) -> bytes:
        return struct.pack("<HI", rid, len(data)) + data
    d = rec(0x0001, struct.pack("<I", 1)) + rec(0x0003, struct.pack("<H", 1252)) + rec(0x0004, b"RMCANARYProjekt")
    d += rec(0x0006, rb"C:\Users\Max Mustermann\hilfe.chm")
    libid = rb"*\G{00020430-0000-0000-C000-000000000046}#2.0#0#C:\Users\Max Mustermann\RMCANARY.tlb#OLE Automation"
    d += rec(0x0016, b"stdole") + rec(0x000D, struct.pack("<I", len(libid)) + libid + b"\x00" * 6)
    d += rec(0x000F, struct.pack("<H", len(modules)))
    for name, offset in modules:
        d += rec(0x0019, name.encode()) + rec(0x001A, name.encode()) + rec(0x0031, struct.pack("<I", offset))
        d += rec(0x0021, b"") + rec(0x002B, b"")
    return d + rec(0x0010, b"")


def vba_project_bin(code: str = 'Sub AutoOpen()\r\n  Shell "cmd.exe /c echo RMCANARY"\r\nEnd Sub\r\n') -> bytes:
    module = b"Attribute VB_Name = \"Modul1\"\r\n" + code.encode("cp1252")
    return build_ole({"VBA/dir": vba_compress_raw(vba_dir([("Modul1", 0)])),
                      "VBA/Modul1": vba_compress_raw(module), "PROJECT": b'ID="{0}"\r\nModule=Modul1\r\n'})


def ole10native(name: str, src: str, payload: bytes) -> bytes:
    """Ole10Native-Stream (Paket-Objekt), wie Word/Excel beim Einfügen einer Datei speichern."""
    body = b"\x02\x00" + name.encode("cp1252") + b"\x00" + src.encode("cp1252") + b"\x00"
    body += b"\x00\x00\x03\x00" + struct.pack("<I", len(src) + 1) + src.encode("cp1252") + b"\x00"
    body += struct.pack("<I", len(payload)) + payload
    return struct.pack("<I", len(body)) + body


def _sttb(strings: list[str]) -> bytes:
    out = struct.pack("<HHH", 0xFFFF, len(strings), 0)
    for t in strings:
        out += struct.pack("<H", len(t)) + t.encode("utf-16-le")
    return out


def _compobj(user: str, prog: str) -> bytes:
    def lp(t: str) -> bytes:
        return struct.pack("<I", len(t) + 1) + t.encode("cp1252") + b"\x00"
    return b"\x01\x00\xfe\xff\x03\x0a\x00\x00" + b"\xff" * 4 + b"\x00" * 16 + lp(user) + lp("Biff8") + lp(prog)


WORD_CLSID = "00020906-0000-0000-C000-000000000046"
EXCEL_CLSID = "00020820-0000-0000-C000-000000000046"


def word_binary_streams() -> dict[str, bytes]:
    """WordDocument (FIB) und 1Table mit Speicherverlauf, Änderungs- und Kommentar-Autoren, Vorlagenpfad."""
    tables = {71: _sttb(["RMCANARY Speicherin", r"C:\Users\Max Mustermann\Desktop\RMCANARY.doc",
                         "RMCANARY Zweite", r"\\RMCANARY-SRV\daten\RMCANARY.doc"]),
              51: _sttb(["Unknown", "RMCANARY Revisorin"]),
              36: struct.pack("<H", 18) + "RMCANARY Kommentar".encode("utf-16-le"),
              32: _sttb(["", r"C:\Users\Max Mustermann\Vorlagen\RMCANARY.dot", "RMCANARY Titel"])}
    table = b"\x00" * 16
    pairs = [(0, 0)] * 93
    for idx, data in tables.items():
        pairs[idx] = (len(table), len(data))
        table += data
    fib = struct.pack("<HH", 0xA5EC, 0x00C1) + b"\x00" * 6 + struct.pack("<H", 0x0200) + b"\x00" * 20
    fib += struct.pack("<H", 14) + b"\x00" * 28 + struct.pack("<H", 22) + b"\x00" * 88 + struct.pack("<H", 93)
    fib += b"".join(struct.pack("<II", fc, lcb) for fc, lcb in pairs)
    return {"WordDocument": fib.ljust(4096, b"\x00"), "1Table": table,
            "\x01CompObj": _compobj("Microsoft Word-Dokument", "Word.Document.8")}


def _rec(rtype: int, data: bytes) -> bytes:
    return struct.pack("<HH", rtype, len(data)) + data


def excel_workbook(user: str = "RMCANARY Tabellenfrau") -> bytes:
    def xs(t: str, cch: int = 2) -> bytes:
        return (struct.pack("<H", len(t)) if cch == 2 else bytes([len(t)])) + b"\x00" + t.encode("cp1252")
    wb = _rec(0x0809, b"\x00\x06\x05\x00" + b"\x00" * 12)
    wb += _rec(0x005C, xs(user).ljust(112, b" "))
    wb += _rec(0x0085, struct.pack("<I", 0) + b"\x00\x00" + xs("Tabelle1", 1))
    wb += _rec(0x0085, struct.pack("<I", 0) + b"\x01\x00" + xs("RMCANARY versteckt", 1))
    path = "\x01CRMCANARY\x03quelle.xls"
    wb += _rec(0x01AE, struct.pack("<HH", 1, len(path)) + b"\x00" + path.encode("cp1252"))
    wb += _rec(0x001C, struct.pack("<HHHH", 0, 0, 0, 1) + xs("RMCANARY Notizautor") + b"\x00")
    return wb + _rec(0x000A, b"")


def doc_binary(path: Path, embed_xls: bool = False) -> Path:
    streams = word_binary_streams()
    clsids = {"": WORD_CLSID}
    if embed_xls:
        streams["ObjectPool/_1234/\x01CompObj"] = _compobj("Microsoft Excel-Arbeitsblatt", "Excel.Sheet.8")
        streams["ObjectPool/_1234/Workbook"] = excel_workbook("RMCANARY Eingebettete")
        clsids["ObjectPool/_1234"] = EXCEL_CLSID
    path.write_bytes(build_ole(streams, clsids))
    return path


def xls_binary(path: Path) -> Path:
    path.write_bytes(build_ole({"Workbook": excel_workbook().ljust(4096, b"\x00")}, {"": EXCEL_CLSID}))
    return path


def ppt_binary(path: Path) -> Path:
    name = "RMCANARY Folienmann"
    cu = struct.pack("<HHI", 0, 0x0FF6, 0) + struct.pack("<IIIHHBBH", 0x14, 0xE391C05F, 0, len(name), 0x03F4, 3, 0, 0)
    cu += name.encode("cp1252") + struct.pack("<I", 8) + name.encode("utf-16-le")
    path.write_bytes(build_ole({"Current User": cu, "PowerPoint Document": b"\x00" * 64}))
    return path


def ole_package(path: Path) -> Path:
    """oleObject.bin mit Paket (Ole10Native), wie in docx/xlsx unter embeddings/."""
    data = ole10native("RMCANARY_bericht.txt", r"C:\Users\Max Mustermann\RMCANARY_bericht.txt", b"RMCANARY Inhalt\n")
    path.write_bytes(build_ole({"\x01Ole10Native": data}, {"": "0003000C-0000-0000-C000-000000000046"}))
    return path


def pdf_encrypted(path: Path) -> Path:
    import pikepdf

    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.save(path, encryption=pikepdf.Encryption(user="geheim", owner="geheim2"))
    return path


def pdf_rights_signature(path: Path) -> Path:
    """Formular mit Nutzungsrechte-Signatur (/Perms /UR3) wie bei Adobe-Formularen: keine Person."""
    import pikepdf
    from pikepdf import Dictionary, Name, String

    pdf = pikepdf.new()
    pdf.add_blank_page()
    sig = pdf.make_indirect(Dictionary(Type=Name.Sig, Name=String("RMCANARY Rechte-Server"),
                                       Contents=String(fake_cert("RMCANARY Hersteller")), ByteRange=[0, 1, 2, 3],
                                       M=String("D:20240101000000Z")))
    pdf.Root.Perms = Dictionary(UR3=sig)
    pdf.save(path)
    return path


# --- ODF ---------------------------------------------------------------------------------------------------------

def odt_full(path: Path) -> Path:
    office = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
              'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
              'xmlns:dc="http://purl.org/dc/elements/1.1/" '
              'xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0" '
              'xmlns:xlink="http://www.w3.org/1999/xlink" '
              'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0" '
              'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"')
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {office}><office:body><office:text>'
               '<text:tracked-changes><text:changed-region text:id="c1"><text:deletion><office:change-info>'
               '<dc:creator>RMCANARY Lektorin</dc:creator><dc:date>2024-03-04T05:06:07</dc:date></office:change-info>'
               '<text:p>RMCANARY gestrichen</text:p></text:deletion></text:changed-region></text:tracked-changes>'
               '<text:p>Text<office:annotation><dc:creator>RMCANARY Anmerkerin</dc:creator>'
               '<dc:date>2024-03-05T00:00:00</dc:date><text:p>RMCANARY Anmerkung</text:p></office:annotation></text:p>'
               '<text:section text:name="Geheim" text:display="none"><text:p>RMCANARY verborgen</text:p></text:section>'
               '<draw:frame><draw:image xlink:href="file:///C:/Users/Max%20Mustermann/RMCANARY_bild.png"/></draw:frame>'
               '</office:text></office:body></office:document-content>')
    meta = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-meta {office}><office:meta>'
            '<meta:template xlink:href="file:///C:/Users/Max%20Mustermann/Vorlagen/RMCANARY.ott" '
            'xlink:title="RMCANARY"/><meta:initial-creator>RMCANARY Urheberin</meta:initial-creator>'
            '</office:meta></office:document-meta>')
    settings = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-settings {office}><office:settings>'
                '<config:config-item-set config:name="ooo:configuration-settings">'
                '<config:config-item config:name="PrinterName" config:type="string">RMCANARY Laserdrucker'
                '</config:config-item></config:config-item-set></office:settings></office:document-settings>')
    versions = ('<?xml version="1.0" encoding="UTF-8"?><VL:version-list xmlns:VL="http://openoffice.org/2001/versions-'
                'list" xmlns:dc="http://purl.org/dc/elements/1.1/"><VL:version-entry VL:title="Version1" '
                'VL:comment="RMCANARY erster Entwurf" dc:creator="RMCANARY Urheberin" dc:date-time="2024-01-01T10:00:00"/>'
                '</VL:version-list>')
    parts = {"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": content, "meta.xml": meta,
             "settings.xml": settings, "VersionList.xml": versions, "Versions/Version1": b"PK\x05\x06" + b"\x00" * 18,
             "Basic/Standard/Module1.xml": '<?xml version="1.0"?><script:module xmlns:script="http://openoffice.org/'
             '2000/script" script:name="Module1" script:language="StarBasic">Sub Main\nShell("RMCANARY")\nEnd Sub'
             '</script:module>',
             "META-INF/manifest.xml": '<?xml version="1.0"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:'
             'opendocument:xmlns:manifest:1.0"/>'}
    return _zip(path, parts)


# --- RTF ---------------------------------------------------------------------------------------------------------

def rtf_full(path: Path) -> Path:
    pkg = ole10native("RMCANARY_geheim.txt", r"C:\Users\Max Mustermann\RMCANARY_geheim.txt", b"RMCANARY Paket\n")
    native = pkg[4:]  # OLE1-Kopf + Paketdaten
    ole1 = (struct.pack("<II", 0x0501, 2) + struct.pack("<I", 8) + b"Package\x00" + b"\x00" * 8
            + struct.pack("<I", len(native)) + native)
    jpeg = jpeg_with_artist("RMCANARY Bildautor")
    text = ("{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0 Arial;}}"
            "{\\*\\generator RMCANARY Writer 1.0;}"
            "{\\info{\\author RMCANARY Verfasserin}{\\operator RMCANARY Letzte}{\\company RMCANARY AG}"
            "{\\creatim\\yr2024\\mo2\\dy3\\hr4\\min5}}"
            "{\\*\\revtbl{Unknown;}{RMCANARY Revisor;}}{\\*\\rsidtbl \\rsid1234\\rsid5678}"
            "{\\*\\template C:\\\\Users\\\\Max Mustermann\\\\RMCANARY.dotx}"
            "\\pard Hallo {\\deleted\\revauthdel1 RMCANARY entfernt} "
            "{\\*\\atnid RK}{\\*\\atnauthor RMCANARY Anmerker}\\chatn{\\*\\annotation RMCANARY Randnotiz}"
            "{\\object\\objemb{\\*\\objclass Package}{\\*\\objdata " + ole1.hex() + "}}"
            "{\\pict\\jpegblip\\picw40\\pich30 " + jpeg.hex() + "}"
            "\\par}")
    path.write_text(text, encoding="ascii")
    return path
