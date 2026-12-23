"""VBA-Makros aus OLE-Verbunddateien lesen (nur Quelltext anzeigen, nie ausführen).

Eigene Umsetzung nach Microsofts Spezifikation [MS-OVBA] statt oletools: oletools zieht pcodedmp (GPL-3) mit,
was eine spätere Veröffentlichung von remmeta unter freier Lizenzwahl verhindern würde (PLAN.md Abschnitt 3).
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

import olefile

MAX_CODE = 2 * 1024 * 1024  # pro Modul

# Hinweise auf automatisch startenden oder gefährlichen Code (nur Anzeige)
AUTO_EXEC = re.compile(r"\b(Auto_?Open|AutoExec|AutoNew|AutoClose|Auto_Close|Document_Open|Document_Close|"
                       r"Document_New|Workbook_Open|Workbook_Activate|Workbook_BeforeClose|DocumentOpen)\b", re.I)
SUSPICIOUS = re.compile(r"\b(Shell|WScript\.Shell|CreateObject|GetObject|URLDownloadToFile|XMLHTTP|WinHttp|"
                        r"ShellExecute|PowerShell|cmd\.exe|CallByName|ExecuteExcel4Macro|VirtualAlloc|"
                        r"RtlMoveMemory|Declare (?:PtrSafe )?Function|Environ|Kill|SaveToFile|ADODB\.Stream)\b", re.I)


@dataclass
class VbaModule:
    name: str
    stream: str
    kind: str  # "Modul", "Klasse/Dokument"
    code: str


@dataclass
class VbaProject:
    storage: str  # Pfad der VBA-Ablage in der OLE-Datei, z. B. "Macros/VBA"
    name: str = ""
    description: str = ""
    helpfile: str = ""
    codepage: int = 1252
    modules: list[VbaModule] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def auto_exec(self) -> list[str]:
        return sorted({m.group(0) for mod in self.modules for m in AUTO_EXEC.finditer(mod.code)})

    def suspicious(self) -> list[str]:
        return sorted({m.group(0) for mod in self.modules for m in SUSPICIOUS.finditer(mod.code)}, key=str.lower)


def decompress(data: bytes) -> bytes:
    """Komprimierter VBA-Container ([MS-OVBA] 2.4.1)."""
    if not data or data[0] != 1:
        raise ValueError("kein komprimierter VBA-Container")
    out = bytearray()
    pos = 1
    n = len(data)
    while pos + 2 <= n:
        chunk_start = pos
        header = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        size = (header & 0x0FFF) + 3
        chunk_end = min(chunk_start + size, n)
        if not header & 0x8000:  # unkomprimierter Block
            out += data[pos:pos + 4096]
            pos += 4096
            continue
        dstart = len(out)
        while pos < chunk_end:
            flags = data[pos]
            pos += 1
            for bit in range(8):
                if pos >= chunk_end:
                    break
                if not (flags >> bit) & 1:
                    out.append(data[pos])
                    pos += 1
                    continue
                if pos + 2 > chunk_end:
                    pos = chunk_end
                    break
                token = struct.unpack_from("<H", data, pos)[0]
                pos += 2
                diff = len(out) - dstart
                bits = max((diff - 1).bit_length(), 4)
                offset = (token >> (16 - bits)) + 1
                length = (token & (0xFFFF >> bits)) + 3
                if offset > len(out):
                    raise ValueError("ungültiger Verweis im VBA-Container")
                for _ in range(length):
                    out.append(out[-offset])
        if len(out) > 64 * MAX_CODE:
            break
    return bytes(out)


def _records(d: bytes):
    pos = 0
    while pos + 6 <= len(d):
        rid, size = struct.unpack_from("<HI", d, pos)
        pos += 6
        if rid == 0x0009:  # PROJECTVERSION: Größenfeld sagt 4, es folgen aber 6 Bytes
            size = 6
        yield rid, d[pos:pos + size]
        pos += size


def _libid_path(libid: str) -> str:
    """„*\\G{…}#2.0#0#C:\\Windows\\…\\stdole2.tlb#OLE Automation“ → Pfad bzw. ganzer Eintrag."""
    parts = libid.split("#")
    return parts[3] if len(parts) >= 4 and parts[3] else libid


