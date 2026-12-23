"""OLE-Verbunddateien (alte Office-Formate doc/xls/ppt, eingebettete OLE-Objekte, vbaProject.bin …).

- Word 97–2003: Speicherverlauf (die letzten Speichernden samt Pfad), Autoren von Änderungen und Kommentaren,
  Vorlagenpfad
- Excel 97–2003: Benutzername beim letzten Speichern, ausgeblendete Blätter, Notiz-Autoren, verknüpfte Mappen
- PowerPoint 97–2003: Benutzername beim letzten Speichern
- eingebettete Pakete (Ole10Native) mit Original-Dateiname und -Pfad, eingebettete Dokumente (→ rekursiv)
- Makros (VBA-Quelltext, nur anzeigen), Stream-Liste, Zeitstempel der Ablagen

Die Eigenschaften (SummaryInformation: Autor, „zuletzt gespeichert von“, Bearbeitungszeit …) zeigt ExifTool.
"""

from __future__ import annotations

import struct

import olefile

from .. import fmt
from ...core.detect import detect_bytes
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_HIDDEN, CAT_PERSON, CAT_TEXT, CAT_TIME
from . import vba
from .docutil import add_child, add_path
from .olewrite import TooLarge, build_ole
from .ooxml import G_COMM, G_DOC, G_REV, report_vba

G_OLE = "OLE-Datei"
G_PKG = "Eingebettetes Paket"
G_SAVED = "Office-Speicherverlauf"
MAX_STREAM = 64 * 1024 * 1024

_CLSID = {
    "00020906-0000-0000-C000-000000000046": "Word-Dokument (97–2003)",
    "00020900-0000-0000-C000-000000000046": "Word-Dokument (6.0/95)",
    "00020820-0000-0000-C000-000000000046": "Excel-Arbeitsmappe (97–2003)",
    "00020810-0000-0000-C000-000000000046": "Excel-Arbeitsmappe (5.0/95)",
    "64818D10-4F9B-11CF-86EA-00AA00B929E8": "PowerPoint-Präsentation (97–2003)",
    "0003000C-0000-0000-C000-000000000046": "Paket (eingebettete Datei)",
    "0003000D-0000-0000-C000-000000000046": "Paket (eingebettete Datei)",
    "000C1084-0000-0000-C000-000000000046": "Windows-Installer-Paket (MSI)",
    "00020D0B-0000-0000-C000-000000000046": "Outlook-Nachricht (MSG)",
    "F4754C9B-64F5-4B40-8AF4-679732AC0607": "Word-Dokument (eingebettet, 2007+)",
    "00020830-0000-0000-C000-000000000046": "Excel-Arbeitsmappe (eingebettet, 2007+)",
    "B801CA65-A1FC-11D0-85AD-444553540000": "PDF-Dokument (Adobe Acrobat)",
}
_PROGID_EXT = {"Word.Document.12": "docx", "Word.DocumentMacroEnabled.12": "docm", "Excel.Sheet.12": "xlsx",
               "Excel.SheetMacroEnabled.12": "xlsm", "PowerPoint.Show.12": "pptx", "Visio.Drawing.15": "vsdx",
               "Word.Document.8": "doc", "Excel.Sheet.8": "xls", "Excel.Chart.8": "xls", "PowerPoint.Show.8": "ppt",
               "PowerPoint.Slide.8": "ppt", "Visio.Drawing.11": "vsd"}
_HANDLED = {"\x01Ole10Native", "Package", "CONTENTS"}  # eingebettete Daten, die direkt herausgelöst werden


def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def _cstr(b: bytes, pos: int, limit: int = 4096) -> tuple[str, int]:
    end = b.find(b"\x00", pos, min(len(b), pos + limit))
    if end < 0:
        raise ValueError("Text ohne Ende")
    return b[pos:end].decode("cp1252", "replace"), end + 1


