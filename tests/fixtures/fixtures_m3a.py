"""Audio-Testdateien für M3a, in reinem Python gebaut (ffmpeg ist durch Smart App Control gesperrt).

Nur ausgedachte Daten (Canary-Werte). Die Tondaten sind Stille bzw. Platzhalter-Pakete: Es geht um den Aufbau der
Datei, nicht um den Klang.
"""

from __future__ import annotations

import struct
from pathlib import Path

from conftest import CANARY
from fixtures_v3 import id3v23

from remmeta.handlers import flacblocks, oggpages

JPEG_CANARY = (b"\xff\xd8\xff\xe1\x00\x1eExif\x00\x00RMCANARY_COVER_EXIF_GPS_47.1234" + b"\xff\xd9")
APPENDED = b"PK\x03\x04RMCANARY_APPENDED versteckt.txt max.mustermann@example.com"


def _id3_frame(fid: str, data: bytes) -> bytes:
    return fid.encode() + struct.pack(">IH", len(data), 0) + data


def id3_canary() -> bytes:
    return id3v23([
        _id3_frame("TIT2", b"\x00RMCANARY Titel"),
        _id3_frame("TPE1", b"\x00" + CANARY.encode()),
        _id3_frame("COMM", b"\x00deu\x00RMCANARY_KOMMENTAR"),
        _id3_frame("PRIV", b"www.amazon.com\x00RMCANARY_KUNDE_42"),
        _id3_frame("TXXX", b"\x00Ort\x00RMCANARY GPS 47.1234 19.5678"),
        _id3_frame("APIC", b"\x00image/jpeg\x00\x03Cover\x00" + JPEG_CANARY),
    ])


def id3v1_canary() -> bytes:
    return (b"TAG" + b"RMCANARY v1 Titel".ljust(30, b"\0") + b"RM Interpret".ljust(30, b"\0") +
            b"RM Album".ljust(30, b"\0") + b"2024" + b"RMCANARY_V1KOMM".ljust(28, b"\0") + b"\x00\x03\x0c")


def ape_canary() -> bytes:
    item = b"RMCANARY Max Mustermann"
    items = struct.pack("<II", len(item), 0) + b"Artist\x00" + item
    size = len(items) + 32
    head = b"APETAGEX" + struct.pack("<IIII", 2000, size, 1, 0xA0000000) + b"\0" * 8
    foot = b"APETAGEX" + struct.pack("<IIII", 2000, size, 1, 0x80000000) + b"\0" * 8
    return head + items + foot


def mp3_frames(n: int = 20) -> bytes:
    """MPEG-1 Layer III, 128 kbit/s, 44,1 kHz, Stille (Seiteninformation 0) – je 417 Bytes."""
    return (b"\xff\xfb\x90\x64" + b"\0" * 413) * n


def mp3(path: Path) -> Path:
    path.write_bytes(id3_canary() + b"\0" * 64 + mp3_frames() + APPENDED + ape_canary() + id3v1_canary())
    return path


def adts_frames(n: int = 20) -> bytes:
    """AAC-LC, 44,1 kHz, stereo, je 32 Bytes (Inhalt: Platzhalter)."""
    size = 32
    head = bytes([0xFF, 0xF1, (1 << 6) | (4 << 2), (2 << 6) | (size >> 11), (size >> 3) & 0xFF,
                  ((size & 7) << 5) | 0x1F, 0xFC])
    return (head + b"\x21\x10\x05" + b"\0" * (size - 10)) * n


def aac(path: Path) -> Path:
    """ID3v2 vor dem AAC-Strom (so schreiben es manche Programme); wird beim Erkennen für MP3 gehalten."""
    path.write_bytes(id3_canary() + adts_frames() + APPENDED + id3v1_canary())
    return path


def _crc16(data: bytes) -> int:
    c = 0
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ flacblocks._CRC16[(c >> 8) ^ b]
    return c


def flac_frame(num: int, bs: int | None = None) -> bytes:
    """Frame mit fester Blockgröße 4096 (bzw. ``bs`` explizit), mono, 16 Bit, konstanter Wert 0."""
    head = bytes([0xFF, 0xF8, (0xC if bs is None else 0x7) << 4 | 0x9, 0x08, num])
    if bs is not None:
        head += struct.pack(">H", bs - 1)
    head += bytes([flacblocks._crc8(head)])
    body = head + b"\x00\x00\x00"
    return body + struct.pack(">H", _crc16(body))


def _block(btype: int, data: bytes, last: bool = False) -> bytes:
    return bytes([btype | (0x80 if last else 0)]) + len(data).to_bytes(3, "big") + data


def flac(path: Path, *, appended: bool = True) -> Path:
    total = 3 * 4096 + 1000
    info = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + \
        ((44100 << 44) | (0 << 41) | (15 << 36) | total).to_bytes(8, "big") + b"\0" * 16
    vendor = b"reference libFLAC 1.4.3 RMCANARY_ENCODER"
    comments = [b"ARTIST=" + CANARY.encode(), b"COMMENT=RMCANARY_KOMMENTAR aufgenommen in Musterstadt"]
    vc = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(comments)) + \
        b"".join(struct.pack("<I", len(c)) + c for c in comments)
    pic = struct.pack(">II", 3, 10) + b"image/jpeg" + struct.pack(">I", 5) + b"Cover" + \
        struct.pack(">IIIII", 1, 1, 24, 0, len(JPEG_CANARY)) + JPEG_CANARY
    seek = struct.pack(">QQH", 0, 0, 4096)
    blocks = (_block(0, info) + _block(4, vc) + _block(3, seek) + _block(6, pic) +
              _block(2, b"RMAPRMCANARY_APP_DATA") + _block(1, b"RMCANARY_ALTE_DATEN_IM_PADDING", last=True))
    frames = b"".join(flac_frame(i) for i in range(3)) + flac_frame(3, bs=1000)
    path.write_bytes(id3_canary() + b"fLaC" + blocks + frames + (APPENDED if appended else b"") + id3v1_canary())
    return path


