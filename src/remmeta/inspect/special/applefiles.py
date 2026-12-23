"""Apple-Formate: .DS_Store (Dateinamen des Ordners, auch gelöschter), Lesezeichen/Alias (Original-Pfad, Laufwerk,
Benutzer), plist-Extras (AAE-Bearbeitungsdaten, eingebettete Lesezeichen, NSKeyedArchiver), iWork-Pakete
(Versionsverlauf, Dokument-ID, Pfade), Provisioning-Profile (Team, Geräte-IDs), Disk-Images (Partitionen, Signatur),
ICNS-Symbole, Code-Signaturen (Team-ID, Entwicklername; auch für Mach-O-Programme).

Die Schlüssel normaler plist-Dateien (Info.plist, .webloc …) zeigt ExifTool.
"""

from __future__ import annotations

import datetime as dt
import plistlib
import struct
import zipfile
import zlib
from typing import Any

from .. import fmt
from ..base import PLIST_ERRORS, ZIP_ERRORS, Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE_ID, CAT_HIDDEN, CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, add_path, cert_names, find_paths, user_of_path

G_DS = "Ordnerdaten (.DS_Store)"
G_BM = "Lesezeichen/Alias"
G_PL = "plist-Inhalt"
G_IW = "iWork-Dokument"
G_PROV = "Provisioning-Profil"
G_DMG = "Disk-Image"
G_SIGN = "Code-Signatur"
_MAC_EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.UTC)
_HFS_EPOCH = dt.datetime(1904, 1, 1, tzinfo=dt.UTC)


def _mac_time(seconds: float) -> str:
    try:
        return fmt.date((_MAC_EPOCH + dt.timedelta(seconds=seconds)).strftime("%Y:%m:%d %H:%M:%S")) + " UTC"
    except (OverflowError, ValueError):
        return str(seconds)


# --- .DS_Store ---------------------------------------------------------------------------------------------------

_DS_TYPES = {b"long": 4, b"shor": 4, b"bool": 1, b"type": 4, b"comp": 8, b"dutc": 8}
_DS_CODES = {b"Iloc", b"bwsp", b"lsvp", b"lsvP", b"icvp", b"pict", b"BKGD", b"ICVO", b"LSVO", b"fwi0", b"fwsw",
             b"fwvh", b"icgo", b"icsp", b"icvo", b"icvt", b"info", b"logS", b"lg1S", b"lssp", b"lsvo", b"lsvt",
             b"modD", b"moDD", b"phyS", b"ph1S", b"vSrn", b"vstl", b"cmmt", b"dilc", b"dscl", b"extn", b"GRP0",
             b"ptbL", b"ptbN", b"clip", b"fdsc", b"glvp", b"bRsV", b"pBBk", b"pBB0"}
_DS_LABELS = {b"cmmt": "Spotlight-Kommentar", b"ptbL": "Ursprünglicher Ordner (Papierkorb)",
              b"ptbN": "Ursprünglicher Name (Papierkorb)", b"modD": "Geändert", b"moDD": "Geändert",
              b"logS": "Größe", b"lg1S": "Größe", b"phyS": "Größe auf dem Datenträger", b"ph1S": "Größe auf dem Datenträger"}