def parse_ole10native(data: bytes) -> dict | None:
    """Paket-Objekt: Dateiname, Quellpfad, Temp-Pfad und Inhalt (Format des Windows-Packagers)."""
    try:
        size = _u32(data, 0)
        body = data[4:4 + size] if 4 + size <= len(data) else data[4:]
        if _u16(body, 0) != 2:
            return {"payload": body}  # kein Packager-Format: reine Nutzdaten
        name, pos = _cstr(body, 2)
        src, pos = _cstr(body, pos)
        pos += 4  # unbekannt (meist 0x00030000)
        n = _u32(body, pos)
        temp = body[pos + 4:pos + 4 + n].rstrip(b"\x00").decode("cp1252", "replace")
        pos += 4 + n
        dsize = _u32(body, pos)
        payload = body[pos + 4:pos + 4 + dsize]
        out = {"name": name, "src": src, "temp": temp, "payload": payload}
        pos += 4 + dsize
        # danach optional dieselben Angaben in Unicode
        try:
            for key in ("temp_w", "name_w", "src_w"):
                n = _u32(body, pos)
                if n == 0 or n > 4096:
                    break
                out[key] = body[pos + 4:pos + 4 + 2 * n].decode("utf-16-le", "replace").rstrip("\x00")
                pos += 4 + 2 * n
        except (struct.error, IndexError):
            pass
        return out
    except (struct.error, ValueError, IndexError):
        return None


class OleFile(olefile.OleFileIO):
    """OLE-Datei, die mitschreibt, welche vorhandenen Streams sich nicht lesen ließen (``broken``)."""

    def __init__(self, path: str):
        self.broken: list[str] = []
        super().__init__(path)

    def read_stream(self, path: str, limit: int = MAX_STREAM) -> bytes:
        try:
            with self.openstream(path) as fh:
                return fh.read(limit)
        except (OSError, ValueError, IndexError, struct.error):
            if self.exists(path):
                self.broken.append(path.replace("\x01", "\\x01").replace("\x05", "\\x05"))
            return b""


def parse_compobj(data: bytes) -> tuple[str, str]:
    """(Benutzertyp, ProgID) aus dem Stream „\\x01CompObj“."""
    try:
        pos = 28
        n = _u32(data, pos)
        user = data[pos + 4:pos + 4 + n].rstrip(b"\x00").decode("cp1252", "replace")
        pos += 4 + n
        n = _u32(data, pos)
        pos += 4 + (4 if n in (0xFFFFFFFF, 0xFFFFFFFE) else n)
        n = _u32(data, pos)
        prog = data[pos + 4:pos + 4 + n].rstrip(b"\x00").decode("cp1252", "replace") if 0 < n < 512 else ""
        return user, prog
    except (struct.error, IndexError):
        return "", ""


# --- Word-Binärformat ---------------------------------------------------------------------------------------------

_FC = {"PrDrvr": 27, "SttbfAssoc": 32, "AutosaveSource": 35, "GrpXstAtnOwners": 36, "SttbfRMark": 51,
       "SttbSavedBy": 71}
_ASSOC = {1: "Vorlage", 2: "Titel", 3: "Betreff", 4: "Schlagwörter", 5: "Kommentar", 6: "Autor",
          7: "Zuletzt bearbeitet von", 8: "Seriendruck-Datenquelle", 9: "Seriendruck-Steuerdatei"}


def sttb(data: bytes, limit: int = 2000) -> list[str]:
    """String-Tabelle (STTB) aus dem Word-Binärformat."""
    if len(data) < 4:
        return []
    out: list[str] = []
    try:
        ext = _u16(data, 0) == 0xFFFF
        pos = 2 if ext else 0
        count = _u16(data, pos)
        extra = _u16(data, pos + 2)
        pos += 4
        for _ in range(min(count, limit)):
            if ext:
                n = _u16(data, pos)
                s = data[pos + 2:pos + 2 + 2 * n].decode("utf-16-le", "replace")
                pos += 2 + 2 * n
            else:
                n = data[pos]
                s = data[pos + 1:pos + 1 + n].decode("cp1252", "replace")
                pos += 1 + n
            pos += extra
            if pos > len(data):
                break
            out.append(s)
    except (struct.error, IndexError):
        pass
    return out


def xst_list(data: bytes, limit: int = 1000) -> list[str]:
    out = []
    pos = 0
    while pos + 2 <= len(data) and len(out) < limit:
        n = _u16(data, pos)
        out.append(data[pos + 2:pos + 2 + 2 * n].decode("utf-16-le", "replace"))
        pos += 2 + 2 * n
    return out