def _riff(cid: bytes, data: bytes) -> bytes:
    return cid + struct.pack("<I", len(data)) + data + (b"\0" if len(data) & 1 else b"")


def wav(path: Path) -> Path:
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    info = b"INFO" + b"".join(_riff(cid, text.encode() + b"\0") for cid, text in (
        (b"IART", CANARY), (b"ICMT", "RMCANARY_KOMMENTAR"), (b"ISFT", "RMCANARY_Recorder")))
    bext = ("RMCANARY Beschreibung".ljust(256, "\0") + "RMCANARY_ORIGINATOR".ljust(32, "\0") +
            "RMCANARY_SERIAL_12345".ljust(32, "\0") + "2024-01-02" + "03:04:05").encode() + b"\0" * 260
    body = (b"WAVE" + _riff(b"fmt ", fmt) + _riff(b"bext", bext) + _riff(b"JUNK", b"RMCANARY_JUNK_ALT") +
            _riff(b"data", b"\x01\x00" * 800) + _riff(b"LIST", info) +
            _riff(b"iXML", b"<BWFXML><NOTE>RMCANARY_IXML</NOTE></BWFXML>") +
            _riff(b"_PMX", b"<x:xmpmeta>RMCANARY_XMP</x:xmpmeta>"))
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body + APPENDED)
    return path


def _ogg_page(packets: list[bytes], serial: int, seq: int, granule: int, flags: int = 0) -> bytes:
    lacing = b""
    for p in packets:
        lacing += b"\xff" * (len(p) // 255) + bytes([len(p) % 255])
    page = bytearray(struct.pack("<4sBBqIII", b"OggS", 0, flags, granule, serial, seq, 0) + bytes([len(lacing)]) +
                     lacing + b"".join(packets))
    struct.pack_into("<I", page, 22, oggpages.crc(bytes(page)))
    return bytes(page)


def _comment_body(vendor: bytes, comments: list[bytes]) -> bytes:
    return struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(comments)) + \
        b"".join(struct.pack("<I", len(c)) + c for c in comments)


def _comments() -> list[bytes]:
    import base64

    pic = struct.pack(">II", 3, 10) + b"image/jpeg" + struct.pack(">I", 0) + struct.pack(">IIIII", 1, 1, 24, 0, 0)
    big = pic[:-4] + struct.pack(">I", 70000) + JPEG_CANARY + b"\0" * (70000 - len(JPEG_CANARY))
    return [b"ARTIST=" + CANARY.encode(), b"LOCATION=RMCANARY 47.1234 19.5678",
            b"METADATA_BLOCK_PICTURE=" + base64.b64encode(big)]  # > 64 KB: Kommentar über mehrere Seiten


def _paged(packet: bytes, serial: int, seq: int) -> tuple[list[bytes], int]:
    """Ein großes Paket über mehrere Seiten (je höchstens 255 Segmente)."""
    pages, pos, cont = [], 0, False
    while pos < len(packet):
        chunk = packet[pos:pos + 255 * 255]
        last = pos + len(chunk) >= len(packet)
        segs = len(chunk) // 255 + (1 if last else 0)
        lacing = b"\xff" * (len(chunk) // 255) + (bytes([len(chunk) % 255]) if last else b"")
        page = bytearray(struct.pack("<4sBBqIII", b"OggS", 0, 1 if cont else 0, 0 if last else -1, serial, seq, 0) +
                         bytes([segs]) + lacing + chunk)
        struct.pack_into("<I", page, 22, oggpages.crc(bytes(page)))
        pages.append(bytes(page))
        pos += len(chunk)
        seq += 1
        cont = True
    return pages, seq


def opus(path: Path) -> Path:
    serial = 0x1234
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 2, 312, 48000, 0, 0)
    tags = b"OpusTags" + _comment_body(b"libopus 1.4 RMCANARY_ENCODER", _comments())
    out = _ogg_page([head], serial, 0, 0, flags=2)
    pages, seq = _paged(tags, serial, 1)
    out += b"".join(pages)
    for k in range(4):
        pkts = [b"\xfc" + bytes([k, i]) * 20 for i in range(10)]
        out += _ogg_page(pkts, serial, seq, (k + 1) * 9600, flags=4 if k == 3 else 0)
        seq += 1
        if k == 1:
            out += b"RMCANARY_ZWISCHEN_DEN_SEITEN"
    path.write_bytes(out + APPENDED)
    return path


def vorbis(path: Path) -> Path:
    """Zwei aneinandergehängte Ströme (chained Ogg), beide mit Kommentar."""
    out = b""
    for serial in (0x51, 0x52):
        ident = b"\x01vorbis" + struct.pack("<IBIiiiBB", 0, 1, 44100, 0, 80000, 0, 0xB8, 1)
        comment = b"\x03vorbis" + _comment_body(b"Xiph.Org libVorbis I 20200704 RMCANARY", [
            b"ARTIST=" + CANARY.encode(), b"COMMENT=RMCANARY_%d" % serial]) + b"\x01"
        setup = b"\x05vorbis" + bytes(range(256)) * 4
        out += _ogg_page([ident], serial, 0, 0, flags=2)
        out += _ogg_page([comment, setup], serial, 1, 0)
        out += _ogg_page([bytes([0x00, i]) * 30 for i in range(8)], serial, 2, 4096)
        out += _ogg_page([bytes([0x00, i]) * 30 for i in range(8)], serial, 3, 8192, flags=4)
    path.write_bytes(out)
    return path
