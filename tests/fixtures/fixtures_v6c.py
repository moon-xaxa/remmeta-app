"""Handgebaute Verknüpfungen für V6c (nach [MS-SHLLINK]). Nur ausgedachte Werte (Canary)."""

from __future__ import annotations

import datetime as dt
import struct
import uuid

CANARY_LABEL = "RMCANARY_STICK"
CANARY_PC = "rmcanary-pc"
CANARY_MAC = 0x0011223344AA
CANARY_TARGET = "E:\\RMCANARY_ORDNER\\geheim.txt"
CANARY_TIME = dt.datetime(2024, 5, 6, 7, 8, 9, tzinfo=dt.UTC)
_CLSID = bytes.fromhex("0114020000000000c000000000000046")


def _filetime(d: dt.datetime) -> int:
    return int((d - dt.datetime(1601, 1, 1, tzinfo=dt.UTC)).total_seconds() * 10_000_000)


def uuid1(when: dt.datetime, node: int, clock_seq: int = 0x1234) -> uuid.UUID:
    t = int((when - dt.datetime(1582, 10, 15, tzinfo=dt.UTC)).total_seconds() * 10_000_000)
    return uuid.UUID(fields=(t & 0xFFFFFFFF, (t >> 32) & 0xFFFF, ((t >> 48) & 0x0FFF) | 0x1000,
                             0x80 | ((clock_seq >> 8) & 0x3F), clock_seq & 0xFF, node))


def _ustr(s: str) -> bytes:
    return struct.pack("<H", len(s)) + s.encode("utf-16-le")


def make_lnk(*, args: str = "", appended: bytes = b"") -> bytes:
    flags = 0x02 | 0x04 | 0x80 | (0x20 if args else 0)  # HasLinkInfo, HasName, IsUnicode, HasArguments
    ft = _filetime(CANARY_TIME)
    header = struct.pack("<I16sII3QIiIHHII", 0x4C, _CLSID, flags, 0x20, ft, ft, ft, 12345, 0, 1, 0, 0, 0, 0)
    # LinkInfo mit VolumeID (Wechseldatenträger, Seriennummer, Name) und lokalem Pfad
    label = CANARY_LABEL.encode("cp1252") + b"\x00"
    volume = struct.pack("<IIII", 16 + len(label), 2, 0x1234ABCD, 0x10) + label
    base = CANARY_TARGET.encode("cp1252") + b"\x00"
    off_vol = 0x1C
    off_base = off_vol + len(volume)
    off_suffix = off_base + len(base)
    body = volume + base + b"\x00"
    info = struct.pack("<IIIIIII", 0x1C + len(body), 0x1C, 1, off_vol, off_base, 0, off_suffix) + body
    strings = _ustr("RMCANARY Kommentar") + (_ustr(args) if args else b"")
    # TrackerDataBlock: Rechnername und Kennungen (UUID v1 mit MAC-Adresse)
    file_id = uuid1(CANARY_TIME, CANARY_MAC)
    vol_id = uuid.UUID("12345678-1234-4234-8234-123456789abc")
    tracker = struct.pack("<IIII", 0x60, 0xA0000003, 0x58, 0) + CANARY_PC.encode().ljust(16, b"\x00")
    tracker += vol_id.bytes_le + file_id.bytes_le + vol_id.bytes_le + file_id.bytes_le
    return header + info + strings + tracker + b"\x00\x00\x00\x00" + appended
