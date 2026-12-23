"""Testdateien für M3a2 (M4A ohne ffmpeg), in reinem Python gebaut, nur ausgedachte Daten.

Lockvögel („RMCANARY“, „Mustermann“) an allen typischen Stellen: iTunes-Angaben (``ilst``) samt Cover, Ort
(``©xyz``), Spurname (``trak/udta``), Handler-Name, XMP (``uuid``), Füllbereich (``free``), Kapitelspur
(``tref``/``chap``), versteckte Bytes im ``mdat`` und angehängte Daten. Dazu Zeiten ≠ 0 in mvhd/tkhd/mdhd.
"""

from __future__ import annotations

import struct
from pathlib import Path

T = 3_000_000_000  # Sekunden seit 1904 (≈ 2000)
MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
AUDIO = [bytes([0x21, i]) + b"AAC-Daten " * (3 + i) for i in range(6)]
CHAPTERS = [struct.pack(">H", len(t)) + t for t in (b"RMCANARY Kapitel 1", b"Kapitel 2 Mustermann")]
JUNK = b"RMCANARY versteckt im mdat " * 2
PICTURES = [b"\xff\xd8\xff\xe1RMCANARY Exif Kapitelbild %d Mustermann\xff\xd9" % i for i in range(2)]
# Aufbau des mdat: Ton-Chunks (je 2 Samples), Kapitel-Samples, versteckte Bytes
LAYOUT = [("a", (0, 1)), ("c", 0), ("j", None), ("a", (2, 3)), ("c", 1), ("a", (4, 5))]


def box(typ: bytes, *parts: bytes) -> bytes:
    payload = b"".join(parts)
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def full(typ: bytes, version: int, flags: int, *parts: bytes) -> bytes:
    return box(typ, bytes([version]) + flags.to_bytes(3, "big"), *parts)


def _data(text: bytes, kind: int = 1) -> bytes:
    return box(b"data", struct.pack(">II", kind, 0), text)


def esds() -> bytes:
    dsi = bytes([0x05, 0x02, 0x12, 0x10])  # AAC LC, 44,1 kHz, Stereo
    dcd = bytes([0x04, 13 + len(dsi), 0x40, 0x15]) + bytes(3) + struct.pack(">II", 128000, 128000) + dsi
    es = struct.pack(">HB", 1, 0) + dcd + bytes([0x06, 0x01, 0x02])
    return full(b"esds", 0, 0, bytes([0x03, len(es)]) + es)


def _stbl(entry: bytes, sizes: list[int], per_chunk: int, offsets: list[int], delta: int, wide: bool) -> bytes:
    return box(b"stbl",
               full(b"stsd", 0, 0, struct.pack(">I", 1), entry),
               full(b"stts", 0, 0, struct.pack(">III", 1, len(sizes), delta)),
               full(b"stsc", 0, 0, struct.pack(">IIII", 1, 1, per_chunk, 1)),
               full(b"stsz", 0, 0, struct.pack(f">II{len(sizes)}I", 0, len(sizes), *sizes)),
               full(b"co64", 0, 0, struct.pack(f">I{len(offsets)}Q", len(offsets), *offsets)) if wide else
               full(b"stco", 0, 0, struct.pack(f">I{len(offsets)}I", len(offsets), *offsets)))


def _tkhd(tid: int, dur: int, v1: bool, volume: int) -> bytes:
    times = struct.pack(">QQIIQ", T, T + 1, tid, 0, dur) if v1 else struct.pack(">IIIII", T, T + 1, tid, 0, dur)
    return full(b"tkhd", 1 if v1 else 0, 3, times, bytes(8), struct.pack(">hhhH", 0, 0, volume, 0), MATRIX,
                struct.pack(">II", 0, 0))


def _trak(tid: int, handler: bytes, name: bytes, media_hdr: bytes, stbl: bytes, v1: bool, extra: bytes = b"") -> bytes:
    dinf = box(b"dinf", full(b"dref", 0, 0, struct.pack(">I", 1), full(b"url ", 0, 1)))
    return box(b"trak",
               _tkhd(tid, 3000, v1, 0x100 if handler == b"soun" else 0),
               extra,
               box(b"mdia",
                   full(b"mdhd", 0, 0, struct.pack(">IIIIHH", T, T + 2, 44100, 6 * 1024, 0x55C4, 0)),
                   full(b"hdlr", 0, 0, bytes(4), handler, bytes(12), name + b"\0"),
                   box(b"minf", media_hdr, dinf, stbl)),
               box(b"udta", box(b"name", b"RMCANARY Spur")))


