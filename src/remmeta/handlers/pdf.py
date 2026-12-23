"""PDF bereinigen (PLAN.md Abschnitt 5.2) mit pikepdf/qpdf.

Das PDF wird immer **komplett neu geschrieben**: Nur Objekte, die vom Katalog aus erreichbar sind, kommen mit. Damit
fallen frühere (inkrementell gespeicherte) Fassungen und verwaiste Objekte weg. Vorher werden Dokumentangaben, XMP,
Programmdaten (PieceInfo), Anhänge, JavaScript, Kommentare und Signaturen entfernt; Katalog, Seiten und Trailer behalten
nur Einträge aus der PDF-Norm. Eingebettete JPEGs verlieren ihre Metadaten ohne Neukodierung, Farbprofile werden wie
bei Bildern entschärft (``icc``).

Seiteninhalte bleiben Byte für Byte gleich (wird nachgeprüft). Nie ExifTool zum Schreiben verwenden: das hängt nur an,
die alten Werte blieben in der Datei.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..core.detect import FileKind
from . import icc, jpegseg
from .base import CleanError, HandlerResult, Options, Unsupported

# Einträge laut Norm (ISO 32000-2), die bleiben dürfen; alles andere im Katalog bzw. an Seiten ist privat oder heikel
_CATALOG = {"/Type", "/Version", "/Extensions", "/Pages", "/PageLabels", "/Names", "/Dests", "/ViewerPreferences",
            "/PageLayout", "/PageMode", "/Outlines", "/Threads", "/OpenAction", "/URI", "/AcroForm", "/StructTreeRoot",
            "/MarkInfo", "/Lang", "/OutputIntents", "/OCProperties", "/Requirements", "/NeedsRendering"}
_PAGE = {"/Type", "/Parent", "/Resources", "/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/BoxColorInfo",
         "/Contents", "/Rotate", "/Group", "/B", "/Dur", "/Trans", "/Annots", "/StructParents", "/PZ", "/SeparationInfo",
         "/Tabs", "/PresSteps", "/UserUnit", "/VP"}
_NAMES = {"/Dests", "/AP", "/Pages", "/Templates", "/IDS", "/URLS", "/AlternatePresentations", "/Renditions"}

# Kommentare und Markierungen; die sichtbaren (Textfelder, Zeichnungen, Stempel) werden im Bericht extra genannt
_NOTES = {"/Text", "/Popup", "/Highlight", "/Underline", "/Squiggly", "/StrikeOut", "/Caret", "/Redact", "/Projection"}
_VISIBLE = {"/FreeText", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine", "/Stamp", "/Ink"}
_ATTACHED = {"/FileAttachment", "/Sound"}
_MEDIA = {"/Screen", "/Movie", "/RichMedia", "/3D"}

_USER_PATH = re.compile(r"(?i)(?:(?<![a-z])[a-z]:[\\/]|file:/|\\\\[\w.-]+\\|/(?:users|home)/)")
_PATH_DIR = re.compile(r"(?i)(?:(?:file:/+)?(?<![a-z])[a-z]:[\\/]|\\\\|/(?:users|home)/)[^\r\n]*[\\/]")
_MAX_DEPTH = 60


def _load():
    try:
        import pikepdf
    except (ImportError, OSError) as e:
        raise Unsupported("Der PDF-Baustein (pikepdf) lässt sich nicht laden, vermutlich blockiert ihn Windows (Smart "
                          f"App Control). PDF kann deshalb gerade nicht bereinigt werden ({e})") from e
    return pikepdf


class PdfHandler:
    name = "PDF"

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind == "pdf"

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        pikepdf = _load()
        res = HandlerResult()
        try:
            pdf = pikepdf.open(src, suppress_warnings=True)
        except pikepdf.PasswordError as e:
            raise Unsupported("Passwortgeschütztes PDF: bitte zuerst ohne Passwort speichern") from e
        except (pikepdf.PdfError, ValueError) as e:
            raise CleanError(f"PDF beschädigt: {e}") from e
        with pdf:
            if pdf.is_encrypted:
                raise Unsupported("Verschlüsseltes PDF (mit Einschränkungen, z. B. beim Drucken oder Kopieren) wird "
                                  "nicht unterstützt")
            try:
                before = _content_hashes(pikepdf, pdf)
                _Cleaner(pikepdf, pdf, res).run(src)
                # zweimal schreiben: qpdf ordnet Einträge erst beim zweiten Mal endgültig an; sonst wäre eine Kopie der
                # Kopie nicht bytegleich und ein zweiter Durchlauf erkennte sie nicht als schon bereinigt
                first = dst.with_name(dst.stem + ".erst" + dst.suffix)
                _save(pikepdf, pdf, first)
                try:
                    with pikepdf.open(first, suppress_warnings=True) as again:
                        _save(pikepdf, again, dst)
                finally:
                    first.unlink(missing_ok=True)
            except (pikepdf.PdfError, pikepdf.ForeignObjectError, ValueError, TypeError, KeyError, AttributeError,
                    RecursionError) as e:
                raise CleanError(f"PDF ließ sich nicht neu schreiben: {type(e).__name__}: {e}") from e
        _verify(pikepdf, dst, before)
        return res


def _save(pikepdf, pdf, path: Path) -> None:
    pdf.save(path, static_id=True, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
             linearize=False)


def _content_hashes(pikepdf, pdf) -> list[str]:
    """Je Seite eine Prüfsumme über den dekodierten Seiteninhalt."""
    out = []
    for page in pdf.pages:
        h = hashlib.sha256()
        contents = page.obj.get("/Contents")
        for part in (contents if isinstance(contents, pikepdf.Array) else [contents]):
            if isinstance(part, pikepdf.Stream):
                try:
                    h.update(part.read_bytes())
                except pikepdf.PdfError:  # nicht dekodierbar: roh vergleichen
                    h.update(part.read_raw_bytes())
                h.update(b"\n")
        out.append(h.hexdigest())
    return out


def _verify(pikepdf, dst: Path, before: list[str]) -> None:
    try:
        with pikepdf.open(dst, suppress_warnings=True) as pdf:
            after = _content_hashes(pikepdf, pdf)
            dirty = "/Info" in pdf.trailer or "/Metadata" in pdf.Root
    except pikepdf.PdfError as e:
        raise CleanError(f"Bereinigte Kopie ist kein gültiges PDF ({e}) – abgebrochen.") from e
    if len(after) != len(before):
        raise CleanError("Die Kopie hat eine andere Seitenzahl als das Original – abgebrochen.")
    if after != before:
        raise CleanError("Der Seiteninhalt der Kopie weicht vom Original ab – abgebrochen.")
    if dirty:
        raise CleanError("Die Kopie enthält noch Dokumentangaben – abgebrochen.")


class _Cleaner:
    def __init__(self, pikepdf, pdf, res: HandlerResult) -> None:
        self.p, self.pdf, self.res = pikepdf, pdf, res
        self.gone: Counter[str] = Counter()  # Bezeichnung → Anzahl
        self.hints: list[str] = []
        self.paths: list[str] = []
        self.profiles: set[tuple[int, int]] = set()

    # --- kleine Helfer ------------------------------------------------------------------------------------

    def _dict(self, x: Any) -> bool:
        return isinstance(x, (self.p.Dictionary, self.p.Stream))

    def _drop(self, d, key: str, label: str = "") -> bool:
        if key not in d:
            return False
        del d[key]
        if label:
            self.gone[label] += 1
        return True

    def _sub(self, d, key: str) -> str:
        v = d.get(key)
        return str(v) if isinstance(v, self.p.Name) else ""

    # --- Ablauf -------------------------------------------------------------------------------------------

    def run(self, src: Path) -> None:
        self._trailer(src)
        self._catalog()
        self._pages()
        self._form()
        for i, obj in enumerate(self.pdf.objects):
            if isinstance(obj, (self.p.Dictionary, self.p.Stream, self.p.Array)):
                self._walk(obj, 0)
        self._walk(self.pdf.Root, 0)
        self._report()

    def _trailer(self, src: Path) -> None:
        if "/Info" in self.pdf.trailer:
            self._drop(self.pdf.trailer, "/Info", "Dokumentangaben (Autor, Titel, Programm, Zeiten)")
        for key in list(self.pdf.trailer.keys()):
            if key not in ("/Root", "/Size", "/ID", "/Prev", "/XRefStm", "/Type", "/W", "/Index", "/Length", "/Filter",
                           "/DecodeParms"):
                self._drop(self.pdf.trailer, key, f"Eintrag am Dateiende ({key[1:]})")
        n = _revisions(src)
        if n > 1:
            self.gone[f"Frühere Fassungen des Dokuments ({n - 1})"] += 1

    def _catalog(self) -> None:
        root = self.pdf.Root
        self._drop(root, "/Metadata", "XMP-Metadaten des Dokuments")
        self._drop(root, "/PieceInfo", "Programmdaten (PieceInfo)")
        self._drop(root, "/Perms", "Signatur: Nutzungsrechte")
        self._drop(root, "/DSS", "Signatur: Zertifikate und Prüfdaten")
        self._drop(root, "/AF", "Zugeordnete Dateien")
        if self._drop(root, "/Collection", "PDF-Portfolio (Übersicht der Anhänge)"):
            self.hints.append("Das PDF war ein Portfolio: Die enthaltenen Dateien sind in der Kopie nicht mehr dabei.")
        self._drop(root, "/AA", "Automatische Aktionen")
        action = root.get("/OpenAction")
        if self._dict(action) and self._sub(action, "/S") not in ("/GoTo", ""):
            self._drop(root, "/OpenAction", "JavaScript oder Aktion beim Öffnen")
        for key in [k for k in root.keys() if k not in _CATALOG]:
            self._drop(root, key, f"Zusatzangaben im Dokument ({key[1:]})")
        names = root.get("/Names")
        if self._dict(names):
            if "/EmbeddedFiles" in names:
                self._drop(names, "/EmbeddedFiles", "Angehängte Dateien")
            self._drop(names, "/JavaScript", "JavaScript")
            for key in [k for k in names.keys() if k not in _NAMES]:
                self._drop(names, key, f"Zusatzangaben im Dokument ({key[1:]})")
        threads = root.get("/Threads")
        if isinstance(threads, self.p.Array):
            for t in threads:
                if self._dict(t):
                    self._drop(t, "/I", "Angaben zu Artikeln (Titel, Autor)")
        oc = root.get("/OCProperties")
        default = oc.get("/D") if self._dict(oc) else None
        off = default.get("/OFF") if self._dict(default) else None
        if isinstance(off, self.p.Array) and len(off):
            self.hints.append("Das PDF hat ausgeblendete Ebenen. Ihr Inhalt bleibt in der Kopie und lässt sich wieder "
                              "einblenden.")

    def _pages(self) -> None:
        notes = visible = 0
        for page in self.pdf.pages:
            obj = page.obj
            self._drop(obj, "/Thumb", "Vorschaubilder der Seiten")
            self._drop(obj, "/PieceInfo", "Programmdaten (PieceInfo)")
            self._drop(obj, "/Metadata", "XMP-Metadaten an Seiten, Bildern oder Schriften")
            self._drop(obj, "/LastModified", "Änderungszeiten der Seiten")
            self._drop(obj, "/AA", "Automatische Aktionen")
            for key in [k for k in obj.keys() if k not in _PAGE]:
                self._drop(obj, key, f"Zusatzangaben an Seiten ({key[1:]})")
            annots = obj.get("/Annots")
            if not isinstance(annots, self.p.Array):
                continue
            keep = []
            for a in annots:
                if not self._dict(a):
                    continue
                sub = self._sub(a, "/Subtype")
                if sub in _NOTES:
                    notes += sub != "/Popup"
                    continue
                if sub in _VISIBLE:
                    visible += 1
                    continue
                if sub in _ATTACHED:
                    self.gone["Angehängte Dateien"] += 1
                    continue
                if sub in _MEDIA:
                    self.hints.append("Das PDF enthält eingebettete Medien (Video, Ton oder 3D), deren Inhalt nicht "
                                      "geprüft wurde.")
                keep.append(a)
            if len(keep) != len(annots):
                if keep:
                    obj["/Annots"] = self.p.Array(keep)
                else:
                    del obj["/Annots"]
        if notes:
            self.gone[f"Kommentare und Markierungen ({notes})"] += 1
        if visible:
            self.gone[f"Sichtbare Anmerkungen: Textfelder, Zeichnungen, Stempel ({visible})"] += 1
            self.hints.append(f"{visible} sichtbare Anmerkungen (Textfelder, Zeichnungen oder Stempel) wurden entfernt. "
                              "Wurde das PDF damit ausgefüllt oder unterschrieben, fehlt das in der Kopie."
                              if visible != 1 else
                              "1 sichtbare Anmerkung (Textfeld, Zeichnung oder Stempel) wurde entfernt. Wurde das PDF "
                              "damit ausgefüllt oder unterschrieben, fehlt das in der Kopie.")

    def _form(self) -> None:
        acro = self.pdf.Root.get("/AcroForm")
        if not self._dict(acro):
            return
        signed = filled = 0
        stack = [(f, 0, "") for f in (acro.get("/Fields") or []) if self._dict(f)]
        seen: set[tuple[int, int]] = set()
        while stack:
            f, depth, inherited = stack.pop()
            if depth > _MAX_DEPTH or (f.is_indirect and f.objgen in seen):
                continue
            if f.is_indirect:
                seen.add(f.objgen)
            ft = self._sub(f, "/FT") or inherited
            if ft == "/Sig":
                signed += self._dict(f.get("/V"))
                for key in ("/V", "/DV", "/Lock", "/SV"):
                    self._drop(f, key)
            elif isinstance(f.get("/V"), self.p.String) and str(f["/V"]).strip():
                filled += 1
            stack += [(k, depth + 1, ft) for k in (f.get("/Kids") or []) if self._dict(k)]
        self._drop(acro, "/SigFlags")
        if signed:
            self.gone[f"Digitale Signaturen mit Zertifikat ({signed})"] += 1
            self.hints.append("Das PDF war digital signiert. Die Signatur wurde entfernt (sie enthält den Namen und wäre "
                              "ungültig); ein sichtbares Unterschriftsfeld bleibt im Bild.")
        if filled:
            self.hints.append(f"Das Formular hat {filled} ausgefüllte Felder. Sie gehören zum Inhalt und bleiben."
                              if filled != 1 else
                              "Das Formular hat 1 ausgefülltes Feld. Es gehört zum Inhalt und bleibt.")
        xfa = acro.get("/XFA")
        if xfa is not None:
            if isinstance(xfa, self.p.Array):
                items = list(xfa)
                keep: list = []
                for name, body in zip(items[::2], items[1::2]):
                    if str(name).lower() in ("xmpmeta", "x:xmpmeta", "pdf", "signature"):
                        self.gone[f"Zusatzdaten im Formular (XFA: {name})"] += 1
                    else:
                        keep += [name, body]
                acro["/XFA"] = self.p.Array(keep)
            self.hints.append("Das Formular enthält zusätzliche XML-Daten (XFA), die nicht vollständig geprüft wurden.")

    # --- alle Objekte -------------------------------------------------------------------------------------

    def _walk(self, obj, depth: int) -> None:
        """Ein Objekt samt direkt enthaltener (nicht eigenständiger) Teile säubern."""
        if depth > _MAX_DEPTH:
            return
        if isinstance(obj, self.p.Array):
            if len(obj) == 2 and isinstance(obj[0], self.p.Name) and str(obj[0]) == "/ICCBased":
                self._profile(obj[1])
            for x in obj:
                self._child(x, depth)
            return
        self._common(obj)
        if isinstance(obj, self.p.Stream):
            self._image(obj)
        for key in list(obj.keys()):
            v = obj.get(key)
            if isinstance(v, self.p.String):
                if key == "/Alt" and _PATH_DIR.search(s := str(v)):  # Word schreibt den Pfad des Bildes hinein
                    obj[key] = self.p.String(_PATH_DIR.sub("", s))
                    self.gone["Dateipfade in Bildbeschreibungen"] += 1
                elif key in ("/Alt", "/URI", "/F", "/UF", "/Base", "/TU") and _USER_PATH.search(s := str(v)):
                    self.paths.append(s)
            else:
                self._child(v, depth)

    def _child(self, x, depth: int) -> None:
        if isinstance(x, (self.p.Dictionary, self.p.Array)) and not x.is_indirect:
            self._walk(x, depth + 1)

    def _common(self, d) -> None:
        md = d.get("/Metadata")
        if isinstance(md, self.p.Stream):
            self._drop(d, "/Metadata", "XMP-Metadaten an Seiten, Bildern oder Schriften")
        if self._dict(d.get("/PieceInfo")):
            self._drop(d, "/PieceInfo", "Programmdaten (PieceInfo)")
            self._drop(d, "/LastModified")
        af = d.get("/AF")
        if isinstance(af, self.p.Array) or (self._dict(af) and self._sub(af, "/Type") in ("/Filespec", "/F")):
            self._drop(d, "/AF", "Zugeordnete Dateien")
        if self._dict(d.get("/OPI")):
            self._drop(d, "/OPI", "Pfade zu Originalbildern (OPI)")
        js = self._sub(d, "/S") == "/JavaScript" or ("/JS" in d and "/S" in d)
        if js:
            for key in ("/JS", "/Next"):
                self._drop(d, key)
            d["/S"] = self.p.Name("/Named")  # Aktion ohne Wirkung statt eines Verweises ins Leere
            d["/N"] = self.p.Name("/NOP")
            self.gone["JavaScript"] += 1
        aa = d.get("/AA")
        if self._dict(aa):
            self._drop(d, "/AA", "Automatische Aktionen")
        usage = d.get("/CreatorInfo")
        if self._dict(usage):
            self._drop(d, "/CreatorInfo", "Programmangaben an Ebenen")
        if self._sub(d, "/Type") == "/Annot" or ("/Subtype" in d and "/Rect" in d):
            for key in ("/M", "/NM", "/CreationDate", "/Subj", "/RC"):
                self._drop(d, key)
        dest = d.get("/DestOutputProfile")
        if isinstance(dest, self.p.Stream):
            self._profile(dest)

    def _profile(self, stream) -> None:
        if not isinstance(stream, self.p.Stream) or stream.objgen in self.profiles:
            return
        self.profiles.add(stream.objgen)
        try:
            new, changed = icc.sanitize(stream.read_bytes())
        except (icc.IccError, self.p.PdfError):
            self.hints.append("Ein eingebettetes Farbprofil ließ sich nicht prüfen und bleibt unverändert.")
            return
        if changed:
            stream.write(new)
            self.gone["Gerätedaten im Farbprofil (z. B. Seriennummer des Bildschirms, Kalibrierung, Datum)"] += 1

    def _image(self, s) -> None:
        f = s.get("/Filter")
        filters = [str(x) for x in f] if isinstance(f, self.p.Array) else [str(f)] if f is not None else []
        if not filters or filters[-1] not in ("/DCTDecode", "/DCT", "/JPXDecode"):
            return
        raw = s.read_raw_bytes()
        if len(filters) == 2 and filters[0] in ("/FlateDecode", "/Fl"):
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                raw = b""
        elif len(filters) != 1:
            raw = b""
        jpx = filters[-1] == "/JPXDecode"
        try:
            if not raw:
                raise jpegseg.JpegError("Filterkette")
            new = _strip_jp2(raw) if jpx else jpegseg.bare(raw)
        except jpegseg.JpegError:
            self.hints.append("Ein eingebettetes Bild ließ sich nicht prüfen; es kann noch eigene Metadaten enthalten.")
            return
        if new == raw:
            return
        parms = s.get("/DecodeParms")
        if isinstance(parms, self.p.Array):
            parms = parms[-1]
        s.write(new, filter=self.p.Name(filters[-1]), decode_parms=parms if self._dict(parms) else None)
        self.gone["Metadaten in eingebetteten Bildern (Ort, Gerät, Zeit …)"] += 1

    # --- Bericht ------------------------------------------------------------------------------------------

    def _report(self) -> None:
        self.res.removed += list(self.gone)
        self.res.warnings += list(dict.fromkeys(self.hints))
        if "JavaScript" in self.gone and self.pdf.Root.get("/AcroForm") is not None:
            self.res.warnings.append("JavaScript wurde entfernt: Automatische Berechnungen im Formular gehen in der Kopie "
                                     "nicht mehr.")
        if self.paths:
            shown = "; ".join(p[:120] for p in dict.fromkeys(self.paths))
            self.res.warnings.append(f"Links oder Bildbeschreibungen nennen Dateipfade (bitte prüfen): {shown[:400]}")


def _strip_jp2(data: bytes) -> bytes:
    """JPEG 2000: nur Signatur, Dateityp, Bildkopf und Bilddaten; XMP, UUID- und XML-Kästen fallen weg."""
    if not data.startswith(b"\0\0\0\x0cjP  "):
        return data  # nackter Codestream
    return b"".join(data[a:b] for kind, a, b in _jp2_boxes(data) if kind in (b"jP  ", b"ftyp", b"jp2h", b"jp2c"))


def _jp2_boxes(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    pos = 0
    while pos + 8 <= len(data):
        size, kind = int.from_bytes(data[pos:pos + 4], "big"), data[pos + 4:pos + 8]
        if size == 1:
            size = int.from_bytes(data[pos + 8:pos + 16], "big")
        elif size == 0:
            size = len(data) - pos
        if kind == b"jp2c":  # Bilddaten stehen zuletzt; manche Programme schreiben eine zu große Länge
            size = min(size, len(data) - pos)
        if size < 8 or pos + size > len(data):
            raise jpegseg.JpegError("JPEG-2000-Kasten beschädigt")
        yield kind, pos, pos + size
        pos += size


def _revisions(src: Path) -> int:
    """Zahl gespeicherter Fassungen (``%%EOF``); die zwei Marken eines web-optimierten PDFs zählen als eine."""
    import mmap

    with open(src, "rb") as fh:
        try:
            with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
                n = len(re.findall(rb"startxref\s+\d+\s+%%EOF", m))
                linear = b"/Linearized" in m[:2048]
        except ValueError:
            return 1
    return max(1, n - 1 if linear else n)