def word_tables(word: bytes, table: bytes) -> dict:
    """Interessante Tabellen aus FIB und Table-Stream eines Word-97-2003-Dokuments."""
    res: dict = {}
    if len(word) < 0x22 or _u16(word, 0) != 0xA5EC:
        return res
    flags = _u16(word, 0x0A)
    res["encrypted"] = bool(flags & 0x0100)
    res["table"] = "1Table" if flags & 0x0200 else "0Table"
    pos = 0x20
    csw = _u16(word, pos)
    pos += 2 + 2 * csw
    cslw = _u16(word, pos)
    pos += 2 + 4 * cslw
    count = _u16(word, pos)
    base = pos + 2
    if res["encrypted"] or not table:
        return res

    def chunk(name: str) -> bytes:
        i = _FC[name]
        if i >= count or base + 8 * i + 8 > len(word):
            return b""
        fc, lcb = _u32(word, base + 8 * i), _u32(word, base + 8 * i + 4)
        if lcb == 0 or fc + lcb > len(table):
            return b""
        return table[fc:fc + lcb]

    saved = sttb(chunk("SttbSavedBy"))
    res["saved_by"] = [(saved[i], saved[i + 1]) for i in range(0, len(saved) - 1, 2)]
    res["rev_authors"] = [a for a in sttb(chunk("SttbfRMark")) if a]
    res["comment_authors"] = [a for a in xst_list(chunk("GrpXstAtnOwners")) if a]
    assoc = sttb(chunk("SttbfAssoc"))
    res["assoc"] = {_ASSOC[i]: v for i, v in enumerate(assoc) if i in _ASSOC and v}
    auto = chunk("AutosaveSource")
    if len(auto) > 2:
        res["autosave"] = xst_list(auto, 1)[0] if auto else ""
    return res


# --- Excel-Binärformat --------------------------------------------------------------------------------------------

def _xl_string(b: bytes, pos: int, cch_size: int = 2) -> tuple[str, int]:
    cch = _u16(b, pos) if cch_size == 2 else b[pos]
    pos += cch_size
    flags = b[pos]
    pos += 1
    if flags & 0x01:
        s = b[pos:pos + 2 * cch].decode("utf-16-le", "replace")
        return s, pos + 2 * cch
    return b[pos:pos + cch].decode("cp1252", "replace"), pos + cch


def virt_path(p: str) -> str:
    """Kodierten Pfad einer verknüpften Arbeitsmappe lesbar machen ([MS-XLS] 2.5.277 VirtualPath)."""
    out = ""
    i = 0
    while i < len(p):
        c = p[i]
        if c == "\x01" and i + 1 < len(p):
            out += "\\\\" if p[i + 1] == "@" else p[i + 1] + ":\\"
            i += 2
            continue
        if c in "\x02\x03":
            out += "\\"
        elif c == "\x04":
            out += "..\\"
        elif c == "\x05":
            i += 2  # Adresse (URL) folgt, nächstes Zeichen ist ihre Länge
            continue
        elif c.isprintable():
            out += c
        i += 1
    return out


def excel_records(stream: bytes) -> dict:
    res: dict = {"sheets": [], "note_authors": [], "links": [], "user": "", "encrypted": False}
    pos = 0
    n = 0
    while pos + 4 <= len(stream) and n < 2_000_000:
        rtype, size = struct.unpack_from("<HH", stream, pos)
        data = stream[pos + 4:pos + 4 + size]
        pos += 4 + size
        n += 1
        try:
            if rtype == 0x002F:  # FILEPASS: ab hier verschlüsselt
                res["encrypted"] = True
                break
            if rtype == 0x005C and len(data) >= 3:  # WRITEACCESS
                res["user"] = _xl_string(data, 0)[0].rstrip(" \x00")
            elif rtype == 0x0085 and len(data) >= 8:  # BOUNDSHEET8
                state = data[4] & 0x03
                name = _xl_string(data, 6, 1)[0]
                res["sheets"].append((name, state))
            elif rtype == 0x001C and len(data) >= 11:  # NOTE
                author = _xl_string(data, 8)[0].rstrip("\x00")
                if author and author not in res["note_authors"]:
                    res["note_authors"].append(author)
            elif rtype == 0x01AE and len(data) >= 4:  # SUPBOOK (verknüpfte Mappe)
                cch = _u16(data, 2)
                if cch not in (0x0401, 0x3A01) and 0 < cch < 1024:
                    flags = data[4]
                    raw = data[5:5 + (2 * cch if flags & 1 else cch)]
                    path = virt_path(raw.decode("utf-16-le" if flags & 1 else "cp1252", "replace"))
                    if path:
                        res["links"].append(path)
        except (struct.error, IndexError):
            res["broken"] = True
    return res