def vba_storages(ole: olefile.OleFileIO) -> list[str]:
    """Pfade aller VBA-Ablagen (Ordner mit „dir“-Stream) in einer OLE-Datei."""
    out = []
    for entry in ole.listdir(streams=True, storages=False):
        if len(entry) >= 2 and entry[-1].lower() == "dir" and entry[-2].upper() == "VBA":
            out.append("/".join(entry[:-1]))
    return out


def read_project(ole: olefile.OleFileIO, storage: str) -> VbaProject:
    proj = VbaProject(storage)
    try:
        d = decompress(ole.openstream(storage + "/dir").read())
    except (OSError, ValueError, IndexError, struct.error) as e:
        proj.errors.append(f"Verzeichnis nicht lesbar: {e}")
        return proj
    enc = "cp1252"
    cur: dict = {}
    mods: list[dict] = []
    for rid, data in _records(d):
        if rid == 0x0003 and len(data) >= 2:
            proj.codepage = struct.unpack_from("<H", data)[0]
            enc = f"cp{proj.codepage}"
            try:
                "".encode(enc)
            except LookupError:
                enc = "cp1252"
        elif rid == 0x0004:
            proj.name = data.decode(enc, "replace")
        elif rid == 0x0005:
            proj.description = data.decode(enc, "replace")
        elif rid == 0x0006:
            proj.helpfile = data.decode(enc, "replace")
        elif rid == 0x000D and len(data) >= 4:  # REFERENCEREGISTERED
            n = struct.unpack_from("<I", data)[0]
            proj.references.append(_libid_path(data[4:4 + n].decode(enc, "replace")))
        elif rid == 0x000E and len(data) >= 4:  # REFERENCEPROJECT: absoluter und relativer Pfad
            n = struct.unpack_from("<I", data)[0]
            proj.references.append(_libid_path(data[4:4 + n].decode(enc, "replace")))
            if 8 + n <= len(data):
                m = struct.unpack_from("<I", data, 4 + n)[0]
                rel = data[8 + n:8 + n + m].decode(enc, "replace")
                if rel:
                    proj.references.append(_libid_path(rel))
        elif rid == 0x0019:  # MODULENAME beginnt ein Modul
            cur = {"name": data.decode(enc, "replace"), "stream": "", "offset": 0, "kind": "Modul"}
            mods.append(cur)
        elif rid == 0x0047 and cur:
            cur["name"] = data.decode("utf-16-le", "replace") or cur["name"]
        elif rid == 0x001A and cur:
            cur["stream"] = data.decode(enc, "replace")
        elif rid == 0x0032 and cur:
            cur["stream"] = data.decode("utf-16-le", "replace") or cur["stream"]
        elif rid == 0x0031 and cur and len(data) >= 4:
            cur["offset"] = struct.unpack_from("<I", data)[0]
        elif rid == 0x0022 and cur:
            cur["kind"] = "Klasse/Dokument"
    proj.references = list(dict.fromkeys(r for r in proj.references if r))
    for m in mods:
        stream = f"{storage}/{m['stream'] or m['name']}"
        try:
            raw = ole.openstream(stream).read()
            code = decompress(raw[m["offset"]:])[:MAX_CODE].decode(enc, "replace")
        except (OSError, ValueError, IndexError, struct.error) as e:
            proj.errors.append(f"Modul {m['name']}: {e}")
            continue
        code = code.replace("\r\n", "\n")
        proj.modules.append(VbaModule(m["name"], m["stream"], m["kind"], code))
    return proj


def strip_attributes(code: str) -> str:
    """Quelltext ohne die automatisch erzeugten „Attribute VB_…“-Zeilen."""
    return "\n".join(line for line in code.split("\n") if not line.startswith("Attribute VB_")).strip()
