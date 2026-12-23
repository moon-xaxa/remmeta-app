"""WebP (RIFF) aus erlaubten Chunks neu zusammensetzen (Grundsatz 2).

Bleiben: Bilddaten (``VP8 ``, ``VP8L``, ``ALPH``), Animation (``ANIM``, ``ANMF``), erweiterter Kopf (``VP8X``),
Farbprofil (``ICCP``) und das von ExifTool geschriebene Rest-EXIF (nur Orientation). Weg: ``XMP `` und unbekannte
Chunks sowie alles nach dem RIFF-Ende. Die Merker im ``VP8X``-Kopf werden an die übrigen Chunks angepasst.
"""

from __future__ import annotations

import struct

_KEEP = {b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP", b"EXIF"}
_LABELS = {b"EXIF": "EXIF", b"XMP ": "XMP", b"ICCP": "ICC-Farbprofil"}
_F_ICC, _F_EXIF, _F_XMP = 0x20, 0x08, 0x04


class WebpError(ValueError):
    pass


def scan(data: bytes) -> tuple[list[tuple[bytes, int, int]], int]:
    """[(Typ, Start, Ende inkl. Füllbyte)] aller Chunks und das RIFF-Ende."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise WebpError("keine WebP-Datei")
    riff_end = 8 + struct.unpack_from("<I", data, 4)[0]
    if riff_end > len(data):
        raise WebpError("Datei abgeschnitten")
    chunks: list[tuple[bytes, int, int]] = []
    pos = 12
    while pos + 8 <= riff_end:
        fourcc = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        end = pos + 8 + size + (size & 1)
        if end > riff_end + (size & 1):
            raise WebpError(f"beschädigter Chunk bei Offset {pos}")
        chunks.append((fourcc, pos, min(end, riff_end)))
        pos = end
    if not any(c in (b"VP8 ", b"VP8L", b"ANMF") for c, _, _ in chunks):
        raise WebpError("keine Bilddaten gefunden")
    return chunks, riff_end


def _label(fourcc: bytes) -> str:
    name = fourcc.decode("latin-1").strip()
    return f"{_LABELS[fourcc]} ({name})" if fourcc in _LABELS and _LABELS[fourcc] != name else name


def assemble(parts: list[tuple[bytes, bytes]]) -> bytes:
    """Chunks [(Typ, vollständiger Chunk)] zu einer WebP-Datei; ``VP8X``-Merker passend setzen."""
    kinds = {c for c, _ in parts}
    out = bytearray()
    for fourcc, chunk in parts:
        if fourcc == b"VP8X":
            flags = chunk[8] & ~(_F_ICC | _F_EXIF | _F_XMP)
            flags |= (_F_ICC if b"ICCP" in kinds else 0) | (_F_EXIF if b"EXIF" in kinds else 0)
            chunk = chunk[:8] + bytes((flags,)) + chunk[9:]
        out += chunk
    return b"RIFF" + struct.pack("<I", 4 + len(out)) + b"WEBP" + bytes(out)


def _frame(chunk: bytes) -> tuple[bytes, list[str]]:
    """Einzelbild (ANMF): Kopf (16 Bytes) und nur Bilddaten; fremde Chunks darin fallen weg."""
    body = chunk[8:8 + struct.unpack_from("<I", chunk, 4)[0]]
    out, dropped, pos = bytearray(body[:16]), [], 16
    while pos + 8 <= len(body):
        fourcc = body[pos:pos + 4]
        size = struct.unpack_from("<I", body, pos + 4)[0]
        end = min(pos + 8 + size + (size & 1), len(body))
        if fourcc in (b"ALPH", b"VP8 ", b"VP8L"):
            out += body[pos:end]
        else:
            dropped.append(f"{_label(fourcc)} (im Einzelbild)")
        pos = end
    if pos < len(body) and any(body[pos:]):
        dropped.append(f"Daten hinter einem Einzelbild ({len(body) - pos} Bytes)")
    if not dropped:
        return chunk, []
    return b"ANMF" + struct.pack("<I", len(out)) + bytes(out), dropped


def rebuild(data: bytes) -> tuple[bytes, list[str]]:
    """(neues WebP, Bezeichnungen der weggelassenen Teile)."""
    chunks, end = scan(data)
    parts: list[tuple[bytes, bytes]] = []
    dropped: list[str] = []
    for fourcc, start, cend in chunks:
        if fourcc in _KEEP:
            chunk = data[start:cend]
            if fourcc == b"ANMF":
                chunk, inner = _frame(chunk)
                dropped += inner
            parts.append((fourcc, chunk + b"\0" * (len(chunk) & 1)))
        else:
            dropped.append(_label(fourcc))
    if end < len(data):
        dropped.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return assemble(parts), dropped


def describe(data: bytes) -> list[str]:
    try:
        chunks, end = scan(data)
    except WebpError:
        return []
    labels = [_label(c) for c, _, _ in chunks if c not in (b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF")]
    if end < len(data):
        labels.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return labels


def end(data: bytes) -> int:
    """Offset direkt nach dem regulären Dateiende (alles danach ist angehängt)."""
    return scan(data)[1]
