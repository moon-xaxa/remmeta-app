"""Kleine OLE-Verbunddatei schreiben (nur zum Herauslösen eingebetteter Objekte für die rekursive Analyse).

Eingebettete Excel-/PowerPoint-/Word-Objekte stecken in alten Office-Dateien als Unter-Ablage (z. B.
``ObjectPool/_1234567``). Damit die eingebettete Datei wie jede andere untersucht werden kann (ExifTool,
eigene Analysen), wird die Unter-Ablage hier als eigenständige Datei geschrieben.

Format: Version 3, Sektoren zu 512 Bytes, kleine Streams (< 4096 Bytes) im MiniStream. Ohne DIFAT-Sektoren,
also höchstens 109 FAT-Sektoren (≈ 7 MB); größere Objekte werden nicht herausgelöst.
"""

from __future__ import annotations

import struct
import uuid

SECT = 512
MINI = 64
CUTOFF = 4096
FREE, END, FATSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
MAX_FAT_SECTORS = 109
MAX_BYTES = (MAX_FAT_SECTORS * SECT // 4 - MAX_FAT_SECTORS - 64) * SECT  # grob ≈ 7 MB


class TooLarge(ValueError):
    pass


def _clsid_bytes(clsid: str) -> bytes:
    if not clsid:
        return b"\x00" * 16
    try:
        return uuid.UUID(clsid).bytes_le
    except ValueError:
        return b"\x00" * 16


def build_ole(streams: dict[str, bytes], clsids: dict[str, str] | None = None) -> bytes:
    """OLE-Datei aus Streams (Pfade mit „/“, Ablagen entstehen automatisch). ``clsids``: Pfad → CLSID ("" = Wurzel)."""
    clsids = clsids or {}
    if sum(len(v) for v in streams.values()) > MAX_BYTES:
        raise TooLarge("zu groß zum Herauslösen")
    entries: list[dict] = [{"name": "Root Entry", "type": 5, "children": [], "data": b"", "path": ""}]
    index = {"": 0}
    for full, data in streams.items():
        parts = full.split("/")
        for depth in range(1, len(parts) + 1):
            key = "/".join(parts[:depth])
            if key in index:
                continue
            is_stream = depth == len(parts)
            entries.append({"name": parts[depth - 1][:31], "type": 2 if is_stream else 1, "children": [],
                            "data": data if is_stream else b"", "path": key})
            index[key] = len(entries) - 1
            entries[index["/".join(parts[:depth - 1])]]["children"].append(index[key])

    sectors: list[bytes] = []
    fat: list[int] = []

    def alloc(data: bytes) -> int:
        start = len(sectors)
        n = max(1, (len(data) + SECT - 1) // SECT)
        for i in range(n):
            sectors.append(data[i * SECT:(i + 1) * SECT].ljust(SECT, b"\x00"))
            fat.append(start + i + 1 if i < n - 1 else END)
        return start

    ministream = bytearray()
    minifat: list[int] = []
    for e in entries:
        e.setdefault("start", END)
        e["size"] = len(e["data"])
        if e["type"] != 2 or not e["data"]:
            continue
        if len(e["data"]) >= CUTOFF:
            e["start"] = alloc(e["data"])
        else:
            start = len(ministream) // MINI
            n = (len(e["data"]) + MINI - 1) // MINI
            ministream += e["data"].ljust(n * MINI, b"\x00")
            minifat += [start + i + 1 if i < n - 1 else END for i in range(n)]
            e["start"] = start
    root = entries[0]
    if ministream:
        root["start"], root["size"] = alloc(bytes(ministream)), len(ministream)
    first_minifat, n_minifat = END, 0
    if minifat:
        n_minifat = (len(minifat) * 4 + SECT - 1) // SECT
        raw = struct.pack(f"<{len(minifat)}I", *minifat).ljust(n_minifat * SECT, b"\xff")
        first_minifat = alloc(raw)

    def tree(ids: list[int]) -> int:
        """Geschwister als Kette über den rechten Nachbarn (gültiger, unbalancierter Suchbaum)."""
        ids = sorted(ids, key=lambda i: (len(entries[i]["name"]), entries[i]["name"].upper()))
        for a, b in zip(ids, ids[1:]):
            entries[a]["right"] = b
        return ids[0] if ids else NOSTREAM

    for e in entries:
        e["child"] = tree(e["children"])
    dir_bytes = bytearray()
    for e in entries:
        name = e["name"].encode("utf-16-le") + b"\x00\x00"
        dir_bytes += name.ljust(64, b"\x00") + struct.pack("<HBB", len(name), e["type"], 1)
        dir_bytes += struct.pack("<III", NOSTREAM, e.get("right", NOSTREAM), e["child"])
        dir_bytes += _clsid_bytes(clsids.get(e["path"], "")) if e["type"] != 2 else b"\x00" * 16
        dir_bytes += struct.pack("<IQQ", 0, 0, 0)
        dir_bytes += struct.pack("<III", e["start"] if e["size"] or e["type"] == 5 else END, e["size"], 0)
    empty = b"\x00" * 64 + struct.pack("<HBB", 0, 0, 0) + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM) + \
        b"\x00" * 16 + struct.pack("<IQQ", 0, 0, 0) + struct.pack("<III", 0, 0, 0)
    while len(dir_bytes) % SECT:
        dir_bytes += empty
    first_dir = alloc(bytes(dir_bytes))

    n_fat = 1
    while n_fat * (SECT // 4) < len(sectors) + n_fat:
        n_fat += 1
    if n_fat > MAX_FAT_SECTORS:
        raise TooLarge("zu groß zum Herauslösen")
    fat_start = len(sectors)
    fat += [FATSECT] * n_fat
    fat += [FREE] * (n_fat * (SECT // 4) - len(fat))
    raw_fat = struct.pack(f"<{len(fat)}I", *fat)
    for i in range(n_fat):
        sectors.append(raw_fat[i * SECT:(i + 1) * SECT])
    difat = [fat_start + i for i in range(n_fat)] + [FREE] * (MAX_FAT_SECTORS - n_fat)
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16
    header += struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\x00" * 6
    header += struct.pack("<IIIIIIIII", 0, n_fat, first_dir, 0, CUTOFF, first_minifat, n_minifat, END, 0)
    header += struct.pack(f"<{MAX_FAT_SECTORS}I", *difat)
    return header + b"".join(sectors)