def _ds_record(b: bytes, pos: int) -> tuple[dict, int] | None:
    """Ein Eintrag: Name (UTF-16BE), Kennung, Typ, Wert. None, wenn an dieser Stelle keiner beginnt."""
    if pos + 12 > len(b):
        return None
    n = struct.unpack_from(">I", b, pos)[0]
    if not 0 < n <= 1024 or pos + 4 + 2 * n + 8 > len(b):
        return None
    try:
        name = b[pos + 4:pos + 4 + 2 * n].decode("utf-16-be")
    except UnicodeDecodeError:
        return None
    if not name.isprintable():
        return None
    p = pos + 4 + 2 * n
    code, typ = b[p:p + 4], b[p + 4:p + 8]
    p += 8
    if code not in _DS_CODES or not (typ in _DS_TYPES or typ in (b"blob", b"ustr")):
        return None
    if typ in _DS_TYPES:
        raw = b[p:p + _DS_TYPES[typ]]
        p += _DS_TYPES[typ]
        value: Any = raw
        if typ in (b"long", b"shor"):
            value = struct.unpack(">I", raw)[0] if len(raw) == 4 else 0
        elif typ == b"comp":
            value = struct.unpack(">Q", raw)[0] if len(raw) == 8 else 0
        elif typ == b"dutc":
            value = _HFS_EPOCH + dt.timedelta(seconds=struct.unpack(">Q", raw)[0] / 65536) if len(raw) == 8 else None
        elif typ == b"bool":
            value = bool(raw[0]) if raw else False
    else:
        if p + 4 > len(b):
            return None
        m = struct.unpack_from(">I", b, p)[0]
        p += 4
        size = 2 * m if typ == b"ustr" else m
        if m > 1 << 20 or p + size > len(b):
            return None
        raw = b[p:p + size]
        p += size
        value = raw.decode("utf-16-be", "replace") if typ == b"ustr" else raw
    return {"name": name, "code": code, "type": typ, "value": value}, p


