"""V4: PDF, Office (OOXML, OLE), OpenDocument, RTF. Nur ausgedachte Testdaten (Canary-Werte)."""

from __future__ import annotations

import io

import olefile
import pytest

import fixtures_v4 as fx
from remmeta.inspect import inspect_path
from remmeta.inspect.model import RISK_WARN, Report
from remmeta.inspect.sections import section_of
from remmeta.inspect.model import Field
from remmeta.inspect.sensitive import CAT_HIDDEN, CAT_PATH, CAT_PERSON
from remmeta.inspect.special import docutil, ole, rtf, vba
from remmeta.inspect.special.olewrite import build_ole
from remmeta.inspect.special.pdf import pdf_date
from remmeta.inspect.summary import summarize


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    d = tmp_path_factory.mktemp("v4")
    makers = {
        "pdf": (fx.pdf_full, "a.pdf"), "pdf_enc": (fx.pdf_encrypted, "b.pdf"),
        "pdf_rights": (fx.pdf_rights_signature, "c.pdf"),
        "docx": (lambda p: fx.docx_full(p, vba=fx.vba_project_bin()), "d.docm"), "xlsx": (fx.xlsx_full, "e.xlsx"),
        "pptx": (fx.pptx_full, "f.pptx"), "odt": (fx.odt_full, "g.odt"), "rtf": (fx.rtf_full, "h.rtf"),
        "doc": (fx.doc_binary, "i.doc"), "doc_embed": (lambda p: fx.doc_binary(p, embed_xls=True), "j.doc"),
        "xls": (fx.xls_binary, "k.xls"), "ppt": (fx.ppt_binary, "l.ppt"), "pkg": (fx.ole_package, "oleObject1.bin"),
    }
    cache: dict[str, Report] = {}

    def get(name: str) -> Report:
        if name not in cache:
            make, fname = makers[name]
            cache[name] = inspect_path(make(d / fname))
        return cache[name]

    return get


