"""Testdateien für V6b (7z, RAR, CAB, ISO) mit ausgedachten Werten (Canary-Werte).

RAR und CAB werden von Hand nach den Formatbeschreibungen gebaut (nur „gespeichert“, ohne Kompression), weil es
dafür keine freien Schreib-Bibliotheken gibt; 7z mit py7zr, ISO mit pycdlib.
"""

from __future__ import annotations

import datetime as dt
import io
import struct
import zlib

CANARY_USER = "rmcanaryuser"
CANARY_COMMENT = "RMCANARY_RARKOMMENTAR"
CANARY_PUBLISHER = "RMCANARY_PUBLISHER"
CANARY_PREPARER = "RMCANARY_PREPARER"


def _vint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _rar5_block(htype: int, fields: bytes, extra: bytes = b"", data: bytes = b"", hflags: int = 0) -> bytes:
    if extra:
        hflags |= 0x0001
    if data:
        hflags |= 0x0002
    body = _vint(htype) + _vint(hflags)
    if extra:
        body += _vint(len(extra))
    if data:
        body += _vint(len(data))
    body += fields + extra
    head = _vint(len(body)) + body
    return struct.pack("<I", zlib.crc32(head)) + head + data


def _rar5_record(rtype: int, payload: bytes) -> bytes:
    rec = _vint(rtype) + payload
    return _vint(len(rec)) + rec


def _rar5_file(htype: int, name: str, data: bytes, mtime: int, host_os: int, attrs: int, extra: bytes = b"") -> bytes:
    nb = name.encode()
    fields = (_vint(0x0002 | 0x0004) + _vint(len(data)) + _vint(attrs) + struct.pack("<II", mtime, zlib.crc32(data))
              + _vint(0) + _vint(host_os) + _vint(len(nb)) + nb)
    return _rar5_block(htype, fields, extra, data)


def make_rar5(path, mtime: int = 1714979290, meta: bool = True) -> None:
    """RAR5 mit Archiv-Metadaten (Name, Zeit; bsdtar kennt sie nicht), Kommentar, Unix-Datei mit Besitzer und Zeiten."""
    arcname = "RMCANARY_ARCHIVNAME.rar".encode()
    meta_rec = _vint(0x0001 | 0x0002 | 0x0004) + _vint(len(arcname)) + arcname + struct.pack("<I", mtime + 60)
    main = _rar5_block(1, _vint(0), _rar5_record(0x02, meta_rec) if meta else b"")
    cmt = _rar5_file(3, "CMT", CANARY_COMMENT.encode(), mtime, 1, 0)
    owner = _rar5_record(0x06, _vint(0x01 | 0x02 | 0x04 | 0x08) + _vint(len(CANARY_USER)) + CANARY_USER.encode()
                         + _vint(5) + b"staff" + _vint(501) + _vint(20))
    times = _rar5_record(0x03, _vint(0x01 | 0x04 | 0x08) + struct.pack("<II", mtime - 3600, mtime + 7200))
    f1 = _rar5_file(2, "projekt/IMG_20240506_090810.txt", b"RMCANARY_RARINHALT", mtime, 1, 0o100644,
                    owner + times)
    end = _rar5_block(5, _vint(0))
    with open(path, "wb") as fh:
        fh.write(b"Rar!\x1a\x07\x01\x00" + main + cmt + f1 + end)


def _dos(d: dt.datetime) -> tuple[int, int]:
    return ((d.year - 1980) << 9) | (d.month << 5) | d.day, (d.hour << 11) | (d.minute << 5) | (d.second // 2)


def make_cab(path, files: list[tuple[str, bytes]], set_id: int = 4242, next_cab: str = "") -> None:
    """Unkomprimierte CAB (ein Ordner, ein Datenblock); optional Verweis auf eine Folge-CAB."""
    flags = 0x0002 if next_cab else 0
    tail = (next_cab.encode() + b"\x00" + b"Disk 2\x00") if next_cab else b""
    header_len = 36 + len(tail)
    folder_len = 8
    entries = b""
    off = 0
    blob = b""
    date, time = _dos(dt.datetime(2024, 5, 6, 9, 8, 10))
    for name, data in files:
        nb = name.encode("utf-8")
        attrs = 0x20 | (0x80 if not name.isascii() else 0)
        entries += struct.pack("<IIHHHH", len(data), off, 0, date, time, attrs) + nb + b"\x00"
        off += len(data)
        blob += data
    coff_files = header_len + folder_len
    data_start = coff_files + len(entries)
    cfdata = struct.pack("<IHH", 0, len(blob), len(blob)) + blob
    total = data_start + len(cfdata)
    head = struct.pack("<4sIIIIIBBHHHHH", b"MSCF", 0, total, 0, coff_files, 0, 3, 1, 1, len(files), flags,
                       set_id, 0) + tail
    folder = struct.pack("<IHH", data_start, 1, 0)
    with open(path, "wb") as fh:
        fh.write(head + folder + entries + cfdata)


def make_7z(path) -> None:
    import py7zr

    with py7zr.SevenZipFile(path, "w") as z:
        z.writestr(b"RMCANARY_7ZINHALT", "ordner/IMG_20240506_090810.txt")
        z.writestr(b"x" * 500, "ordner/b.bin")


def make_iso(path) -> None:
    import pycdlib

    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", sys_ident="RMCANARY_SYS", vol_ident="RMCANARY_VOL",
            pub_ident_str=CANARY_PUBLISHER, preparer_ident_str=CANARY_PREPARER, app_ident_str="RMCANARY_APP")
    data = b"RMCANARY_ISOINHALT"
    iso.add_directory("/ORDNER", rr_name="ordner", joliet_path="/ordner")
    iso.add_fp(io.BytesIO(data), len(data), "/ORDNER/NOTIZ.TXT;1", rr_name="notiz.txt",
               joliet_path="/ordner/notiz.txt")
    iso.write(str(path))
    iso.close()