def _moov(a_off: list[int], c_off: list[int], *, v1: bool, wide: bool, p_off: list[int] | None = None,
          alac: bool = False) -> bytes:
    mp4a = box(b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHHI", 2, 16, 0, 0, 44100 << 16),
               esds())
    if alac:  # Apple Lossless: Sample-Eintrag „alac“ mit Dekoder-Einstellungen
        mp4a = box(b"alac", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHHI", 2, 16, 0, 0, 44100 << 16),
                   full(b"alac", 0, 0, struct.pack(">IBBBBBBHIII", 4096, 0, 16, 40, 10, 14, 2, 255, 0, 0, 44100)))
    tx3g = box(b"tx3g", bytes(6), struct.pack(">H", 1), struct.pack(">I", 0), b"\x01\xff", bytes(4), bytes(8),
               struct.pack(">HHHBBI", 0, 0, 1, 0, 18, 0xFFFFFFFF), box(b"ftab", struct.pack(">HHB", 1, 1, 5), b"Serif"))
    audio = _trak(1, b"soun", b"Core Media Audio RMCANARY", full(b"smhd", 0, 0, bytes(4)),
                  _stbl(mp4a, [len(x) for x in AUDIO], 2, a_off, 1024, wide), v1,
                  box(b"tref", box(b"chap", struct.pack(">II", 2, 3) if p_off else struct.pack(">I", 2))))
    text = _trak(2, b"text", b"Kapitel", full(b"nmhd", 0, 0),
                 _stbl(tx3g, [len(x) for x in CHAPTERS], 1, c_off, 3072, wide), v1)
    loc = b"+47.1372+019.5756/"
    ilst = box(b"ilst", box(b"\xa9nam", _data(b"RMCANARY Titel")), box(b"\xa9ART", _data(b"Max Mustermann")),
               box(b"\xa9too", _data(b"Lavf61.1.100")),
               box(b"covr", _data(b"\xff\xd8\xff\xe0RMCANARY-Cover\xff\xd9", 13)))
    udta = box(b"udta", box(b"\xa9xyz", struct.pack(">HH", len(loc), 0x15C7), loc),
               full(b"meta", 0, 0, full(b"hdlr", 0, 0, bytes(4), b"mdir", b"appl", bytes(8), b"\0"), ilst))
    mvhd = full(b"mvhd", 0, 0, struct.pack(">IIII", T, T + 5, 1000, 3000), struct.pack(">IH", 0x10000, 0x100),
                bytes(10), MATRIX, bytes(24), struct.pack(">I", 3))
    pics = b""
    if p_off:  # Kapitelbilder wie in Hörbüchern: Videospur mit JPEGs, nur als Kapitel-Ziel
        jpeg = box(b"jpeg", bytes(6), struct.pack(">H", 1), bytes(16), struct.pack(">HH", 64, 64),
                   struct.pack(">II", 0x480000, 0x480000), bytes(4), struct.pack(">H", 1), bytes(32),
                   struct.pack(">Hh", 0x18, -1))
        pics = _trak(3, b"vide", b"Kapitelbilder", full(b"vmhd", 0, 1, bytes(8)),
                     _stbl(jpeg, [len(x) for x in PICTURES], 1, p_off, 3072, wide), v1)
    return box(b"moov", mvhd, audio, text, pics, udta)


def m4a(path: Path, *, moov_first: bool = False, v1: bool = False, wide: bool = False, pictures: bool = False,
        alac: bool = False) -> Path:
    """pictures: Hörbuch mit Kapitelbildern (Videospur als Kapitel-Ziel); alac: Apple Lossless statt AAC."""
    payload = b""
    a_rel: list[int] = []
    c_rel: list[int] = []
    p_rel: list[int] = []
    for kind, which in LAYOUT + ([("p", 0), ("p", 1)] if pictures else []):
        if kind == "p":
            p_rel.append(len(payload))
            payload += PICTURES[which]
            continue
        if kind == "a":
            a_rel.append(len(payload))
            payload += b"".join(AUDIO[i] for i in which)
        elif kind == "c":
            c_rel.append(len(payload))
            payload += CHAPTERS[which]
        else:
            payload += JUNK
    mdat = box(b"mdat", payload)
    head = box(b"ftyp", b"M4A ", struct.pack(">I", 0x200), b"M4A isommp42") + box(b"free", b"RMCANARY frei")

    def moov(base: int) -> bytes:
        return _moov([base + r for r in a_rel], [base + r for r in c_rel], v1=v1, wide=wide,
                     p_off=[base + r for r in p_rel] or None, alac=alac)

    xmp = box(b"uuid", bytes.fromhex("BE7ACFCB97A942E89C71999491E3AFAC"), b"<x:xmpmeta>RMCANARY</x:xmpmeta>")
    tail = b"RMCANARY angehaengt"
    if moov_first:
        base = len(head) + len(moov(0)) + 8
        data = head + moov(base) + mdat + xmp + tail
    else:
        base = len(head) + 8
        data = head + mdat + moov(base) + xmp + tail
    path.write_bytes(data)
    return path
