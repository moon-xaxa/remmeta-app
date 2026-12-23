"""PDF: frühere Fassungen (inkrementelle Speicherungen), Schriften, Anhänge, JavaScript und Aktionen, Formulare,
Kommentare mit Autor, Signaturen, Programmdaten (PieceInfo), Ebenen, eingebettete Bilder (→ rekursiv).

Info-Bereich und XMP der letzten Fassung zeigt ExifTool; hier steht, was ExifTool nicht oder nur roh zeigt.
Liest mit pikepdf (qpdf), führt nie JavaScript aus.
"""

from __future__ import annotations

import hashlib
import io
import re
from collections import Counter
from urllib.parse import urlsplit

try:
    import pikepdf
except ImportError as _e:  # z. B. DLL von Smart App Control blockiert: übrige Formate sollen weiter gehen
    pikepdf = None
    _IMPORT_ERROR = str(_e).splitlines()[-1][:200]

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_HIDDEN, CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import add_child, add_path, cert_names

G_DOC = "PDF-Dokument"
G_REV = "PDF-Fassungen"
G_ANNOT = "PDF-Kommentare"
G_FORM = "PDF-Formular"
G_SIG = "PDF-Signaturen"
G_ATT = "PDF-Anhänge"
G_ACT = "PDF-Skripte und Aktionen"
G_FONT = "PDF-Schriften"

REV_ORIGIN = "PDF: frühere Fassung"
MAX_REVISIONS = 30
MAX_REV_BYTES = 256 * 1024 * 1024  # frühere Fassungen nur bei Dateien bis zu dieser Größe vergleichen
MAX_OBJECTS = 300_000
MAX_ANNOTS = 300
MAX_FIELDS = 300
MAX_IMAGES = 60
MAX_JS = 2000  # Zeichen pro Skript in der Anzeige

_ANNOT_LABELS = {"Text": "Notiz", "FreeText": "Textfeld", "Highlight": "Hervorhebung", "Underline": "Unterstreichung",
                 "StrikeOut": "Durchstreichung", "Squiggly": "Wellenlinie", "Ink": "Freihandzeichnung",
                 "Stamp": "Stempel", "Square": "Rechteck", "Circle": "Kreis", "Line": "Linie", "Polygon": "Vieleck",
                 "PolyLine": "Linienzug", "FileAttachment": "Dateianhang", "Sound": "Tonaufnahme",
                 "Redact": "Schwärzung (nicht angewendet)", "Caret": "Einfügemarke", "Movie": "Film",
                 "Screen": "Medienelement", "RichMedia": "Medienelement", "3D": "3D-Modell", "Watermark": "Wasserzeichen"}
_FONT_TYPES = {"Type1", "TrueType", "Type0", "Type3", "MMType1"}
_SKIP_ANNOTS = {"Link", "Widget", "Popup", "PrinterMark", "TrapNet"}
_PAPER = [("A4", 210, 297), ("Letter (USA/Kanada)", 215.9, 279.4), ("Legal (USA)", 215.9, 355.6), ("A3", 297, 420),
          ("A5", 148, 210), ("B5", 176, 250), ("Tabloid (USA)", 279.4, 431.8)]
_PDF_DATE = re.compile(r"^(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?\s*([Zz+\-])?\s*(\d{2})?'?(\d{2})?'?")


def pdf_date(value) -> str:
    """„D:20240102030405+01'00'“ → „02.01.2024 03:04:05 +01:00“."""
    s = str(value).strip()
    m = _PDF_DATE.match(s)
    if not m:
        return s
    y, mo, d, hh, mm, ss, tz, th, tm = m.groups()
    iso = f"{y}:{mo or '01'}:{d or '01'}"
    if hh:
        iso += f" {hh}:{mm or '00'}:{ss or '00'}"
        if tz in ("Z", "z"):
            iso += "Z"
        elif tz in ("+", "-") and th:
            iso += f"{tz}{th}:{tm or '00'}"
    return fmt.date(iso)


def _s(obj, limit: int = 4000) -> str:
    """PDF-Wert als Text (Strings dekodiert, Namen ohne Schrägstrich)."""
    if obj is None:
        return ""
    if isinstance(obj, pikepdf.Name):
        return str(obj)[1:]
    if isinstance(obj, pikepdf.String):
        try:
            return str(obj)[:limit]
        except UnicodeDecodeError:
            return bytes(obj).decode("latin-1")[:limit]
    if isinstance(obj, pikepdf.Stream):
        try:
            return obj.read_bytes()[:limit].decode("utf-8", "replace")
        except pikepdf.PdfError:
            return "(nicht lesbar)"
    if isinstance(obj, pikepdf.Array):
        return ", ".join(_s(x, 200) for x in list(obj)[:50])[:limit]
    return str(obj)[:limit]


def _name(d, key: str) -> str:
    v = d.get(key)
    return str(v)[1:] if isinstance(v, pikepdf.Name) else ""


def _paper(w_mm: float, h_mm: float) -> str:
    a, b = sorted((w_mm, h_mm))
    for name, x, y in _PAPER:
        if abs(a - x) < 2.5 and abs(b - y) < 2.5:
            return name
    return ""