def ppt_current_user(data: bytes) -> str:
    try:
        if _u16(data, 2) != 0x0FF6:
            return ""
        n = _u16(data, 20)
        ansi = data[28:28 + n].decode("cp1252", "replace")
        uni_pos = 28 + n + 4
        if uni_pos + 2 * n <= len(data):
            uni = data[uni_pos:uni_pos + 2 * n].decode("utf-16-le", "replace")
            if uni.isprintable() and uni:
                return uni
        return ansi
    except (struct.error, IndexError):
        return ""


# --- Analyzer ---------------------------------------------------------------------------------------------------

class OleDetails:
    name = "OLE-Details"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "ole" and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        self.progid = ""
        if f.size < 512:
            r.add(G_OLE, "Hinweis", "kürzer als der 512-Byte-Kopf einer OLE-Datei – abgeschnitten?")
            return r
        try:
            ole = OleFile(str(f.path))
        except (OSError, ValueError, IndexError, struct.error) as e:
            r.add(G_OLE, "Hinweis", f"OLE-Datei nicht lesbar: {e}")
            return r
        with ole:
            streams = ole.listdir(streams=True, storages=False)
            names = {"/".join(s) for s in streams}
            clsid = (ole.root.clsid or "").upper()
            if clsid and clsid != "00000000-0000-0000-0000-000000000000":
                r.add(G_OLE, "Art (CLSID)", _CLSID.get(clsid, "") + f" ({clsid})" if clsid in _CLSID else clsid)
            mtime = ole.root.getmtime()
            if mtime:
                r.add(G_OLE, "Zeitstempel der Datei", fmt.date(mtime.strftime("%Y:%m:%d %H:%M:%S")) + " UTC",
                      risk=RISK_INFO, cat=CAT_TIME, note="vom Programm in der Verbunddatei vermerkt")
            stamps = 0
            for entry in ole.direntries:
                if entry is not None and entry.entry_type == olefile.STGTY_STORAGE and entry.getmtime():
                    stamps += 1
            if stamps:
                r.add(G_OLE, "Ablagen mit Zeitstempel", fmt.num(stamps), risk=RISK_INFO)
            self._streams(ole, streams, r)
            if "__properties_version1.0" in names:
                return r  # Outlook-MSG: Inhalt und Anhänge wertet outlook.py aus
            if "EncryptionInfo" in names and "EncryptedPackage" in names:
                r.add(G_OLE, "Verschlüsselt", "Office-Dokument mit Passwort (Inhalt nicht lesbar)")
                r.warnings.append("Verschlüsseltes Office-Dokument: Inhalt nicht untersucht")
            for s in streams:
                last = s[-1]
                path = "/".join(s)
                if last == "\x01CompObj":
                    user, prog = parse_compobj(ole.read_stream(path, 4096))
                    if user or prog:
                        r.add(G_OLE, "Objekttyp" + (f" ({'/'.join(s[:-1])})" if len(s) > 1 else ""),
                              ", ".join(x for x in (user, prog) if x))
                        self.progid = prog
                elif last == "\x01Ole10Native":
                    self._package(ole, path, f, ctx, r)
                elif last in ("Package", "CONTENTS") and len(s) <= 3:
                    self._embedded_doc(ole, path, f, ctx, r)
            if "WordDocument" in names:
                self._word(ole, names, r)
            book = "Workbook" if "Workbook" in names else ("Book" if "Book" in names else "")
            if book:
                self._excel(ole, book, r)
            if "Current User" in names:
                user = ppt_current_user(ole.read_stream("Current User", 4096))
                if user:
                    r.add(G_DOC, "Zuletzt gespeichert von (Benutzer)", user, risk=RISK_WARN, cat=CAT_PERSON,
                          note="Benutzername aus den Office-Einstellungen beim letzten Speichern")
            self._sub_storages(ole, streams, f, ctx, r)
            storages = vba.vba_storages(ole)
            for storage in storages:
                report_vba(r, vba.read_project(ole, storage), full=True)
            if storages:
                r.warnings.append("Enthält Makros (VBA)")
            r.unread(G_OLE, ole.broken)
        return r

    progid = ""

    @staticmethod
    def _streams(ole: OleFile, streams: list[list[str]], r: AnalyzerResult) -> None:
        for s in streams[:300]:
            path = "/".join(s)
            try:
                size = ole.get_size(path)
            except (OSError, ValueError, IndexError):
                size = 0
            r.add("OLE-Streams", path.replace("\x01", "\\x01").replace("\x05", "\\x05"), fmt.size(size))
        if len(streams) > 300:
            r.add("OLE-Streams", "…", f"{fmt.num(len(streams) - 300)} weitere")

    def _package(self, ole: OleFile, path: str, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        info = parse_ole10native(ole.read_stream(path))
        if not info:
            return
        name = info.get("name_w") or info.get("name") or "paket.bin"
        if info.get("name"):
            r.add(G_PKG, "Original-Dateiname", name, risk=RISK_WARN, cat=CAT_TEXT,
                  note="Name der Datei, die eingefügt wurde")
        for key, label in (("src", "Original-Pfad"), ("temp", "Temporärer Pfad")):
            v = info.get(key + "_w") or info.get(key)
            if v:
                add_path(r, G_PKG, label, v, "Pfad auf dem Rechner, von dem die Datei eingefügt wurde")
        payload = info.get("payload", b"")
        r.add(G_PKG, "Inhalt", fmt.size(len(payload)) + " (wird mit untersucht)")
        if payload:
            base = name.replace("\\", "/").rsplit("/", 1)[-1] or "paket.bin"
            add_child(f, ctx, r.children, base, payload, "OLE-Paket (Ole10Native)")

    def _embedded_doc(self, ole: OleFile, path: str, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        data = ole.read_stream(path)
        if len(data) < 16:
            return
        kind = detect_bytes(data[:0x8010], size=len(data))
        ext = _PROGID_EXT.get(self.progid) or (kind.extensions[0] if kind and kind.extensions else "bin")
        add_child(f, ctx, r.children, f"eingebettet.{ext}", data, f"OLE-Objekt ({path})")

    def _sub_storages(self, ole: OleFile, streams: list[list[str]], f: FileInput, ctx: Context,
                      r: AnalyzerResult) -> None:
        """Eingebettete OLE-Objekte (Unter-Ablagen mit eigenem CompObj) als eigene Datei herauslösen."""
        lim = ctx.options.limits
        if not (ctx.options.recurse and f.depth < lim.max_depth):
            return
        tops = sorted({tuple(s[:-1]) for s in streams if len(s) > 1 and s[-1] == "\x01CompObj"}, key=len)
        done: list[tuple] = []
        for top in tops:
            if any(top[:len(d)] == d for d in done) or {x.upper() for x in top} & {"VBA", "MACROS", "_VBA_PROJECT_CUR"}:
                continue
            members = [s for s in streams if tuple(s[:len(top)]) == top and len(s) > len(top)]
            if any(len(s) == len(top) + 1 and s[-1] in _HANDLED for s in members):
                continue  # Paket/Inhalt wird schon direkt herausgelöst
            done.append(top)
            prefix = "/".join(top)
            data = {"/".join(s[len(top):]): ole.read_stream("/".join(s)) for s in members}
            clsids = {"": ole.getclsid(prefix)}
            for s in members:
                for k in range(len(top) + 1, len(s)):
                    clsids["/".join(s[len(top):k])] = ole.getclsid("/".join(s[:k]))
            user, prog = parse_compobj(data.get("\x01CompObj", b""))
            try:
                raw = build_ole(data, clsids)
            except TooLarge:
                r.add(G_OLE, f"Eingebettetes Objekt ({prefix})", f"{user or prog}: zu groß zum Herauslösen")
                continue
            ext = _PROGID_EXT.get(prog, "ole")
            add_child(f, ctx, r.children, f"{top[-1].lstrip('_') or 'objekt'}.{ext}", raw,
                      f"OLE-Objekt ({prefix})", note=user)

    def _word(self, ole: OleFile, names: set[str], r: AnalyzerResult) -> None:
        word = ole.read_stream("WordDocument", 4096)
        flags = _u16(word, 0x0A) if len(word) >= 0x0C else 0
        table = ole.read_stream("1Table" if flags & 0x0200 else "0Table")
        info = word_tables(word, table)
        if info.get("encrypted"):
            r.add(G_DOC, "Verschlüsselt", "Word-Dokument mit Passwort (Inhalt nicht lesbar)")
            return
        saved = info.get("saved_by", [])
        for i, (author, path) in enumerate(saved, 1):
            r.add(G_SAVED, f"Gespeichert ({i})", author, risk=RISK_WARN, cat=CAT_PERSON,
                  note="Word merkt sich die letzten zehn Speichervorgänge mit Benutzername und Pfad")
            if path:
                add_path(r, G_SAVED, f"Gespeichert ({i}) unter", path)
        if saved:
            r.warnings.append(f"Word-Speicherverlauf: {len(saved)} Einträge mit Namen und Pfaden")
        for a in dict.fromkeys(a.strip() for a in info.get("rev_authors", [])[:50]):
            if a and a.lower() != "unknown":
                r.add(G_REV, "Autor von Änderungen", a, risk=RISK_WARN, cat=CAT_PERSON)
        for a in dict.fromkeys(a.strip() for a in info.get("comment_authors", [])[:50]):
            if a:
                r.add(G_COMM, "Kommentar-Autor", a, risk=RISK_WARN, cat=CAT_PERSON)
        for label, v in info.get("assoc", {}).items():
            if label in ("Vorlage", "Seriendruck-Datenquelle", "Seriendruck-Steuerdatei"):
                if "\\" in v or "/" in v:
                    add_path(r, G_DOC, label, v)
                else:
                    r.add(G_DOC, label, v, risk=RISK_INFO)
            else:
                r.add(G_DOC, label + " (Zusatztabelle)", v, risk=RISK_WARN,
                      cat=CAT_PERSON if label in ("Autor", "Zuletzt bearbeitet von") else CAT_TEXT)
        if info.get("autosave"):
            add_path(r, G_DOC, "Ursprung der automatischen Sicherung", info["autosave"])

    def _excel(self, ole: OleFile, book: str, r: AnalyzerResult) -> None:
        info = excel_records(ole.read_stream(book))
        if info["user"]:
            r.add(G_DOC, "Zuletzt gespeichert von (Benutzer)", info["user"], risk=RISK_WARN, cat=CAT_PERSON,
                  note="Benutzername aus den Office-Einstellungen (WRITEACCESS)")
        hidden = [f"{n}" + (" (nur per Makro sichtbar)" if s == 2 else "") for n, s in info["sheets"] if s]
        if hidden:
            r.add(G_DOC, "Ausgeblendete Blätter", ", ".join(hidden)[:2000], risk=RISK_WARN, cat=CAT_HIDDEN)
            r.warnings.append(f"Excel: {len(hidden)} ausgeblendete(s) Blatt/Blätter")
        for a in info["note_authors"][:50]:
            r.add(G_COMM, "Notiz-Autor", a, risk=RISK_WARN, cat=CAT_PERSON)
        for p in info["links"][:30]:
            add_path(r, G_DOC, "Verknüpfte Arbeitsmappe", p)
        if info.get("broken"):
            r.unread(G_DOC, [f"{book} (BIFF)"])
        if info["encrypted"]:
            r.add(G_DOC, "Verschlüsselt", "Arbeitsmappe mit Passwort (Inhalt größtenteils nicht lesbar)")