def parse_ds_store(b: bytes) -> tuple[list[dict], list[dict]]:
    """(Einträge im B-Baum, alle per Suche gefundenen Einträge inkl. Reste gelöschter)."""
    live: list[dict] = []
    try:
        if b[4:8] != b"Bud1":
            raise ValueError
        off = struct.unpack_from(">I", b, 8)[0] + 4
        count = struct.unpack_from(">I", b, off)[0]
        addrs = struct.unpack_from(f">{count}I", b, off + 8)
        pos = off + 8 + 4 * ((count + 255) // 256 * 256)
        ntoc = struct.unpack_from(">I", b, pos)[0]
        pos += 4
        toc = {}
        for _ in range(min(ntoc, 64)):
            n = b[pos]
            key = b[pos + 1:pos + 1 + n]
            toc[key] = struct.unpack_from(">I", b, pos + 1 + n)[0]
            pos += 5 + n

        def block(i: int) -> int:
            return (addrs[i] & ~0x1F) + 4

        root = struct.unpack_from(">I", b, block(toc[b"DSDB"]))[0]
        stack = [root]
        seen = set()
        while stack and len(live) < 50_000:
            node = stack.pop()
            if node in seen or node >= len(addrs):
                continue
            seen.add(node)
            p = block(node)
            right, n = struct.unpack_from(">II", b, p)
            p += 8
            for _ in range(n):
                if right:
                    stack.append(struct.unpack_from(">I", b, p)[0])
                    p += 4
                rec = _ds_record(b, p)
                if rec is None:
                    break
                live.append(rec[0])
                p = rec[1]
            if right:
                stack.append(right)
        whole = True
    except (ValueError, struct.error, KeyError, IndexError):
        whole = False
    found: list[dict] = []
    limit = min(len(b), 8 << 20)
    pos = 4
    while pos < limit - 12 and len(found) < 100_000:
        rec = _ds_record(b, pos)
        if rec is None:
            pos += 1
            continue
        found.append(rec[0])
        pos = rec[1]
    return live, found, whole


class DsStore:
    name = ".DS_Store"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "ds_store"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = bytes(f.data[:16 << 20])
        live, found, whole = parse_ds_store(b)
        names = list(dict.fromkeys(x["name"] for x in live if x["name"] != "."))
        all_names = list(dict.fromkeys(x["name"] for x in found if x["name"] != "."))
        gone = [n for n in all_names if n not in names]
        r.add(G_DS, "Einträge", f"{fmt.num(len(names))} Datei-/Ordnernamen",
              note="der Finder merkt sich Einstellungen für jeden Namen im Ordner")
        if not whole:
            r.add(G_DS, "Hinweis", "Verzeichnis nicht vollständig lesbar: aktuelle Namen können hier als gelöscht "
                                   "erscheinen")
        for n in names[:300]:
            r.add(G_DS, "Name im Ordner", n, risk=RISK_WARN, cat=CAT_TEXT,
                  note="Datei oder Unterordner, der beim letzten Öffnen im Finder dort lag")
        if len(names) > 300:
            r.add(G_DS, "…", f"{fmt.num(len(names) - 300)} weitere")
        for n in gone[:300]:
            r.add(G_DS, "Name (gelöschter Eintrag)", n, risk=RISK_WARN, cat=CAT_HIDDEN,
                  note="Rest eines früheren Eintrags im freien Speicher der Datei: lag früher in diesem Ordner")
        if gone:
            r.warnings.append(f".DS_Store enthält {len(gone)} Namen aus früheren Einträgen (gelöscht, aber lesbar)")
        for x in live or found:
            if x["code"] == b"cmmt" and x["value"]:
                r.add(G_DS, f"Spotlight-Kommentar zu „{x['name']}“", str(x["value"]), risk=RISK_WARN, cat=CAT_TEXT)
            elif x["code"] == b"ptbL" and x["value"]:
                add_path(r, G_DS, f"Ursprünglicher Ordner von „{x['name']}“", "/" + str(x["value"]).lstrip("/"),
                         "Ordner, aus dem die Datei in den Papierkorb gelegt wurde")
            elif x["code"] in (b"modD", b"moDD") and isinstance(x["value"], dt.datetime):
                r.add(G_DS, f"Geändert: „{x['name']}“", fmt.date(x["value"].strftime("%Y:%m:%d %H:%M:%S")) + " UTC",
                      risk=RISK_INFO, cat=CAT_TIME)
            elif x["code"] in (b"pict", b"bwsp", b"icvp", b"lsvp", b"lsvP") and isinstance(x["value"], bytes):
                bm = _find_bookmark(x["value"])
                if bm:
                    _bookmark_fields(r, G_DS, bm, prefix="Hintergrundbild: ")
        if names:
            r.warnings.append(f".DS_Store verrät {len(names)} Datei-/Ordnernamen")
        return r


# --- Lesezeichen (Bookmark) und Alias --------------------------------------------------------------------------

_BM_KEYS = {0x1004: "Pfad", 0x1005: "Datei-IDs", 0x1040: "Datei erstellt", 0x2002: "Laufwerkspfad",
            0x2005: "Laufwerks-Adresse", 0x2010: "Laufwerksname", 0x2011: "Laufwerks-UUID", 0x2012: "Laufwerksgröße",
            0x2013: "Laufwerk erstellt", 0x2050: "Einhängepunkt", 0xC011: "Erstellt von (Benutzer)",
            0xC012: "Benutzer-ID", 0xF017: "Anzeigename", 0xD010: "Optionen", 0x1010: "Eigenschaften",
            0x2020: "Laufwerkseigenschaften", 0x2030: "Startlaufwerk", 0xF080: "Sandbox-Erweiterung"}


def _bookmark_base(b: bytes) -> int | None:
    """Beginn des Datenbereichs. Üblich: Kopfgröße bei Byte 12; sonst über das Inhaltsverzeichnis gesucht
    (Alias-Dateien des Finders haben je nach macOS-Version einen anderen Vorspann)."""
    def toc_ok(base: int) -> bool:
        if not 8 <= base <= len(b) - 4:
            return False
        t = base + struct.unpack_from("<I", b, base)[0]
        return t + 20 <= len(b) and struct.unpack_from("<I", b, t + 4)[0] == 0xFFFFFFFE

    hdr = struct.unpack_from("<I", b, 12)[0]
    if toc_ok(hdr):
        return hdr
    pos = b.find(b"\xfe\xff\xff\xff", 16, 1 << 20)
    while pos >= 0:
        t = pos - 4
        for base in range(8, min(t, 0x400) + 1, 4):
            if struct.unpack_from("<I", b, base)[0] + base == t:
                return base
        pos = b.find(b"\xfe\xff\xff\xff", pos + 4, 1 << 20)
    return None


def parse_bookmark(b: bytes) -> dict[int, Any]:
    """macOS-Lesezeichen/Alias („book“): Schlüssel → Wert (Text, Zahl, Datum, Liste …)."""
    if b[:4] != b"book" or len(b) < 0x34:
        return {}
    try:
        base = _bookmark_base(b)
    except struct.error:
        return {}
    if base is None:
        return {}

    def item(off: int, depth: int = 0) -> Any:
        p = base + off
        if depth > 4 or p + 8 > len(b):
            return None
        n, typ = struct.unpack_from("<II", b, p)
        data = b[p + 8:p + 8 + n]
        kind = typ >> 8
        if kind == 0x01:
            return data.decode("utf-8", "replace")
        if kind == 0x02:
            return data
        if kind == 0x03:
            sub = typ & 0xFF
            fmtc = {1: "<b", 2: "<h", 3: "<i", 4: "<q", 5: "<f", 6: "<d"}.get(sub)
            return struct.unpack(fmtc, data[:struct.calcsize(fmtc)])[0] if fmtc and len(data) >= struct.calcsize(
                fmtc) else None
        if kind == 0x04:
            return dt.timedelta(seconds=struct.unpack(">d", data[:8])[0]) if len(data) >= 8 else None
        if kind == 0x05:
            return bool(typ & 1)
        if kind == 0x06:
            return [item(struct.unpack_from("<I", data, 4 * i)[0], depth + 1) for i in range(min(len(data) // 4, 64))]
        if kind == 0x08:
            return data.hex()
        if kind == 0x09:
            return data.decode("utf-8", "replace")
        return None

    out: dict[int, Any] = {}
    try:
        toc = struct.unpack_from("<I", b, base)[0]
        for _ in range(16):
            p = base + toc
            if p + 20 > len(b):
                break
            _size, magic, _ident, nxt, count = struct.unpack_from("<IIIII", b, p)
            if magic != 0xFFFFFFFE:
                break
            for i in range(min(count, 512)):
                key, off, _ = struct.unpack_from("<III", b, p + 20 + 12 * i)
                if key & 0x80000000:
                    continue  # Verweis auf benannten Schlüssel (selten)
                out.setdefault(key, item(off))
            if not nxt:
                break
            toc = nxt
    except (struct.error, ValueError, TypeError):
        pass
    return out


def _find_bookmark(data: bytes) -> dict[int, Any]:
    i = data.find(b"book")
    while 0 <= i < len(data) - 0x30:
        bm = parse_bookmark(data[i:])
        if bm:
            return bm
        i = data.find(b"book", i + 4)
    return {}


def _bookmark_fields(r: AnalyzerResult, group: str, bm: dict[int, Any], prefix: str = "") -> None:
    path = bm.get(0x1004)
    if isinstance(path, list) and path:
        add_path(r, group, prefix + "Original-Pfad", "/" + "/".join(str(x) for x in path if x),
                 "Pfad der Datei, auf die das Lesezeichen oder der Alias zeigt")
    for key, label in _BM_KEYS.items():
        if key in (0x1004, 0x1005, 0x1010, 0x2020, 0xD010) or key not in bm or bm[key] in (None, "", b""):
            continue
        v = bm[key]
        if isinstance(v, dt.timedelta):
            r.add(group, prefix + label, _mac_time(v.total_seconds()), risk=RISK_INFO, cat=CAT_TIME)
        elif key == 0xC011:
            r.add(group, prefix + label, str(v), risk=RISK_WARN, cat=CAT_PERSON,
                  note="Benutzerkonto, unter dem das Lesezeichen angelegt wurde")
        elif key in (0x2010, 0x2005, 0x2050, 0xF017):
            r.add(group, prefix + label, str(v), risk=RISK_WARN, cat=CAT_TEXT,
                  note="Name des Laufwerks oder der Freigabe, auf dem die Datei lag")
        elif key == 0x2011:
            r.add(group, prefix + label, str(v), risk=RISK_INFO, cat=CAT_DEVICE_ID)
        elif key == 0xF080:
            text = v.decode("latin-1", "replace") if isinstance(v, bytes) else str(v)
            for p in find_paths(text, 3):
                add_path(r, group, prefix + "Pfad (Sandbox-Freigabe)", p.split(";")[0])
        elif isinstance(v, (str, int, float)) and key not in (0xC012,):
            r.add(group, prefix + label, fmt.size(int(v)) if key == 0x2012 and isinstance(v, (int, float)) else v)


class Bookmark:
    name = "Lesezeichen/Alias"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "bookmark" and 0x30 < f.size < 16 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        bm = parse_bookmark(bytes(f.data[:16 << 20]))
        if not bm:
            r.add(G_BM, "Hinweis", "Lesezeichen nicht lesbar")
            return r
        _bookmark_fields(r, G_BM, bm)
        r.warnings.append("macOS-Lesezeichen/Alias verrät Pfad und Laufwerk der Original-Datei")
        return r


# --- plist-Extras ------------------------------------------------------------------------------------------------

def _decode_nested(raw: bytes) -> Any:
    """Bearbeitungsdaten von Fotos (AAE): oft zlib-komprimierte plist."""
    def inflate(wbits: int):
        return lambda d: zlib.decompressobj(wbits).decompress(d, 64 << 20)

    for attempt in (inflate(-15), inflate(15), lambda d: d):
        try:
            data = attempt(raw)
            return plistlib.loads(data)
        except (zlib.error, *PLIST_ERRORS):  # Format ausprobieren; passt keines, sagt es der Aufrufer
            continue
    return None


def _flatten(value: Any, prefix: str = "", out: list | None = None, limit: int = 60) -> list[tuple[str, Any]]:
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), out, limit)
    elif isinstance(value, list):
        for i, v in enumerate(value[:20]):
            _flatten(v, f"{prefix}[{i}]", out, limit)
    elif isinstance(value, bytes):
        out.append((prefix, f"{fmt.size(len(value))} Binärdaten"))
    else:
        out.append((prefix, value))
    return out


class PlistExtras:
    name = "plist-Extras"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "plist" and 0 < f.size <= 32 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            data = plistlib.loads(bytes(f.data))
        except Exception as e:  # noqa: BLE001 - plistlib wirft je nach Fehler Verschiedenes
            r.add(G_PL, "Hinweis", f"plist nicht lesbar: {type(e).__name__}")
            return r
        if isinstance(data, dict) and "adjustmentData" in data:
            r.add(G_PL, "Bearbeitet mit", str(data.get("adjustmentEditorBundleID") or data.get(
                "adjustmentFormatIdentifier") or "?"), risk=RISK_INFO, cat=CAT_SOFTWARE,
                note="Fotos-App: Bearbeitungsschritte eines Bildes (Zuschnitt, Filter …) liegen in dieser Datei")
            nested = _decode_nested(data["adjustmentData"]) if isinstance(data["adjustmentData"], bytes) else None
            for k, v in _flatten(nested)[:60] if nested is not None else []:
                r.add(G_PL, f"Bearbeitung: {k}", v)
            if nested is None and isinstance(data["adjustmentData"], bytes):
                r.add(G_PL, "Bearbeitungsdaten", f"{fmt.size(len(data['adjustmentData']))} in einem eigenen Format des "
                                                 "Programms, nicht ausgewertet")
        if isinstance(data, dict) and data.get("$archiver") == "NSKeyedArchiver":
            strings = [x for x in data.get("$objects", []) if isinstance(x, str) and x != "$null"]
            r.add(G_PL, "Archiv (NSKeyedArchiver)", f"{fmt.num(len(strings))} Texte",
                  note="von einer App gespeicherte Objekte; ExifTool zeigt nur die Rohstruktur")
            for s in strings[:50]:
                personal = bool(EMAIL_RE.search(s) or user_of_path(s))
                r.add(G_PL, "Text im Archiv", s[:1000], risk=RISK_WARN if personal else "",
                      cat=CAT_PERSON if personal else "")
        for path, v in _walk_bytes(data):
            bm = _find_bookmark(v) if b"book" in v[:64] else {}
            if bm:
                _bookmark_fields(r, G_PL, bm, prefix=f"{path}: ")
        return r


def _walk_bytes(value: Any, prefix: str = "", depth: int = 0):
    if depth > 12:
        return
    if isinstance(value, dict):
        for k, v in list(value.items())[:2000]:
            yield from _walk_bytes(v, f"{prefix}.{k}" if prefix else str(k), depth + 1)
    elif isinstance(value, list):
        for i, v in enumerate(value[:2000]):
            yield from _walk_bytes(v, f"{prefix}[{i}]", depth + 1)
    elif isinstance(value, bytes):
        yield prefix, value


# --- iWork -------------------------------------------------------------------------------------------------------

def snappy_decompress(data: bytes, limit: int = 64 << 20) -> bytes:
    """Snappy-Rohformat (ohne Rahmen), wie in iWork-.iwa-Dateien."""
    pos = 0
    length = shift = 0
    while pos < len(data):
        c = data[pos]
        pos += 1
        length |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            break
    if length > limit:
        raise ValueError("zu groß")
    out = bytearray()
    while pos < len(data) and len(out) < length:
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            n = tag >> 2
            if n >= 60:
                k = n - 59
                n = int.from_bytes(data[pos:pos + k], "little")
                pos += k
            n += 1
            out += data[pos:pos + n]
            pos += n
            continue
        if kind == 1:
            n = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | data[pos]
            pos += 1
        elif kind == 2:
            n = (tag >> 2) + 1
            off = int.from_bytes(data[pos:pos + 2], "little")
            pos += 2
        else:
            n = (tag >> 2) + 1
            off = int.from_bytes(data[pos:pos + 4], "little")
            pos += 4
        if off == 0 or off > len(out):
            raise ValueError("ungültiger Verweis")
        for _ in range(n):
            out.append(out[-off])
    return bytes(out)


def iwa_payload(raw: bytes) -> bytes:
    """iWork-.iwa: Folge von Blöcken (0x00, 3 Bytes Länge, Snappy-Daten)."""
    out = bytearray()
    pos = 0
    while pos + 4 <= len(raw) and len(out) < 64 << 20:
        if raw[pos] != 0:
            break
        n = int.from_bytes(raw[pos + 1:pos + 4], "little")
        out += snappy_decompress(raw[pos + 4:pos + 4 + n])
        pos += 4 + n
    return bytes(out)


class IworkDetails:
    name = "iWork-Details"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "iwork"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            zf = zipfile.ZipFile(f.path)
        except ZIP_ERRORS as e:
            r.add(G_IW, "Hinweis", f"nicht lesbar: {e}")
            return r
        with zf:
            names = set(zf.namelist())
            broken: list[str] = []
            big: list[str] = []

            def read(n: str, limit: int = 32 << 20) -> bytes:
                try:
                    if zf.getinfo(n).file_size > limit:
                        big.append(n)
                        return b""
                    return zf.read(n)
                except ZIP_ERRORS:
                    broken.append(n)
                    return b""

            if "Metadata/DocumentIdentifier" in names:
                r.add(G_IW, "Dokument-ID", read("Metadata/DocumentIdentifier").decode("utf-8", "replace").strip(),
                      risk=RISK_INFO, cat=CAT_LINK_ID, note="bleibt in allen Kopien und Fassungen des Dokuments gleich")
            for n, label in (("Metadata/Properties.plist", "Eigenschaft"),
                             ("Metadata/BuildVersionHistory.plist", "Bearbeitet mit")):
                if n not in names:
                    continue
                try:
                    data = plistlib.loads(read(n))
                except PLIST_ERRORS:
                    broken.append(n)
                    continue
                if isinstance(data, list):
                    for v in data[:50]:
                        r.add(G_IW, label, str(v), risk=RISK_INFO, cat=CAT_SOFTWARE,
                              note="Versionen der Apps, mit denen das Dokument bearbeitet wurde (ältestes zuerst)")
                elif isinstance(data, dict):
                    for k, v in _flatten(data, limit=40):
                        r.add(G_IW, f"{label}: {k}", v, risk=RISK_INFO if "UUID" in k or "uuid" in k else "",
                              cat=CAT_LINK_ID if "UUID" in k or "uuid" in k else "")
            paths: list[str] = []
            emails: list[str] = []
            for n in sorted(x for x in names if x.endswith(".iwa"))[:200]:
                try:
                    text = iwa_payload(read(n)).decode("utf-8", "replace")
                except ValueError:
                    broken.append(n)
                    continue
                for p in find_paths(text, 10):
                    if p not in paths and (user_of_path(p) or p.startswith("file:")):
                        paths.append(p)
                for m in EMAIL_RE.findall(text):
                    if m not in emails:
                        emails.append(m)
            for p in paths[:30]:
                add_path(r, G_IW, "Pfad im Dokument", p, "z. B. Herkunft eingefügter Dateien")
            for m in emails[:30]:
                r.add(G_IW, "E-Mail-Adresse im Dokument", m, risk=RISK_WARN, cat=CAT_PERSON,
                      note="z. B. von Kommentaren, Zusammenarbeit oder Links")
            if any(n.startswith("preview") for n in names):
                r.add(G_IW, "Vorschaubild", "vorhanden (wird mit untersucht)", risk=RISK_INFO)
            r.unread(G_IW, [n for n in broken if n not in big])
            r.unread(G_IW, big, too_big=True)
        return r


# --- Provisioning-Profil (iOS/macOS) -----------------------------------------------------------------------------

class MobileProvision:
    name = "Provisioning-Profil"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.display_name.lower().endswith((".mobileprovision", ".provisionprofile")) and f.size < 4 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = bytes(f.data)
        start, end = b.find(b"<?xml"), b.find(b"</plist>")
        try:
            data = plistlib.loads(b[start:end + 8] if 0 <= start < end else b"")
            if not isinstance(data, dict):
                raise ValueError("kein Verzeichnis")
        except PLIST_ERRORS:
            r.unread(G_PROV, ["plist"])
            return r
        for key, label, risk, cat in (("Name", "Name", RISK_INFO, ""), ("AppIDName", "App", RISK_INFO, ""),
                                      ("TeamName", "Team (Entwickler)", RISK_WARN, CAT_PERSON),
                                      ("TeamIdentifier", "Team-ID", RISK_INFO, CAT_LINK_ID),
                                      ("CreationDate", "Erstellt", RISK_INFO, CAT_TIME),
                                      ("ExpirationDate", "Gültig bis", "", "")):
            v = data.get(key)
            if v:
                r.add(G_PROV, label, ", ".join(map(str, v)) if isinstance(v, list) else str(v), risk=risk, cat=cat)
        devices = data.get("ProvisionedDevices") or []
        if devices:
            r.add(G_PROV, "Registrierte Geräte", fmt.num(len(devices)), risk=RISK_WARN, cat=CAT_DEVICE_ID,
                  note="Kennungen (UDID) der iPhones/iPads/Macs, auf denen die App laufen darf")
            for d in devices[:50]:
                r.add(G_PROV, "Geräte-Kennung (UDID)", str(d), risk=RISK_WARN, cat=CAT_DEVICE_ID)
        names = cert_names(b, 24)
        if names:
            r.add(G_PROV, "Zertifikate", "; ".join(names), risk=RISK_WARN, cat=CAT_PERSON)
        return r


# --- Code-Signatur (Mach-O, DMG) ---------------------------------------------------------------------------------

def parse_codesign(blob: bytes) -> dict:
    """SuperBlob einer Apple-Code-Signatur: Kennung, Team-ID, Entitlements, Namen aus dem Zertifikat."""
    res: dict = {}
    try:
        magic, _length, count = struct.unpack_from(">III", blob, 0)
        if magic != 0xFADE0CC0:
            return res
        for i in range(min(count, 64)):
            _typ, off = struct.unpack_from(">II", blob, 12 + 8 * i)
            m, ln = struct.unpack_from(">II", blob, off)
            sub = blob[off:off + ln]
            if m == 0xFADE0C02 and len(sub) > 0x34 and "identifier" not in res:  # CodeDirectory
                version = struct.unpack_from(">I", sub, 8)[0]
                ident = struct.unpack_from(">I", sub, 0x14)[0]
                res["identifier"] = sub[ident:sub.find(b"\x00", ident)].decode("utf-8", "replace")
                if version >= 0x20200 and len(sub) >= 0x34:
                    team = struct.unpack_from(">I", sub, 0x30)[0]
                    if team:
                        res["team"] = sub[team:sub.find(b"\x00", team)].decode("utf-8", "replace")
            elif m == 0xFADE7171:  # Entitlements (XML-plist)
                try:
                    res["entitlements"] = plistlib.loads(sub[8:])
                except PLIST_ERRORS:
                    res["broken"] = ["Entitlements"]
            elif m == 0xFADE0B01:  # CMS-Signatur
                res["certs"] = cert_names(sub[8:], 24)
    except (struct.error, ValueError):
        res["broken"] = [*res.get("broken", []), "SuperBlob"]  # so heißt die ganze Signatur bei Apple
    return res


def codesign_fields(r: AnalyzerResult, info: dict, prefix: str = "") -> None:
    if not info:
        return
    if info.get("identifier"):
        r.add(G_SIGN, prefix + "Kennung", info["identifier"], risk=RISK_INFO)
    if info.get("team"):
        r.add(G_SIGN, prefix + "Team-ID", info["team"], risk=RISK_INFO, cat=CAT_LINK_ID,
              note="Kennung des Entwicklerkontos bei Apple: gleich bei allen Programmen dieses Entwicklers")
    certs = info.get("certs") or []
    if certs:
        r.add(G_SIGN, prefix + "Zertifikat", "; ".join(certs), risk=RISK_WARN if any(
            "Developer ID" in c or "Apple Development" in c or "Mac Developer" in c for c in certs) else RISK_INFO,
            cat=CAT_PERSON, note="„Developer ID Application: Name (Team)“ nennt den Entwickler oder die Firma")
    elif "SuperBlob" not in info.get("broken", ()):
        r.add(G_SIGN, prefix + "Zertifikat", "keins (ad hoc signiert)" if info.get("identifier") else "keins")
    r.unread(G_SIGN, info.get("broken", ()))
    ent = info.get("entitlements")
    if isinstance(ent, dict) and ent:
        r.add(G_SIGN, prefix + "Berechtigungen", ", ".join(list(ent)[:30]))


# --- Disk-Image (DMG) und ICNS -----------------------------------------------------------------------------------

class DmgDetails:
    name = "Disk-Image"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "dmg" and f.size > 512

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        koly = bytes(f.data[f.size - 512:f.size])
        if koly[:4] != b"koly":
            return r
        xml_off, xml_len = struct.unpack_from(">QQ", koly, 0xD8)
        r.add(G_DMG, "Format", f"UDIF Version {struct.unpack_from('>I', koly, 4)[0]}")
        if 0 < xml_len < 64 << 20 and xml_off + xml_len <= f.size:
            try:
                pl = plistlib.loads(bytes(f.data[xml_off:xml_off + xml_len]))
                for part in (pl.get("resource-fork", {}).get("blkx") or [])[:50]:
                    name = part.get("Name") or part.get("CFName")
                    if name:
                        r.add(G_DMG, "Partition", str(name))
            except Exception:  # noqa: BLE001
                r.add(G_DMG, "Hinweis", "Partitionstabelle nicht lesbar")
        tail = bytes(f.data[max(0, f.size - (2 << 20)):f.size - 512])
        i = tail.rfind(b"\xfa\xde\x0c\xc0")
        if i >= 0:
            codesign_fields(r, parse_codesign(tail[i:]))
        else:
            r.add(G_SIGN, "Signatur", "keine")
        return r


class IcnsDetails:
    name = "ICNS"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "icns" and f.size > 8

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = f.data
        pos = 8
        kinds = []
        while pos + 8 <= f.size and len(kinds) < 200:
            typ = bytes(b[pos:pos + 4])
            n = struct.unpack_from(">I", b, pos + 4)[0]
            if n < 8:
                break
            data = bytes(b[pos + 8:pos + min(n, 16)])
            fmt_ = "PNG" if data.startswith(b"\x89PNG") else ("JPEG 2000" if data[4:8] == b"jP  " else "Rohdaten")
            kinds.append(f"{typ.decode('latin-1')} ({fmt_}, {fmt.size(n - 8, exact=False)})")
            if typ == b"info":
                try:
                    pl = plistlib.loads(bytes(b[pos + 8:pos + n]))
                    for k, v in _flatten(pl, limit=20):
                        r.add("ICNS-Symbol", f"Info: {k}", v)
                except PLIST_ERRORS:
                    r.unread("ICNS-Symbol", ["info"])
            pos += n
        if kinds:
            r.add("ICNS-Symbol", "Bilder", ", ".join(kinds))
        return r

