"""PNG aus erlaubten Chunks neu zusammensetzen (Grundsatz 2).

Bleiben: alles, was das Bild selbst beschreibt (Pixel, Palette, Transparenz, Farbraum, Pixeldichte, Animation),
dazu das von ExifTool geschriebene Rest-EXIF (nur Orientation). Weg: Texte (tEXt/zTXt/iTXt), Änderungszeit (tIME),
unbekannte Zusatz-Chunks und alles nach IEND. Farbangaben, die ExifTool mit ``-all=`` löscht (``gAMA``, ``sRGB``),
setzt ``restore_color`` aus dem Original wieder ein (TB1b; ohne sie sähen Farben in Browsern anders aus). Unbekannte **kritische** Chunks (z. B. Apples CgBI) → Fehler, weil
sich nicht sagen lässt, ob das Bild ohne sie noch stimmt.
"""

from __future__ import annotations

import struct
import zlib

SIG = b"\x89PNG\r\n\x1a\n"

_CRITICAL = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}
_KEEP = _CRITICAL | {
    b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT", b"sRGB", b"cICP", b"mDCV", b"mDCv", b"cLLI", b"cLLi",
    b"bKGD", b"hIST", b"pHYs", b"sPLT", b"acTL", b"fcTL", b"fdAT", b"eXIf",
}
_LABELS = {b"tEXt": "Text", b"zTXt": "Text (komprimiert)", b"iTXt": "Text (international)",
           b"tIME": "Änderungszeit", b"eXIf": "EXIF", b"iCCP": "ICC-Farbprofil"}


class PngError(ValueError):
    pass


def scan(data: bytes) -> tuple[list[tuple[bytes, int, int]], int]:
    """[(Typ, Start, Ende)] aller Chunks bis IEND und der Offset direkt nach IEND."""
    if not data.startswith(SIG):
        raise PngError("keine PNG-Signatur")
    chunks: list[tuple[bytes, int, int]] = []
    pos, n = 8, len(data)
    while True:
        if pos + 12 > n:
            raise PngError("IEND fehlt (Datei abgeschnitten?)")
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if not ctype.isalpha() or end > n:
            raise PngError(f"beschädigter Chunk bei Offset {pos}")
        if zlib.crc32(data[pos + 4:end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            raise PngError(f"Prüfsumme von {ctype.decode('latin-1')} falsch (Datei beschädigt)")
        chunks.append((ctype, pos, end))
        pos = end
        if ctype == b"IEND":
            return chunks, pos


def _label(ctype: bytes, data: bytes, start: int, end: int) -> str:
    name = ctype.decode("latin-1")
    if ctype in (b"tEXt", b"zTXt", b"iTXt"):
        key = data[start + 8:min(end - 4, start + 88)].partition(b"\x00")[0].decode("latin-1", "replace")
        return f"{_LABELS[ctype]} „{key}“ ({name})"
    return f"{_LABELS[ctype]} ({name})" if ctype in _LABELS else name


def _chunk(ctype: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + ctype + body + struct.pack(">I", zlib.crc32(ctype + body))


def _neutral_name(ctype: bytes, chunk: bytes) -> bytes:
    """Farbprofil (iCCP) und Palettenvorschlag (sPLT) beginnen mit einem frei wählbaren Namen → neutral."""
    name, sep, rest = chunk[8:-4].partition(b"\0")
    want = b"ICC Profile" if ctype == b"iCCP" else b"Palette"
    return chunk if name == want or not sep else _chunk(ctype, want + b"\0" + rest)


def _idat_tail(data: bytes, chunks: list[tuple[bytes, int, int]]) -> int | None:
    """Bytes hinter dem Ende der komprimierten Bilddaten (liest kein Programm). None: Bilddaten beschädigt, ihr Ende
    ist nicht zu finden."""
    z = zlib.decompressobj()
    tail = 0
    for ctype, start, end in chunks:
        if ctype != b"IDAT":
            continue
        buf = data[start + 8:end - 4]
        if z.eof:
            tail += len(buf)
            continue
        try:
            while buf and not z.eof:
                z.decompress(buf, 1 << 20)
                buf = z.unconsumed_tail
        except zlib.error:
            return None  # nicht anfassen; der Bild-Handler meldet es
        tail += len(z.unused_data)
    return tail


def broken_pixels(data: bytes) -> bool:
    """Bilddaten beschädigt? Dann ist ungeprüft, ob dahinter noch etwas steht."""
    return _idat_tail(data, scan(data)[0]) is None


def rebuild(data: bytes) -> tuple[bytes, list[str]]:
    """(neues PNG, Bezeichnungen der weggelassenen Teile)."""
    chunks, end = scan(data)
    out = bytearray(SIG)
    dropped: list[str] = []
    tail = _idat_tail(data, chunks) or 0
    left = sum(e - s - 12 for c, s, e in chunks if c == b"IDAT") - tail
    if tail:
        dropped.append(f"Daten hinter den Bilddaten ({tail} Bytes)")
    for ctype, start, cend in chunks:
        if ctype == b"IDAT" and tail:
            body = data[start + 8:cend - 4][:left]
            left -= len(body)
            out += _chunk(b"IDAT", body) if body else b""
        elif ctype in (b"iCCP", b"sPLT"):
            out += _neutral_name(ctype, data[start:cend])
        elif ctype in _KEEP:
            out += data[start:cend]
        elif ctype[0:1].isupper():
            raise PngError(f"unbekannter kritischer Chunk {ctype.decode('latin-1')} – nicht sicher bereinigbar")
        else:
            dropped.append(_label(ctype, data, start, cend))
    if end < len(data):
        dropped.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return bytes(out), dropped


def describe(data: bytes) -> list[str]:
    """Bezeichnungen aller Metadaten-Chunks (für den Vorher/Nachher-Vergleich im Bericht)."""
    try:
        chunks, end = scan(data)
    except PngError:
        return []
    labels = [_label(c, data, s, e) for c, s, e in chunks if c not in _CRITICAL and c not in (
        b"tRNS", b"pHYs", b"gAMA", b"cHRM", b"sRGB", b"sBIT", b"bKGD", b"acTL", b"fcTL", b"fdAT")]
    if end < len(data):
        labels.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return labels


def end(data: bytes) -> int:
    """Offset direkt nach dem regulären Dateiende (alles danach ist angehängt)."""
    return scan(data)[1]


COLOR = (b"gAMA", b"cHRM", b"sRGB", b"sBIT", b"cICP", b"mDCV", b"mDCv", b"cLLI", b"cLLi")


def restore_color(src: bytes, out: bytes) -> bytes:
    """Farbangaben-Chunks aus ``src``, die in ``out`` fehlen, hinter IHDR von ``out`` einsetzen."""
    have = {c for c, _, _ in scan(out)[0]}
    extra = b"".join(src[s:e] for c, s, e in scan(src)[0] if c in COLOR and c not in have)
    if not extra:
        return out
    ihdr_end = scan(out)[0][0][2]
    return out[:ihdr_end] + extra + out[ihdr_end:]