def values(r: Report, group: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in r.groups.get(group, []):
        out.setdefault(f.name, str(f.value))
    return out


def field(r: Report, group: str, name: str) -> Field:
    f = r.field(group, name)
    assert f is not None, (group, name, list(values(r, group)))
    return f


def child(r: Report, start: str) -> Report:
    c = next((c for c in r.children if c.name.startswith(start)), None)
    assert c is not None, [c.name for c in r.children]
    return c


def all_values(r: Report) -> str:
    return "\n".join(str(f.value) for fs in r.groups.values() for f in fs)


# --- Hilfsfunktionen ---------------------------------------------------------------------------------------------

def test_pdf_date():
    assert pdf_date("D:20240102030405+01'00'") == "02.01.2024 03:04:05 +01:00"
    assert pdf_date("D:20240305101112Z") == "05.03.2024 10:11:12 UTC"
    assert pdf_date("D:2024") == "01.01.2024"
    assert pdf_date("kein Datum") == "kein Datum"


def test_user_of_path_and_find_paths():
    assert docutil.user_of_path(r"C:\Users\Max Mustermann\Desktop\a.doc") == "Max Mustermann"
    assert docutil.user_of_path("file:///C:/Users/anna/x.png") == "anna"
    assert docutil.user_of_path("/Users/bob/Documents/x") == "bob"
    assert docutil.user_of_path(r"C:\Users\Public\x") is None
    text = 'INCLUDEPICTURE "C:\\Users\\Max\\b.png" und http://example.org/x und file:///C:/Users/Max%20M/a.txt'
    found = docutil.find_paths(text)
    assert r"C:\Users\Max\b.png" in found[0]
    assert any(p.startswith("file:///C:/Users/Max M/a.txt") for p in found)
    assert docutil.norm_path("file:///C:/Users/Max%20M/a.txt") == docutil.norm_path(r"C:\Users\Max M\a.txt")


def test_cert_names():
    names = docutil.cert_names(fx.fake_cert("RMCANARY Person", "rm@example.org"))
    assert "CN=RMCANARY Person" in names and "E-Mail=rm@example.org" in names
    assert names.index("CN=RMCANARY Test-CA") < names.index("CN=RMCANARY Person")  # Aussteller vor Inhaber


def test_vba_decompress_spec_example():
    # Beispiel aus [MS-OVBA] 3.2.3 (Kompression mit Kopier-Verweisen)
    data = bytes.fromhex("012FB000236161616263646582660070616768696A01380861"
                         "6B6C00306D6E6F70067102700410727374757610777879 7A00 3C".replace(" ", ""))
    assert vba.decompress(data) == b"#aaabcdefaaaaghijaaaaaklaaamnopqaaaaaaaaaaaarstuvwxyzaaa"


def test_vba_raw_chunks_roundtrip():
    text = b"Sub X()\r\nEnd Sub\r\n" * 400  # mehrere 4-KB-Blöcke
    assert vba.decompress(fx.vba_compress_raw(text))[:len(text)] == text


def test_olewrite_roundtrip():
    big = bytes(range(256)) * 40  # > 4096: normale Sektoren
    small = b"klein" * 10  # MiniStream
    raw = build_ole({"A": small, "Ablage/B": big, "Ablage/Tief/C": b"x", "Leer": b""},
                    {"": fx.WORD_CLSID, "Ablage": fx.EXCEL_CLSID})
    o = olefile.OleFileIO(io.BytesIO(raw))
    assert o.openstream("A").read() == small
    assert o.openstream("Ablage/B").read() == big
    assert o.openstream("Ablage/Tief/C").read() == b"x"
    assert o.get_size("Leer") == 0
    assert o.root.clsid.upper() == fx.WORD_CLSID
    assert o.getclsid("Ablage").upper() == fx.EXCEL_CLSID


def test_sttb_and_virt_path():
    assert ole.sttb(fx._sttb(["a", "Bä"])) == ["a", "Bä"]
    assert ole.virt_path("\x01CRMCANARY\x03quelle.xls") == r"C:\RMCANARY\quelle.xls"
    assert ole.virt_path("\x01@server\x03share\x03a.xls") == r"\\server\share\a.xls"


def test_rtf_plain_and_groups():
    t = r"{\rtf1{\info{\author M\'fcller}}{\*\annotation Hallo \u8364? Welt}\par Text}"
    assert rtf.plain(r"{\author M\'fcller}") == "Müller"
    assert rtf.plain(r"{\*\annotation Hallo \u8364? Welt}", skip_destinations=False) == "Hallo € Welt"
    assert rtf.groups(t, "author") == [r"{\author M\'fcller}"]
    raw = "{a{\\bin3 }}}b}}x"  # \bin3: die drei Klammern danach sind Binärdaten, keine Gruppen
    assert rtf.group_end(raw, 0) == raw.index("x")
    assert rtf._hex_payload(r"{\pict\pngblip{\*\blipuid abcd}89504e47}") == bytes.fromhex("89504e47")


# --- PDF ---------------------------------------------------------------------------------------------------------

def test_pdf_revisions(reports):
    r = reports("pdf")
    rev = values(r, "PDF-Fassungen")
    assert rev["Gespeicherte Fassungen"].startswith("2 ")
    assert "RMCANARY Erstautorin" in rev["Fassung 2: Autor geändert"]
    assert "RMCANARY Zweitautor" in rev["Fassung 2: Autor geändert"]
    old = child(r, "Fassung 1 von 2")
    assert old.origin.startswith("PDF: frühere Fassung")
    assert old.groups["ExifTool: PDF"] and any(f.value == "RMCANARY Erstautorin" for f in old.groups["ExifTool: PDF"])
    assert not any(c.name.startswith("Fassung") for c in old.children)  # keine Fassungen in Fassungen


def test_pdf_annotations_forms_signatures(reports):
    r = reports("pdf")
    ann = values(r, "PDF-Kommentare")
    assert ann["Seite 1: Notiz"] == "RMCANARY geheime Notiz"
    assert field(r, "PDF-Kommentare", "Seite 1: Notiz – Autor").cat == CAT_PERSON
    assert field(r, "PDF-Kommentare", "Seite 1: Schwärzung (nicht angewendet)").cat == CAT_HIDDEN
    assert values(r, "PDF-Formular")["Name"] == "RMCANARY Formularwert"
    sig = values(r, "PDF-Signaturen")
    assert sig["Signatur: Name"] == "RMCANARY Signiererin"
    assert "E-Mail=rmcanary@example.org" in sig["Signatur: Zertifikat"]
    assert sig["Signatur: Ort"] == "RMCANARY Stadt"


def test_pdf_attachments_actions_fonts(reports):
    r = reports("pdf")
    assert "RMCANARY_anhang.txt" in values(r, "PDF-Anhänge")
    assert child(r, "RMCANARY_anhang.txt").origin == "PDF-Anhang"
    act = values(r, "PDF-Skripte und Aktionen")
    assert any("app.alert('RMCANARY')" in v for v in act.values())
    assert act["Programm starten (Launch)"] == r"C:\Users\Max Mustermann\RMCANARY_tool.exe"
    assert act["Benutzername aus Pfad"] == "Max Mustermann"
    assert act["E-Mail-Verweise"] == "rmcanary@example.org"
    assert "rmcanary.example.org" in act["Verweise ins Internet"]
    fonts = values(r, "PDF-Schriften")
    assert fonts["RMCanarySans"] == "TrueType, eingebettet (nur benutzte Zeichen)"
    assert fonts["Helvetica"] == "Type1, nicht eingebettet"


def test_pdf_document_layers_images(reports):
    r = reports("pdf")
    doc = values(r, "PDF-Dokument")
    assert "Letter" in doc["Seitenformat"]
    assert doc["Ausgeblendete Ebenen"] == "RMCANARY versteckt"
    assert "Illustrator" in " ".join(doc)
    img = next(c for c in r.children if "PDF (eingebettetes Bild)" in c.origin)
    assert any(f.value == "RMCANARY Fotograf" for f in img.groups.get("ExifTool: IFD0", []))


def test_pdf_summary(reports):
    r = reports("pdf")
    s = summarize(r)
    for cat in ("Namen", "versteckte Inhalte", "frühere Fassungen", "Pfade oder Adressen"):
        assert cat in s.verdict, s.verdict
    people = next(f.value for f in s.facts if f.label == "Personen")
    assert "RMCANARY Kommentator" in people and "→" not in people
    # Hinweise der früheren Fassung nicht wiederholt
    texts = [x.text for x in s.findings if x.where == "Fassung 1 von 2.pdf"]
    assert not any("JavaScript" in t for t in texts)
    assert not [w for w in r.warnings if w.startswith("2 Speicherstände")]  # alte Rohsuche-Warnung entfällt


def test_pdf_encrypted(reports):
    r = reports("pdf_enc")
    assert "Öffnen-Passwort" in values(r, "PDF-Dokument")["Verschlüsselung"]
    assert any("passwortgeschützt" in w for w in r.warnings)


def test_pdf_rights_signature_is_not_a_person(reports):
    r = reports("pdf_rights")
    sig = r.groups["PDF-Signaturen"]
    assert any("Nutzungsrechte" in str(f.value) for f in sig)
    assert not any(f.risk == RISK_WARN for f in sig)
    assert not any("signiert" in w for w in r.warnings)


# --- OOXML -------------------------------------------------------------------------------------------------------

def test_docx_comments_and_people(reports):
    r = reports("docx")
    c = values(r, "Office-Kommentare")
    assert c["Kommentar 1"] == "RMCANARY Kommentartext"
    assert c["Kommentar 1 – Autor"] == "RMCANARY Kommentatorin"
    assert "rmcanary@example.org" in c["RMCANARY Kommentatorin: Konto-Kennung"]


def test_docx_tracked_changes_hidden(reports):
    r = reports("docx")
    rev = values(r, "Office-Änderungen")
    assert rev["Bearbeitet von"] == "RMCANARY Prüferin"
    assert rev["Gelöschter Text (noch in der Datei)"] == "RMCANARY gelöschter Satz"
    assert field(r, "Office-Änderungen", "Gelöschter Text (noch in der Datei)").cat == CAT_HIDDEN
    assert values(r, "Office-Dokument")["Versteckter Text"] == "RMCANARY versteckter Text"


def test_docx_paths_settings_customxml(reports):
    r = reports("docx")
    links = r.groups["Office-Verknüpfungen"]
    tmpl = next(f for f in links if f.name == "Vorlage (Pfad)")
    assert "RMCANARY_vorlage.dotm" in tmpl.value and tmpl.cat == CAT_PATH
    assert any(f.name == "Benutzername aus Pfad" and f.value == "Max Mustermann" for f in links)
    assert any("RMCANARY-SERVER" in str(f.value) for f in links)
    assert any(r"Bilder\RMCANARY.png" in str(f.value) for f in links)  # INCLUDEPICTURE im Text
    assert not any(str(f.value) == "file:///C:/Users/Max" for f in links)  # nicht am Leerzeichen abgeschnitten
    doc = values(r, "Office-Dokument")
    assert doc["Dokumentvariable „Kunde“"] == "RMCANARY Kundin"
    assert doc["Bearbeitungssitzungen (rsid)"] == "3"
    assert doc["Sprache (Standard)"] == "de-DE"
    assert doc["Zusatzdaten (item1.xml): Bearbeiter"] == "rmcanary@example.org"


def test_docx_macros_and_children(reports):
    r = reports("docx")
    m = values(r, "Makros")
    assert m["Startet automatisch"] == "AutoOpen"
    assert "Shell" in m["Auffällige Befehle"]
    assert any("Makros" in w for w in r.warnings)
    names = [c.name for c in r.children]
    assert "word/vbaProject.bin" in names and not any(n.endswith((".xml", ".rels")) for n in names)
    code = values(child(r, "word/vbaProject.bin"), "Makros")
    assert 'Shell "cmd.exe /c echo RMCANARY"' in code["Quelltext Modul1"]
    assert not any("Endung" in w for w in child(r, "word/vbaProject.bin").warnings)


def test_xlsx(reports):
    r = reports("xlsx")
    links = values(r, "Office-Verknüpfungen")
    assert links["Speicherort (absPath)"] == "C:\\Users\\Max Mustermann\\Desktop\\"
    assert "RMCANARY_quelle.xlsx" in links["Verknüpfte Arbeitsmappe (Pfad)"]
    doc = values(r, "Office-Dokument")
    assert "RMCANARY sehr geheim (nur per Makro sichtbar)" in doc["Ausgeblendete Blätter"]
    assert doc["Ausgeblendete Zeilen/Spalten"].startswith("1 Zeile")
    assert doc["Drucker"] == "RMCANARY Drucker 3. OG"
    com = values(r, "Office-Kommentare")
    assert com["Notiz-Autor"] == "RMCANARY Rechnerin" and com["Notiz A1"] == "RMCANARY Zellnotiz"


def test_pptx(reports):
    r = reports("pptx")
    assert values(r, "Office-Dokument")["Ausgeblendete Folien"] == "Folie 2"
    com = values(r, "Office-Kommentare")
    assert com["Sprechernotiz 1"] == "RMCANARY Sprechernotiz"
    assert com["Kommentar-Autor"] == "RMCANARY Vortragender"
    assert "RMCANARY Folienkommentar" in com["Folienkommentar 1"]


# --- OLE (alte Office-Formate) ------------------------------------------------------------------------------------

def test_doc_binary_saved_by(reports):
    r = reports("doc")
    saved = values(r, "Office-Speicherverlauf")
    assert saved["Gespeichert (1)"] == "RMCANARY Speicherin"
    assert saved["Gespeichert (1) unter"] == r"C:\Users\Max Mustermann\Desktop\RMCANARY.doc"
    assert saved["Gespeichert (2) unter"] == r"\\RMCANARY-SRV\daten\RMCANARY.doc"
    assert values(r, "Office-Änderungen")["Autor von Änderungen"] == "RMCANARY Revisorin"
    assert values(r, "Office-Kommentare")["Kommentar-Autor"] == "RMCANARY Kommentar"
    doc = values(r, "Office-Dokument")
    assert doc["Vorlage"] == r"C:\Users\Max Mustermann\Vorlagen\RMCANARY.dot"
    assert doc["Titel (Zusatztabelle)"] == "RMCANARY Titel"
    assert "Word-Dokument (97–2003)" in values(r, "OLE-Datei")["Art (CLSID)"]


def test_doc_embedded_storage_extracted(reports):
    r = reports("doc_embed")
    emb = child(r, "1234.xls")
    assert emb.origin.startswith("OLE-Objekt (ObjectPool/_1234)")
    assert values(emb, "Office-Dokument")["Zuletzt gespeichert von (Benutzer)"] == "RMCANARY Eingebettete"


def test_xls_binary(reports):
    r = reports("xls")
    doc = values(r, "Office-Dokument")
    assert doc["Zuletzt gespeichert von (Benutzer)"] == "RMCANARY Tabellenfrau"
    assert doc["Ausgeblendete Blätter"] == "RMCANARY versteckt"
    assert doc["Verknüpfte Arbeitsmappe"] == r"C:\RMCANARY\quelle.xls"
    assert values(r, "Office-Kommentare")["Notiz-Autor"] == "RMCANARY Notizautor"


def test_ppt_current_user(reports):
    assert values(reports("ppt"), "Office-Dokument")["Zuletzt gespeichert von (Benutzer)"] == "RMCANARY Folienmann"


def test_ole_package(reports):
    r = reports("pkg")
    pkg = values(r, "Eingebettetes Paket")
    assert pkg["Original-Dateiname"] == "RMCANARY_bericht.txt"
    assert pkg["Original-Pfad"] == r"C:\Users\Max Mustermann\RMCANARY_bericht.txt"
    assert child(r, "RMCANARY_bericht.txt").origin == "OLE-Paket (Ole10Native)"


# --- OpenDocument und RTF ----------------------------------------------------------------------------------------

def test_odt(reports):
    r = reports("odt")
    assert "RMCANARY erster Entwurf" in values(r, "Office-Fassungen")["Version 1"]
    assert values(r, "Office-Fassungen")["Version 1 – gespeichert von"] == "RMCANARY Urheberin"
    com = values(r, "Office-Kommentare")
    assert com["Anmerkung 1"] == "RMCANARY Anmerkung" and com["Anmerkung 1 – Autor"] == "RMCANARY Anmerkerin"
    rev = values(r, "Office-Änderungen")
    assert rev["Bearbeitet von"] == "RMCANARY Lektorin"
    assert rev["Gelöschter Text (noch in der Datei)"] == "RMCANARY gestrichen"
    doc = values(r, "Office-Dokument")
    assert "RMCANARY verborgen" in doc["Versteckter Inhalt"]
    assert doc["Drucker"] == "RMCANARY Laserdrucker"
    links = values(r, "Office-Verknüpfungen")
    assert "RMCANARY.ott" in links["Vorlage"] and "RMCANARY_bild.png" in links["Verweis auf Datei (Pfad)"]
    assert "Shell(\"RMCANARY\")" in values(r, "Makros")["Makro Basic/Standard/Module1.xml"]
    assert child(r, "Versions/Version1").origin == "OpenDocument: gespeicherte Version"
    # ExifTool liest meta.xml: Name und Vorlagenpfad werden eingestuft
    meta = {f.name: f for f in r.groups.get("ExifTool: XMP-meta", [])}
    assert meta["Initial-creator"].cat == CAT_PERSON
    assert meta["TemplateHref"].cat == CAT_PATH
    assert "frühere Fassungen" in summarize(r).verdict


def test_rtf(reports):
    r = reports("rtf")
    doc = values(r, "Office-Dokument")
    assert doc["Erzeugt mit"] == "RMCANARY Writer 1.0"
    assert doc["Bearbeitungssitzungen (rsid)"] == "2"
    rev = values(r, "Office-Änderungen")
    assert rev["Autor von Änderungen"] == "RMCANARY Revisor"
    assert rev["Gelöschter Text (noch in der Datei)"] == "RMCANARY entfernt"
    assert values(r, "Office-Verknüpfungen")["Vorlage"] == r"C:\Users\Max Mustermann\RMCANARY.dotx"
    com = values(r, "Office-Kommentare")
    assert com["Kommentar-Autor"] == "RMCANARY Anmerker" and com["Kommentar 1"] == "RMCANARY Randnotiz"
    pkg = values(r, "Eingebettetes Paket")
    assert pkg["Objekt 1: Original-Pfad"] == r"C:\Users\Max Mustermann\RMCANARY_geheim.txt"
    assert child(r, "RMCANARY_geheim.txt").origin == "RTF-Objekt (Paket)"
    img = child(r, "bild_")
    assert any(f.value == "RMCANARY Bildautor" for f in img.groups.get("ExifTool: IFD0", []))


# --- Einteilung --------------------------------------------------------------------------------------------------

def test_sections_for_new_groups():
    assert section_of("PDF-Fassungen", Field("Fassung 1", "x"), "pdf") == "herkunft"
    assert section_of("PDF-Anhänge", Field("a.txt", "x"), "pdf") == "eingebettet"
    assert section_of("Office-Dokument", Field("Versteckter Text", "x", cat=CAT_HIDDEN), "office") == "beschreibung"
    assert section_of("Office-Verknüpfungen", Field("Vorlage", "x", cat=CAT_PATH), "office") == "herkunft"
    assert section_of("Makros", Field("Module", "x"), "office") == "eingebettet"
    assert section_of("OLE-Streams", Field("WordDocument", "x"), "office") == "technik"
