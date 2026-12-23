"""macOS-Zusatzdaten: Parser für AppleDouble-Dateien (``._name``) und Deutung bekannter xattrs."""

from __future__ import annotations

import datetime as dt
import plistlib
import struct

from ..base import PLIST_ERRORS

APPLEDOUBLE_MAGIC = 0x00051607
APPLESINGLE_MAGIC = 0x00051600
_ENTRY_NAMES = {1: "Daten-Fork", 2: "Resource-Fork", 3: "Echter Name", 4: "Kommentar", 8: "Datumsangaben",
                9: "Finder-Info", 10: "Macintosh-Info", 12: "MS-DOS-Info", 13: "Kurzname", 15: "Verzeichnis-ID"}


def parse_appledouble(data: bytes) -> dict:
    """Liest Einträge und erweiterte Attribute aus einer AppleDouble/AppleSingle-Datei.

    Rückgabe: {"entries": [(id, name, offset, length)], "xattrs": {name: bytes}, "resource_fork": int}
    """
    if len(data) < 26:
        raise ValueError("zu kurz")
    magic, _version = struct.unpack_from(">II", data, 0)
    if magic not in (APPLEDOUBLE_MAGIC, APPLESINGLE_MAGIC):
        raise ValueError("keine AppleDouble-Datei")
    n = struct.unpack_from(">H", data, 24)[0]
    out: dict = {"entries": [], "xattrs": {}, "resource_fork": 0}
    for i in range(min(n, 64)):
        p = 26 + 12 * i
        if p + 12 > len(data):
            break
        eid, off, length = struct.unpack_from(">III", data, p)
        out["entries"].append((eid, _ENTRY_NAMES.get(eid, f"Eintrag {eid}"), off, length))
        if eid == 2:
            out["resource_fork"] = length
        if eid == 9 and length > 32 + 2 + 36:
            out["xattrs"].update(_parse_attr_block(data, off + 32 + 2, off + length))
            if any(data[off:off + 32]):
                out["xattrs"].setdefault("com.apple.FinderInfo", bytes(data[off:off + 32]))
    return out


def _parse_attr_block(data: bytes, p: int, end: int) -> dict[str, bytes]:
    # attr_header: 'ATTR', debug_tag, total_size, data_start, data_length, reserved[3], flags(2), num_attrs(2)
    if p + 36 > len(data) or data[p:p + 4] != b"ATTR":
        return {}
    num = struct.unpack_from(">H", data, p + 34)[0]
    q = p + 36
    attrs: dict[str, bytes] = {}
    for _ in range(min(num, 1000)):
        if q + 11 > len(data):
            break
        off, length, _flags, namelen = struct.unpack_from(">IIHB", data, q)
        name = data[q + 11:q + 11 + namelen].rstrip(b"\x00").decode("utf-8", "replace")
        attrs[name] = bytes(data[off:off + length])
        q = (q + 11 + namelen + 3) & ~3  # auf 4 Bytes ausgerichtet
    return attrs


def _plist_value(raw: bytes):
    try:
        return plistlib.loads(raw)
    except PLIST_ERRORS:  # die Aufrufer zeigen dann die rohen Bytes
        return None


def _list_text(value, raw: bytes) -> str:
    return repr(raw[:200]) if value is None else ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def describe_xattr(name: str, raw: bytes) -> tuple[str, str, bool]:
    """(lesbarer Wert, Erklärung, sensibel?) für ein erweitertes Attribut."""
    if name == "com.apple.metadata:kMDItemWhereFroms":
        v = _plist_value(raw)
        urls = ", ".join(map(str, v)) if isinstance(v, list) else repr(raw[:200])
        return urls, "Download-Adresse und Seite, von der die Datei stammt", True
    if name == "com.apple.quarantine":
        parts = raw.decode("utf-8", "replace").split(";")
        txt = raw.decode("utf-8", "replace")
        if len(parts) >= 3:
            try:
                when = dt.datetime.fromtimestamp(int(parts[1], 16)).astimezone()
                txt = f"Programm: {parts[2] or '?'}, Zeit: {when:%Y-%m-%d %H:%M:%S}, Flags {parts[0]}"
                if len(parts) > 3 and parts[3]:
                    txt += f", Ereignis-ID {parts[3]}"
            except ValueError:
                pass
        return txt, "Download-Markierung: womit und wann die Datei aus dem Internet kam", True
    if name == "com.apple.metadata:kMDItemDownloadedDate":
        v = _plist_value(raw)
        return _list_text(v, raw), "Download-Zeitpunkt", True
    if name == "com.apple.metadata:_kMDItemUserTags":
        v = _plist_value(raw)
        return _list_text(v, raw), "Finder-Tags", False
    if name.startswith("com.apple.metadata:"):
        v = _plist_value(raw)
        return (str(v)[:500] if v is not None else raw[:200].hex()), "Spotlight-Metadaten", True
    if name == "com.apple.lastuseddate#PS" and len(raw) >= 8:
        secs = struct.unpack_from("<q", raw, 0)[0]
        try:
            return dt.datetime.fromtimestamp(secs).astimezone().isoformat(sep=" ", timespec="seconds"), \
                "Zuletzt geöffnet", True
        except (OverflowError, OSError, ValueError):
            pass
    if name == "com.apple.FinderInfo":
        return raw[:32].hex(), "Finder-Infos (Typ/Ersteller, Farbe)", False
    if name == "com.apple.macl":
        return f"{len(raw)} Bytes", "Zugriffsrechte von Apps (Datenschutz-System)", False
    if name == "com.apple.provenance":
        return raw.hex(), "Herkunfts-Kennung (welche App die Datei angelegt hat)", True
    if name == "Zone.Identifier":
        return raw.decode("utf-8", "replace"), "Windows-Download-Markierung", True
    try:
        txt = raw.decode("utf-8")
        if txt.isprintable():
            return txt[:500], "", False
    except UnicodeDecodeError:
        pass
    return raw[:64].hex() + ("…" if len(raw) > 64 else ""), f"{len(raw)} Bytes", False