def _eofs(b, size: int) -> list[int]:
    """Ende jeder gespeicherten Fassung (nach „%%EOF“ und Zeilenende)."""
    out = []
    pos = 0
    while len(out) < 2000:
        pos = b.find(b"%%EOF", pos, size)
        if pos < 0:
            break
        e = pos + 5
        while e < size and e - pos < 8 and b[e] in (0x0D, 0x0A):
            e += 1
        out.append(e)
        pos += 5
    if len(out) >= 2 and b"/Linearized" in bytes(b[:4096]):
        out = out[1:]  # linearisiert: das erste %%EOF gehört zur ersten Seite, nicht zu einer Fassung
    return out


class PdfDetails:
    name = "PDF-Details"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "pdf" and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        if pikepdf is None:
            r.add(G_DOC, "Hinweis", f"PDF-Leser (pikepdf) nicht verfügbar: {_IMPORT_ERROR}")
            r.warnings.append("PDF-Leser fehlt: PDF-Details nicht untersucht")
            return r
        try:
            pdf = pikepdf.open(f.path, suppress_warnings=True)
        except pikepdf.PasswordError:
            r.add(G_DOC, "Verschlüsselung", "mit Öffnen-Passwort geschützt: Inhalt nicht lesbar",
                  note="nur die unverschlüsselten Teile (Struktur, Info-Bereich je nach Verfahren) sind sichtbar")
            r.warnings.append("PDF ist passwortgeschützt; Inhalt nicht untersucht")
            return r
        except (pikepdf.PdfError, OSError, ValueError) as e:
            r.add(G_DOC, "Hinweis", f"PDF nicht lesbar ({e}); nur die Rohsuche in der Struktur")
            r.warnings.append("PDF beschädigt oder ungewöhnlich: nur teilweise untersucht")
            for note in (f.parsed.notes if f.parsed else []):
                if note.startswith("Enthält"):
                    r.warnings.append(f"PDF (Rohsuche): {note}")
            return r
        with pdf:
            self.is_revision = f.origin.startswith(REV_ORIGIN)
            self._document(pdf, f, r)
            scan = _Scan(pdf)
            steps = [("Fassungen", lambda: self._revisions(f, ctx, r)),
                     ("Kommentare", lambda: self._annotations(pdf, scan, f, ctx, r)),
                     ("Formular", lambda: self._forms(pdf, f, ctx, r)),
                     ("Signaturen", lambda: self._signatures(pdf, scan, f, r)),
                     ("Anhänge", lambda: self._attachments(pdf, scan, f, ctx, r)),
                     ("Skripte und Aktionen", lambda: self._actions(pdf, scan, r)),
                     ("Schriften", lambda: self._fonts(scan, r)),
                     ("Bearbeitungsdaten", lambda: self._pieceinfo(scan, r)),
                     ("Bilder und XMP", lambda: self._images_xmp(pdf, scan, f, ctx, r))]
            for label, step in steps:  # ein beschädigter Teil soll die übrigen nicht verhindern
                try:
                    step()
                except (pikepdf.PdfError, TypeError, ValueError, KeyError, AttributeError, OverflowError) as e:
                    r.add(G_DOC, "Hinweis", f"{label} nicht auswertbar (PDF beschädigt?): {type(e).__name__}: "
                                            f"{str(e).splitlines()[0][:150] if str(e) else ''}")
            if scan.truncated:
                r.add(G_DOC, "Hinweis", f"Nur die ersten {fmt.num(MAX_OBJECTS)} Objekte durchsucht")
        return r

    # --- Dokument -------------------------------------------------------------------------------------------

    def _document(self, pdf: pikepdf.Pdf, f: FileInput, r: AnalyzerResult) -> None:
        root = pdf.Root
        r.add(G_DOC, "PDF-Version", pdf.pdf_version)
        n = len(pdf.pages)
        r.add(G_DOC, "Seiten", fmt.num(n))
        sizes: Counter = Counter()
        thumbs = 0
        for page in list(pdf.pages)[:2000]:
            try:
                box = [float(x) for x in page.mediabox]
                rot = int(page.obj.get("/Rotate", 0)) % 180
            except (pikepdf.PdfError, ValueError, TypeError):
                continue  # nur das Papierformat dieser Seite fehlt
            w, h = abs(box[2] - box[0]) * 25.4 / 72, abs(box[3] - box[1]) * 25.4 / 72
            if rot == 90:
                w, h = h, w
            paper = _paper(w, h)
            sizes[f"{fmt.num(w)} × {fmt.num(h)} mm" + (f" ({paper})" if paper else "")] += 1
            if "/Thumb" in page.obj:
                thumbs += 1
        for label, count in sizes.most_common(5):
            letter = "USA" in label or "Kanada" in label
            r.add(G_DOC, "Seitenformat", label + (f" – {fmt.num(count)} Seiten" if len(sizes) > 1 else ""),
                  risk=RISK_INFO if letter else "",
                  note="Papierformat aus Nordamerika: Hinweis auf Herkunft oder Spracheinstellung" if letter else "")
        if thumbs:
            r.add(G_DOC, "Seiten-Vorschaubilder", f"{fmt.num(thumbs)} Seite(n)", risk=RISK_INFO,
                  note="kleine Bilder der Seiten; können einen älteren Stand der Seite zeigen")
        lang = _s(root.get("/Lang"))
        if lang:
            r.add(G_DOC, "Sprache", lang, risk=RISK_INFO)
        mark = root.get("/MarkInfo")
        if isinstance(mark, pikepdf.Dictionary) and bool(mark.get("/Marked", False)):
            r.add(G_DOC, "Getaggt (barrierefrei)", "ja", note="typisch für Export aus Word oder InDesign")
        ids = pdf.trailer.get("/ID")
        if isinstance(ids, pikepdf.Array) and len(ids) == 2:
            a, b = bytes(ids[0]).hex().upper(), bytes(ids[1]).hex().upper()
            r.add(G_DOC, "Dokument-ID", a, risk=RISK_INFO, cat=CAT_LINK_ID,
                  note="bleibt beim Bearbeiten gleich: verbindet Fassungen und Kopien desselben Dokuments")
            if b != a:
                r.add(G_DOC, "Fassungs-ID", b, risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="weicht von der Dokument-ID ab: das Dokument wurde nach dem Erstellen geändert")
        if pdf.is_encrypted:
            enc = pdf.encryption
            r.add(G_DOC, "Verschlüsselung", f"{enc.stream_method.name}, {enc.bits} Bit (nur Rechte-Passwort)",
                  note="lässt sich ohne Passwort öffnen; Einschränkungen wie Drucken/Kopieren")
        ocp = root.get("/OCProperties")
        if isinstance(ocp, pikepdf.Dictionary):
            names = {}
            for og in list(ocp.get("/OCGs", []))[:200]:
                if isinstance(og, pikepdf.Dictionary):
                    names[og.objgen] = _s(og.get("/Name"))
            off = set()
            d = ocp.get("/D")
            if isinstance(d, pikepdf.Dictionary):
                off = {o.objgen for o in d.get("/OFF", []) if isinstance(o, pikepdf.Dictionary)}
            if names:
                r.add(G_DOC, "Ebenen", ", ".join(v or "(ohne Namen)" for v in names.values())[:2000],
                      risk=RISK_WARN, cat=CAT_TEXT, note="Ebenennamen stammen oft aus dem Grafikprogramm")
            hidden = [names[k] or "(ohne Namen)" for k in names if k in off]
            if hidden:
                r.add(G_DOC, "Ausgeblendete Ebenen", ", ".join(hidden)[:2000], risk=RISK_WARN, cat=CAT_HIDDEN,
                      note="Inhalt ist in der Datei, wird beim Ansehen aber nicht gezeigt")
                r.warnings.append(f"PDF hat {len(hidden)} ausgeblendete Ebene(n): Inhalt beim Ansehen unsichtbar")
        if "/Collection" in root:
            r.add(G_DOC, "PDF-Portfolio", "ja", note="Sammlung mehrerer Dateien in einem PDF (siehe Anhänge)")

    # --- Fassungen --------------------------------------------------------------------------------------------

    def _revisions(self, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        ends = _eofs(f.data, f.size)
        if len(ends) <= 1:
            return
        trailing = f.size - ends[-1]
        if self.is_revision:
            r.add(G_REV, "Hinweis", f"diese Fassung enthält {len(ends) - 1} noch ältere")
            return
        r.add(G_REV, "Gespeicherte Fassungen", f"{len(ends)} (die Datei wurde {len(ends) - 1}× nachträglich "
                                               "geändert, ältere Stände stehen noch darin)", risk=RISK_WARN,
              note="jede frühere Fassung lässt sich wiederherstellen, samt Inhalt und Metadaten von damals")
        r.warnings.append(f"PDF enthält {len(ends) - 1} frühere Fassung(en) (inkrementell gespeichert)")
        infos = []
        if f.size <= MAX_REV_BYTES:
            for end in ends[:MAX_REVISIONS]:
                infos.append(_rev_info(bytes(f.data[:end])))
        prev: dict | None = None
        for i, end in enumerate(ends[:MAX_REVISIONS], 1):
            info = infos[i - 1] if infos else {}
            parts = [f"bis Byte {fmt.num(end)}"]
            if info.get("error"):
                parts.append("nicht einzeln lesbar")
            if info.get("pages") is not None:
                parts.append(f"{fmt.num(info['pages'])} Seite(n)")
            for key in ("ModDate", "Producer"):
                if info.get(key):
                    parts.append(pdf_date(info[key]) if key == "ModDate" else info[key])
            last = i == len(ends)
            r.add(G_REV, f"Fassung {i}" + (" (aktuell)" if last else ""), ", ".join(parts))
            if prev is not None and info:
                for key, label in (("Author", "Autor"), ("Title", "Titel"), ("Subject", "Betreff"),
                                   ("Keywords", "Schlagwörter"), ("Creator", "Erstellt mit"),
                                   ("Producer", "PDF-Erzeuger")):
                    old, new = prev.get(key, ""), info.get(key, "")
                    if old != new and (old or new):
                        cat = CAT_SOFTWARE if key in ("Creator", "Producer") else (
                            CAT_PERSON if key == "Author" else CAT_TEXT)
                        r.add(G_REV, f"Fassung {i}: {label} geändert", f"„{old or '–'}“ → „{new or '–'}“",
                              risk=RISK_INFO if cat == CAT_SOFTWARE else RISK_WARN, cat=cat)
                if prev.get("pages") is not None and info.get("pages") is not None and prev["pages"] != info["pages"]:
                    r.add(G_REV, f"Fassung {i}: Seitenzahl", f"{prev['pages']} → {info['pages']}")
            if info:
                prev = info
            if not last:
                r.children.append(EmbeddedItem(f"Fassung {i} von {len(ends)}.pdf", REV_ORIGIN, end, offset=0,
                                               note=f"Stand bis Byte {fmt.num(end)}"))
        if len(ends) > MAX_REVISIONS:
            r.add(G_REV, "Hinweis", f"nur die ersten {MAX_REVISIONS} Fassungen einzeln aufgeführt")
        if not infos:
            r.add(G_REV, "Hinweis", "Datei zu groß für den Vergleich der Fassungen")
        if trailing > 16:
            r.add(G_REV, "Daten nach der letzten Fassung", fmt.size(trailing), risk=RISK_WARN,
                  note="gehören zu keiner Fassung (siehe „Angehängte Daten“)")

    # --- Kommentare --------------------------------------------------------------------------------------------

    def _annotations(self, pdf: pikepdf.Pdf, scan: _Scan, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        counts: Counter = Counter()
        authors: list[str] = []
        shown = 0
        redact = 0
        for page_no, annot in scan.annots:
            sub = _name(annot, "/Subtype")
            if sub in _SKIP_ANNOTS or not sub:
                continue
            label = _ANNOT_LABELS.get(sub, sub)
            counts[label] += 1
            if shown >= MAX_ANNOTS:
                continue
            shown += 1
            where = f"Seite {page_no}: {label}" if page_no else label
            if sub == "Redact":
                redact += 1
                r.add(G_ANNOT, where, "Bereich ist nur markiert, nicht entfernt", risk=RISK_WARN, cat=CAT_HIDDEN,
                      note="die Schwärzung wurde nie angewendet: Text und Bilder darunter stehen noch in der Datei")
            author = _s(annot.get("/T"), 300)
            text = _s(annot.get("/Contents"))
            subj = _s(annot.get("/Subj"), 300)
            when = annot.get("/M") or annot.get("/CreationDate")
            if text:
                r.add(G_ANNOT, where, text, risk=RISK_WARN, cat=CAT_TEXT)
            elif not author and sub != "Redact":
                r.add(G_ANNOT, where, subj or "(ohne Text)")
            if author:
                r.add(G_ANNOT, f"{where} – Autor", author, risk=RISK_WARN, cat=CAT_PERSON,
                      note="Name aus dem Benutzerkonto oder den Einstellungen des PDF-Programms")
                if author not in authors:
                    authors.append(author)
            if when is not None:
                r.add(G_ANNOT, f"{where} – Zeit", pdf_date(_s(when)), risk=RISK_INFO, cat=CAT_TIME)
        if counts:
            r.add(G_ANNOT, "Anzahl", ", ".join(f"{fmt.num(n)}× {k}" for k, n in counts.most_common()))
        if len(authors) > 1:
            r.add(G_ANNOT, "Alle Autoren", ", ".join(authors[:30]), risk=RISK_WARN, cat=CAT_PERSON)
        if redact:
            r.warnings.append(f"PDF hat {redact} nicht angewendete Schwärzung(en): der Text darunter ist noch lesbar")
        if authors:
            r.warnings.append(f"PDF-Kommentare mit Autorennamen ({len(authors)} Person(en))")

    # --- Formulare --------------------------------------------------------------------------------------------

    def _forms(self, pdf: pikepdf.Pdf, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        acro = pdf.Root.get("/AcroForm")
        if not isinstance(acro, pikepdf.Dictionary):
            return
        fields: list[tuple[str, str, str]] = []
        seen: set = set()

        def walk(node, prefix: str, ft: str, depth: int) -> None:
            if depth > 20 or len(fields) >= 5000 or not isinstance(node, pikepdf.Dictionary):
                return
            if node.is_indirect:
                if node.objgen in seen:
                    return
                seen.add(node.objgen)
            name = _s(node.get("/T"), 200)
            full = f"{prefix}.{name}" if prefix and name else (name or prefix)
            ft = _name(node, "/FT") or ft
            kids = node.get("/Kids")
            if isinstance(kids, pikepdf.Array) and any(isinstance(k, pikepdf.Dictionary) and "/T" in k for k in kids):
                for k in kids:
                    walk(k, full, ft, depth + 1)
                return
            v = node.get("/V")
            fields.append((full, ft, "" if v is None else _s(v)))

        for top in list(acro.get("/Fields", []))[:5000]:
            walk(top, "", "", 0)
        types = {"Tx": "Textfeld", "Btn": "Schaltfläche/Kästchen", "Ch": "Auswahl", "Sig": "Signatur"}
        filled = [(n, t, v) for n, t, v in fields if v and v not in ("Off", "") and t != "Sig"]
        if fields:
            r.add(G_FORM, "Formularfelder", f"{fmt.num(len(fields))}, davon {fmt.num(len(filled))} ausgefüllt")
        for n, t, v in filled[:MAX_FIELDS]:
            r.add(G_FORM, n or "(ohne Namen)", v, risk=RISK_WARN, cat=CAT_TEXT,
                  note=f"{types.get(t, t)}: eingetragener Wert" if t else "eingetragener Wert")
        if filled:
            r.warnings.append(f"Ausgefülltes PDF-Formular ({len(filled)} Feld(er) mit Werten)")
        xfa = acro.get("/XFA")
        if xfa is not None:
            r.add(G_FORM, "XFA-Formular", "ja (Formular als XML, Daten im Teil „datasets“)", risk=RISK_INFO)
            data = b""
            try:
                if isinstance(xfa, pikepdf.Stream):
                    data = xfa.read_bytes()
                elif isinstance(xfa, pikepdf.Array):
                    data = b"".join(x.read_bytes() for x in xfa if isinstance(x, pikepdf.Stream))
            except pikepdf.PdfError:
                r.unread(G_FORM, ["XFA"])
            if data:
                add_child(f, ctx, r.children, "xfa.xml", data, "PDF (XFA-Formular)")

    # --- Signaturen ---------------------------------------------------------------------------------------------

    def _signatures(self, pdf: pikepdf.Pdf, scan: _Scan, f: FileInput, r: AnalyzerResult) -> None:
        perms = pdf.Root.get("/Perms")
        rights = {v.objgen for v in (perms.values() if isinstance(perms, pikepdf.Dictionary) else [])
                  if isinstance(v, pikepdf.Dictionary) and v.is_indirect}
        personal = 0
        for i, sig in enumerate(scan.sigs[:50], 1):
            pre = f"Signatur {i}" if len(scan.sigs) > 1 else "Signatur"
            if sig.is_indirect and sig.objgen in rights:
                # Nutzungsrechte (z. B. „Reader Extensions“): vom Hersteller des Formulars, keine Person
                r.add(G_SIG, f"{pre}: Art", "Nutzungsrechte-Signatur (schaltet Funktionen im PDF-Programm frei)",
                      note="stammt vom Programm, mit dem das Formular erstellt wurde, nicht von einer Person")
                when = _s(sig.get("/M"))
                if when:
                    r.add(G_SIG, f"{pre}: Zeit", pdf_date(when), risk=RISK_INFO, cat=CAT_TIME)
                continue
            personal += 1
            for key, label, cat, risk in (("/Name", "Name", CAT_PERSON, RISK_WARN),
                                          ("/M", "Zeit", CAT_TIME, RISK_INFO),
                                          ("/Reason", "Grund", CAT_TEXT, RISK_WARN),
                                          ("/Location", "Ort", CAT_TEXT, RISK_WARN),
                                          ("/ContactInfo", "Kontakt", CAT_PERSON, RISK_WARN)):
                v = _s(sig.get(key), 500)
                if v:
                    r.add(G_SIG, f"{pre}: {label}", pdf_date(v) if key == "/M" else v, risk=risk, cat=cat)
            sub = _name(sig, "/SubFilter") or _name(sig, "/Filter")
            if sub:
                r.add(G_SIG, f"{pre}: Verfahren", sub)
            prop = sig.get("/Prop_Build")
            if isinstance(prop, pikepdf.Dictionary):
                app = prop.get("/App")
                if isinstance(app, pikepdf.Dictionary) and app.get("/Name") is not None:
                    r.add(G_SIG, f"{pre}: Signiert mit", _s(app.get("/Name")) +
                          (f" {_s(app.get('/REx'))}" if app.get("/REx") is not None else ""),
                          risk=RISK_INFO, cat=CAT_SOFTWARE)
            contents = sig.get("/Contents")
            if isinstance(contents, pikepdf.String):
                names = cert_names(bytes(contents), limit=24)
                if names:
                    r.add(G_SIG, f"{pre}: Zertifikat", "; ".join(names), risk=RISK_WARN, cat=CAT_PERSON,
                          note="Namen aus den Zertifikaten (Aussteller und Inhaber), oft mit E-Mail-Adresse")
            br = sig.get("/ByteRange")
            if isinstance(br, pikepdf.Array) and len(br) == 4:
                try:
                    covered = int(br[2]) + int(br[3])
                except (TypeError, ValueError):
                    covered = 0
                if covered and covered < f.size - 2:
                    r.add(G_SIG, f"{pre}: Abdeckung", f"bis Byte {fmt.num(covered)} von {fmt.num(f.size)}",
                          risk=RISK_INFO, note="nach dem Signieren wurde die Datei noch geändert (spätere Fassung)")
        if personal:
            r.warnings.append(f"PDF ist digital signiert ({personal} Signatur(en), mit Namen im Zertifikat)")

    # --- Anhänge ---------------------------------------------------------------------------------------------

    def _attachments(self, pdf: pikepdf.Pdf, scan: _Scan, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        specs: dict = {}
        try:
            for key, spec in pdf.attachments.items():
                specs[spec.obj.objgen if spec.obj.is_indirect else ("n", key)] = (key, spec.obj)
        except (pikepdf.PdfError, KeyError, ValueError, TypeError):
            r.unread(G_ATT, ["EmbeddedFiles"])
        for page_no, annot in scan.annots:
            if _name(annot, "/Subtype") == "FileAttachment" and isinstance(annot.get("/FS"), pikepdf.Dictionary):
                fs = annot.FS
                k = fs.objgen if fs.is_indirect else ("a", page_no, len(specs))
                specs.setdefault(k, (f"Seite {page_no}", fs))
        for _, (key, fs) in list(specs.items())[:200]:
            name = _s(fs.get("/UF")) or _s(fs.get("/F")) or str(key)
            ef = fs.get("/EF")
            stream = None
            if isinstance(ef, pikepdf.Dictionary):
                stream = ef.get("/UF") or ef.get("/F")
            parts = []
            data = b""
            if isinstance(stream, pikepdf.Stream):
                try:
                    data = stream.read_bytes()
                except pikepdf.PdfError as e:
                    parts.append(f"nicht lesbar ({e})")
                params = stream.get("/Params")
                if isinstance(params, pikepdf.Dictionary):
                    for k2, lab in (("/CreationDate", "erstellt"), ("/ModDate", "geändert")):
                        if params.get(k2) is not None:
                            parts.append(f"{lab} {pdf_date(_s(params.get(k2)))}")
            desc = _s(fs.get("/Desc"), 500)
            r.add(G_ATT, name, fmt.size(len(data)) + (f", {', '.join(parts)}" if parts else "") +
                  (f" – „{desc}“" if desc else ""), risk=RISK_INFO, note="eingebettete Datei (wird mit untersucht)")
            if "/" in name or "\\" in name:
                add_path(r, G_ATT, "Pfad im Anhangsnamen", name, "Pfad vom Rechner, auf dem die Datei angehängt wurde")
            if data and not self.is_revision:
                base = re.split(r"[\\/]", name)[-1] or "anhang.bin"
                add_child(f, ctx, r.children, base, data, "PDF-Anhang")
        if specs:
            r.warnings.append(f"PDF enthält {len(specs)} angehängte Datei(en)")

    # --- Skripte und Aktionen -------------------------------------------------------------------------------------

    def _actions(self, pdf: pikepdf.Pdf, scan: _Scan, r: AnalyzerResult) -> None:
        scripts: dict[str, str] = {}
        for where, code in scan.js:
            h = hashlib.sha1(code.encode("utf-8", "replace")).hexdigest()
            scripts.setdefault(h, f"{where}: {code}")
        for i, text in enumerate(scripts.values(), 1):
            r.add(G_ACT, f"JavaScript {i}", text[:MAX_JS] + (" …" if len(text) > MAX_JS else ""), risk=RISK_WARN,
                  note="läuft beim Öffnen oder Klicken im PDF-Programm; kann melden, wann und wo das PDF geöffnet wird")
        if scripts:
            r.warnings.append(f"PDF enthält JavaScript ({len(scripts)} Skript(e))")
        for kind, target in scan.launch[:50]:
            add_path(r, G_ACT, kind, target, "öffnet eine Datei oder ein Programm auf dem Rechner")
        if any(k.startswith("Programm starten") for k, _ in scan.launch):
            r.warnings.append("PDF enthält eine Aktion, die ein Programm startet (Launch)")
        for target in scan.submit[:20]:
            r.add(G_ACT, "Formular senden an", target, risk=RISK_WARN,
                  note="eingetragene Daten werden beim Klicken an diese Adresse geschickt")
        local = [u for u in scan.uris if u.lower().startswith("file:")]
        for u in local[:50]:
            add_path(r, G_ACT, "Verweis auf lokale Datei", u)
        mails = sorted({u[7:].split("?")[0] for u in scan.uris if u.lower().startswith("mailto:")})
        if mails:
            r.add(G_ACT, "E-Mail-Verweise", ", ".join(mails[:30]), risk=RISK_WARN, cat=CAT_PERSON)
        web = [u for u in scan.uris if u.lower().startswith(("http:", "https:"))]
        if web:
            hosts = Counter(urlsplit(u).hostname or "?" for u in web)
            r.add(G_ACT, "Verweise ins Internet", f"{fmt.num(len(web))} Links zu {fmt.num(len(hosts))} Adresse(n): " +
                  ", ".join(h for h, _ in hosts.most_common(15)) + (" …" if len(hosts) > 15 else ""),
                  note="Links im Dokument (werden nur beim Anklicken aufgerufen)")
        open_action = pdf.Root.get("/OpenAction")
        if isinstance(open_action, pikepdf.Dictionary) and _name(open_action, "/S"):
            r.add(G_ACT, "Aktion beim Öffnen", _name(open_action, "/S"),
                  risk=RISK_WARN if _name(open_action, "/S") in ("JavaScript", "Launch", "URI", "SubmitForm") else "")

    # --- Schriften ------------------------------------------------------------------------------------------------

    def _fonts(self, scan: _Scan, r: AnalyzerResult) -> None:
        fonts: dict[str, list] = {}
        for font in scan.fonts:
            base = _name(font, "/BaseFont") or _s(font.get("/Name"))
            sub = _name(font, "/Subtype")
            if sub == "CIDFontType0" or sub == "CIDFontType2":
                continue  # Teil einer Type0-Schrift, dort gezählt
            subset = bool(re.match(r"^[A-Z]{6}\+", base))
            name = base[7:] if subset else base
            desc = font.get("/FontDescriptor")
            if sub == "Type0":
                desc_fonts = font.get("/DescendantFonts")
                if isinstance(desc_fonts, pikepdf.Array) and len(desc_fonts) and \
                        isinstance(desc_fonts[0], pikepdf.Dictionary):
                    desc = desc_fonts[0].get("/FontDescriptor")
            embedded = sub == "Type3" or (isinstance(desc, pikepdf.Dictionary) and
                                          any(k in desc for k in ("/FontFile", "/FontFile2", "/FontFile3")))
            entry = fonts.setdefault(name or "(ohne Namen)", [sub, embedded, subset, 0])
            entry[1] = entry[1] or embedded
            entry[2] = entry[2] or subset
            entry[3] += 1
        if not fonts:
            return
        missing = 0
        for name, (sub, embedded, subset, _) in sorted(fonts.items())[:200]:
            state = "eingebettet (nur benutzte Zeichen)" if embedded and subset else (
                "eingebettet" if embedded else "nicht eingebettet")
            if not embedded:
                missing += 1
            r.add(G_FONT, name, f"{sub}, {state}")
        r.add(G_FONT, "Anzahl", f"{fmt.num(len(fonts))} Schrift(en)" +
              (f", {fmt.num(missing)} nicht eingebettet" if missing else ""),
              note="Schriftnamen verraten Programme und installierte Schriften (z. B. Firmenschriften)")

    # --- Programmdaten -------------------------------------------------------------------------------------------

    def _pieceinfo(self, scan: _Scan, r: AnalyzerResult) -> None:
        apps: dict[str, list[int]] = {}
        for pi in scan.pieceinfo:
            for key in list(pi.keys())[:30]:
                entry = apps.setdefault(key[1:], [0, 0])
                entry[0] += 1
                d = pi.get(key)
                if isinstance(d, pikepdf.Dictionary):
                    priv = d.get("/Private")
                    if isinstance(priv, pikepdf.Dictionary):
                        for k in list(priv.keys())[:2000]:
                            v = priv.get(k)
                            if isinstance(v, pikepdf.Stream):
                                entry[1] += int(v.get("/Length", 0))
        for app, (n, size) in apps.items():
            label = {"Illustrator": "Adobe Illustrator", "AdobePhotoshop": "Adobe Photoshop",
                     "InDesign": "Adobe InDesign"}.get(app, app)
            r.add(G_DOC, f"Programmdaten: {label}", f"an {fmt.num(n)} Stelle(n)" +
                  (f", {fmt.size(size, exact=False)}" if size else ""), risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="private Daten des Programms (PieceInfo); bei Illustrator oft die ganze bearbeitbare "
                       "Datei mit allen Ebenen" if app == "Illustrator" else "private Daten des Programms (PieceInfo)")
            if app == "Illustrator" and size > 10_000:
                r.warnings.append("PDF enthält die bearbeitbare Illustrator-Datei (auch ausgeblendete Ebenen)")

    # --- Bilder und Objekt-XMP --------------------------------------------------------------------------------

    def _images_xmp(self, pdf: pikepdf.Pdf, scan: _Scan, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        kinds: Counter = Counter()
        extracted = 0
        broken: list[str] = []
        for img in scan.images:
            filters = img.get("/Filter")
            flist = [str(x)[1:] for x in filters] if isinstance(filters, pikepdf.Array) else (
                [str(filters)[1:]] if isinstance(filters, pikepdf.Name) else [])
            last = flist[-1] if flist else ""
            kinds[{"DCTDecode": "JPEG", "JPXDecode": "JPEG 2000", "JBIG2Decode": "JBIG2",
                   "CCITTFaxDecode": "Fax (CCITT)"}.get(last, "unkomprimiert/Flate")] += 1
            if self.is_revision or extracted >= MAX_IMAGES or last not in ("DCTDecode", "JPXDecode"):
                continue
            try:
                if len(flist) == 1:
                    data = img.read_raw_bytes()
                else:
                    data = img.read_bytes(decode_level=pikepdf.StreamDecodeLevel.generalized)
            except pikepdf.PdfError:
                broken.append(f"bild_{img.objgen[0]}")
                continue
            ext = "jpg" if last == "DCTDecode" else "jp2"
            if add_child(f, ctx, r.children, f"bild_{img.objgen[0]}.{ext}", data, "PDF (eingebettetes Bild)",
                         note="Bilddaten unverändert, so wie sie eingefügt wurden"):
                extracted += 1
        if kinds:
            r.add(G_DOC, "Bilder", ", ".join(f"{fmt.num(n)}× {k}" for k, n in kinds.most_common()),
                  note="JPEG-Bilder stehen meist unverändert im PDF, samt ihren Metadaten (werden mit untersucht)")
        root_md = pdf.Root.get("/Metadata")
        root_gen = root_md.objgen if isinstance(root_md, pikepdf.Stream) else None
        n = 0
        for md in scan.xmp:
            if md.objgen == root_gen or n >= 20 or self.is_revision:
                continue
            try:
                data = md.read_bytes()
            except pikepdf.PdfError:
                broken.append(f"xmp_objekt_{md.objgen[0]}")
                continue
            if add_child(f, ctx, r.children, f"xmp_objekt_{md.objgen[0]}.xmp", data, "PDF (XMP an einem Objekt)",
                         note="Metadaten eines eingefügten Bildes oder einer Seite"):
                n += 1
        r.unread(G_DOC, broken + scan.broken)
        if n:
            r.add(G_DOC, "XMP an Objekten", f"{fmt.num(n)}× (z. B. von eingefügten Bildern; werden mit untersucht)",
                  risk=RISK_INFO)


def _rev_info(data: bytes) -> dict:
    """Info-Bereich und Seitenzahl einer Fassung (abgeschnittene Kopie der Datei)."""
    try:
        with pikepdf.open(io.BytesIO(data), suppress_warnings=True) as p:
            info: dict = {"pages": len(p.pages)}
            for key in ("Author", "Title", "Subject", "Keywords", "Creator", "Producer", "ModDate", "CreationDate"):
                v = p.docinfo.get("/" + key) if p.docinfo is not None else None
                if v is not None:
                    info[key] = _s(v, 300)
            return info
    except (pikepdf.PdfError, pikepdf.PasswordError, OSError, ValueError, KeyError) as e:
        return {"error": str(e)}


class _Scan:
    """Ein Durchgang über alle Objekte: Schriften, Kommentare, Signaturen, Skripte, Bilder, PieceInfo …"""

    def __init__(self, pdf: pikepdf.Pdf):
        self.fonts: list = []
        self.annots: list[tuple[int, pikepdf.Dictionary]] = []
        self.sigs: list = []
        self.js: list[tuple[str, str]] = []
        self.launch: list[tuple[str, str]] = []
        self.submit: list[str] = []
        self.uris: list[str] = []
        self.images: list = []
        self.xmp: list = []
        self.pieceinfo: list = []
        self.truncated = False
        self.broken: list[str] = []  # Objekte mit beschädigten Einträgen
        self._seen: set = set()
        self._sig_seen: set = set()
        page_of: dict = {}
        for i, page in enumerate(pdf.pages, 1):
            annots = page.obj.get("/Annots")
            if isinstance(annots, pikepdf.Array):
                for a in annots:
                    if isinstance(a, pikepdf.Dictionary):
                        if a.is_indirect:
                            page_of[a.objgen] = i
                        else:
                            self._annot(i, a)
            if len(self.annots) > 20_000:
                break
        self._page_of = page_of
        for count, obj in enumerate(pdf.objects):
            if count >= MAX_OBJECTS:
                self.truncated = True
                break
            self._visit(obj, 0)

    def _annot(self, page: int, a) -> None:
        if len(self.annots) < 20_000:
            self.annots.append((page, a))

    def _visit(self, obj, depth: int) -> None:
        if depth > 8 or not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
            return
        if obj.is_indirect:
            if depth and obj.objgen in self._seen:
                return
            self._seen.add(obj.objgen)
        if isinstance(obj, pikepdf.Array):
            for x in list(obj)[:500]:
                if isinstance(x, (pikepdf.Dictionary, pikepdf.Array)) and not x.is_indirect:
                    self._visit(x, depth + 1)
            return
        self._classify(obj)
        for key in list(obj.keys())[:200]:
            try:
                v = obj.get(key)
            except (pikepdf.PdfError, TypeError, ValueError):  # beschädigte Schlüssel (z. B. falsche Kodierung)
                self.broken.append("{} {} R".format(*obj.objgen))
                continue
            if isinstance(v, (pikepdf.Dictionary, pikepdf.Array)) and not v.is_indirect:
                self._visit(v, depth + 1)  # Streams sind immer indirekt und kommen über pdf.objects

    def _classify(self, d) -> None:
        typ = _name(d, "/Type")
        sub = _name(d, "/Subtype")
        if ("/BaseFont" in d and (typ == "Font" or sub in _FONT_TYPES)) or (typ == "Font" and sub == "Type3"):
            self.fonts.append(d)
        if (typ == "Annot" or ("/Rect" in d and sub in _ANNOT_LABELS)) and sub:
            if d.is_indirect:
                self._annot(self._page_of.get(d.objgen, 0), d)
        if typ == "Sig" or ("/ByteRange" in d and "/Contents" in d):
            key = d.objgen if d.is_indirect else id(d)
            if key not in self._sig_seen:
                self._sig_seen.add(key)
                self.sigs.append(d)
        if isinstance(d, pikepdf.Stream):
            if sub == "Image":
                self.images.append(d)
            elif typ == "Metadata" and sub == "XML":
                self.xmp.append(d)
        if "/PieceInfo" in d and isinstance(d.get("/PieceInfo"), pikepdf.Dictionary):
            self.pieceinfo.append(d.PieceInfo)
        s = _name(d, "/S")
        if not s:
            return
        if s == "JavaScript" and "/JS" in d:
            code = _s(d.get("/JS"), 200_000)
            if code.strip():
                self.js.append(("Skript", code))
        elif s == "Launch":
            target = d.get("/F") if "/F" in d else d.get("/Win")
            if isinstance(target, pikepdf.Dictionary):
                target = target.get("/F") or target.get("/UF")
            self.launch.append(("Programm starten (Launch)", _s(target, 500) or "(ohne Ziel)"))
        elif s in ("GoToR", "GoToE", "ImportData"):
            target = d.get("/F")
            if isinstance(target, pikepdf.Dictionary):
                target = target.get("/UF") or target.get("/F")
            t = _s(target, 500)
            if t:
                self.launch.append(("Verweis auf andere Datei", t))
        elif s == "URI":
            u = _s(d.get("/URI"), 2000)
            if u and len(self.uris) < 5000:
                self.uris.append(u)
        elif s == "SubmitForm":
            t = d.get("/F")
            if isinstance(t, pikepdf.Dictionary):
                t = t.get("/F")
            self.submit.append(_s(t, 500) or "(ohne Ziel)")
