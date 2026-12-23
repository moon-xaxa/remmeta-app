"""JPEG aus erlaubten Segmenten neu zusammensetzen (Grundsatz 2: neu aufbauen statt Felder löschen).

Übernommen wird nur, was zum Dekodieren nötig ist (Tabellen, Bildkopf, Scans), dazu JFIF, das von ExifTool
geschriebene Rest-EXIF (nur Orientation), das ICC-Profil und das Adobe-Segment (Farbumrechnung bei CMYK).
Alles andere (XMP, IPTC, MPF, Kommentare, unbekannte APP-Segmente) und alles nach dem Bildende fällt weg.
Für JPEGs in PDFs: ``bare``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from ..inspect.formats import _jpeg_segment

# APPn-Segmente, die bleiben dürfen: (Marker, Kennung am Anfang der Nutzdaten)
_KEEP_APP = ((0xE0, b"JFIF\x00"), (0xE1, b"Exif\x00\x00"), (0xE2, b"ICC_PROFILE\x00"), (0xEE, b"Adobe"))


# Alle übrigen Marker, die zum Bild gehören: Bildkopf (SOF), Tabellen (DHT, DAC, DQT, DRI), Scans (SOS)
_KEEP_MARKERS = (set(range(0xC0, 0xD0)) - {0xC8}) | {0xDA, 0xDB, 0xDD}
_ADOBE_LEN = 14  # Länge des Adobe-Segments laut Norm (Kennung, Version, zwei Merker, Farbumrechnung)


class JpegError(ValueError):
    pass


@dataclass(frozen=True)
class Segment:
    marker: int
    start: int  # Offset des 0xFF
    end: int  # Offset direkt danach (bei SOS inkl. der folgenden Bilddaten)

    def label(self, data: bytes) -> str:
        name, info = _jpeg_segment(self.marker, data[self.start + 4:self.start + 68])
        return f"{info} ({name})" if info else name


def scan(data: bytes) -> tuple[list[Segment], int]:
    """Alle Segmente bis EOI und der Offset direkt nach EOI. Wirft ``JpegError`` bei kaputter Struktur."""
    if not data.startswith(b"\xff\xd8"):
        raise JpegError("keine JPEG-Signatur")
    segs: list[Segment] = []
    pos, n = 2, len(data)
    while True:
        if pos >= n or data[pos] != 0xFF:
            raise JpegError(f"unerwartete Daten bei Offset {pos} (Datei beschädigt oder abgeschnitten)")
        while pos < n and data[pos] == 0xFF:  # Füllbytes
            pos += 1
        if pos >= n:
            raise JpegError("Bildende (EOI) fehlt")
        marker, start = data[pos], pos - 1
        pos += 1
        if marker == 0xD9:
            return segs, pos
        if 0xD0 <= marker <= 0xD7 or marker in (0x01, 0xD8):
            raise JpegError(f"Marker 0x{marker:02X} an unerwarteter Stelle")
        if pos + 2 > n:
            raise JpegError("Segment abgeschnitten")
        end = pos + struct.unpack_from(">H", data, pos)[0]
        if end > n or end < pos + 2:
            raise JpegError("Segment abgeschnitten")
        if marker == 0xDA:  # Bilddaten bis zum nächsten echten Marker
            while True:
                end = data.find(b"\xff", end)
                if end < 0 or end + 1 >= n:
                    raise JpegError("Bildende (EOI) fehlt")
                nxt = data[end + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    end += 2
                elif nxt == 0xFF:
                    end += 1
                else:
                    break
        segs.append(Segment(marker, start, end))
        pos = end


def is_bare(data: bytes) -> bool:
    """Nur Bilddaten: keine APP-Segmente außer JFIF und Adobe, kein Kommentar, nach dem Bildende höchstens Nullen.
    Für eingebettete Vorschaubilder (TB1d: Sony-HEIF), die die Nachkontrolle sonst als ungeprüft meldet."""
    try:
        segs, end = scan(data)
    except JpegError:
        return False
    for seg in segs:
        m = seg.marker
        if m == 0xFE:
            return False
        if 0xE0 <= m <= 0xEF:
            body = data[seg.start + 4:seg.start + 16]
            if not ((m == 0xE0 and body.startswith(b"JFIF\x00")) or (m == 0xEE and body.startswith(b"Adobe"))):
                return False
    return not data[end:].strip(b"\0")


def _keep(seg: Segment, data: bytes) -> bool:
    m = seg.marker
    if 0xE0 <= m <= 0xEF:
        body = data[seg.start + 4:seg.start + 16]
        return any(m == km and body.startswith(ident) for km, ident in _KEEP_APP)
    # Positivliste: Kommentare und reservierte Marker (JPGn, RES …) können beliebige Daten enthalten
    return m in _KEEP_MARKERS or (m == 0xDC and seg.end - seg.start == 6)  # DNL (Zeilenzahl)


def rebuild(data: bytes) -> tuple[bytes, list[str]]:
    """(neues JPEG, Bezeichnungen der weggelassenen Teile)."""
    segs, end = scan(data)
    out = bytearray(b"\xff\xd8")
    dropped: list[str] = []
    for seg in segs:
        if seg.marker == 0xE0 and _keep(seg, data) and seg.end - seg.start >= 18:
            # JFIF neu: Version, Einheit, Dichte; ein darin enthaltenes Vorschaubild (Pixel) fällt weg
            fixed = data[seg.start + 9:seg.start + 16]
            out += b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + fixed + b"\x00\x00"
            if data[seg.start + 16:seg.start + 18] != b"\x00\x00":
                dropped.append("Vorschaubild im JFIF-Kopf (APP0)")
        elif seg.marker == 0xEE and _keep(seg, data):
            body = data[seg.start + 4:seg.end]
            if len(body) >= _ADOBE_LEN - 2:  # nur die Angaben der Norm, nichts dahinter
                out += b"\xff\xee" + struct.pack(">H", _ADOBE_LEN) + body[:_ADOBE_LEN - 2]
            if len(body) != _ADOBE_LEN - 2:
                dropped.append(seg.label(data))
        elif _keep(seg, data):
            out += data[seg.start:seg.end]
        else:
            dropped.append(seg.label(data))
    out += b"\xff\xd9"
    if end < len(data):
        dropped.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return bytes(out), dropped


def bare(data: bytes) -> bytes:
    """JPEG ohne jede Metadaten-Angabe, für Bilder in PDFs: Farbraum und Ausrichtung stehen dort im PDF selbst, deshalb
    fallen auch EXIF-Rest und ICC-Profil weg. JFIF und Adobe (Farbumrechnung bei CMYK) bleiben."""
    data = rebuild(data)[0]
    segs, _ = scan(data)
    out = b"\xff\xd8" + b"".join(data[s.start:s.end] for s in segs if s.marker not in (0xE1, 0xE2))
    return out + b"\xff\xd9"


def _trailer_label(data: bytes, segs: list[Segment], end: int) -> str:
    """Handy-JPEGs (MPF) haben nach dem Hauptbild weitere Bilder: HDR-Gain-Map, Tiefenkarte, Vorschau."""
    trailer = data[end:]
    i = trailer.find(b"ftyp")
    if (i >= 4 and trailer[i + 4:i + 8].isalnum()) or b"MotionPhoto_Data" in trailer:
        return (f"Bewegtbild (Motion Photo: eingebettetes Video, kann Ort und Gerät enthalten) und weitere Daten nach "
                f"dem Bildende ({len(trailer)} Bytes)")
    mpf = any(s.marker == 0xE2 and data[s.start + 4:s.start + 8] == b"MPF\0" for s in segs)
    if mpf and b"\xff\xd8\xff" in data[end:end + 64]:
        return (f"Weitere Bilder nach dem Hauptbild ({len(data) - end} Bytes; bei Handyfotos z. B. HDR-Gain-Map oder "
                "Tiefenkarte – die HDR-Wirkung geht verloren, das Bild bleibt)")
    return f"Daten nach dem Bildende ({len(data) - end} Bytes)"


def describe(data: bytes) -> list[str]:
    """Bezeichnungen aller Metadaten-Teile (für den Vorher/Nachher-Vergleich im Bericht)."""
    try:
        segs, end = scan(data)
    except JpegError:
        return []
    labels = [s.label(data) for s in segs if 0xE0 <= s.marker <= 0xEF or s.marker == 0xFE]
    if end < len(data):
        labels.append(_trailer_label(data, segs, end))
    return labels


def end(data: bytes) -> int:
    """Offset direkt nach dem regulären Dateiende (alles danach ist angehängt)."""
    return scan(data)[1]
