"""ICC-Farbprofile entschärfen (PLAN.md Abschnitt 5.1: „Prüfen, ob das ICC-Profil Text wie Gerätebeschreibung
enthält; generische Profile sind ok“).

Bildschirmfotos vom Mac enthalten das Profil des Monitors, darin u. a. dessen **Seriennummer** (``mmod``),
Kalibrierdaten (``vcgt``, ``ndin``) und den Zeitpunkt der Profil-Erzeugung – ein Gerätefingerabdruck.

- Profile, die nur Farbdaten und Beschreibung/Copyright enthalten und im Kopf kein Gerät nennen (sRGB, Display P3,
  Adobe RGB …), bleiben **unverändert**.
- Alle anderen werden neu aufgebaut: nur die Farbdaten (Primärfarben, Weißpunkt, Kurven, Umrechnungstabellen),
  Copyright, eine neutrale Beschreibung „Display“; im Kopf Gerät, Hersteller, Plattform, Datum und Profil-ID auf 0.
  Die Farbumrechnung bleibt damit exakt gleich.

Beschreibung und Copyright sind freier Text (z. B. „Erikas Monitor“ bei selbst gemessenen Profilen). Sie bleiben nur,
wenn sie ausschließlich aus bekannten Wörtern bestehen (``_WORDS``: Farbräume, Hersteller); sonst gilt das Profil nicht
als allgemein, und beide Texte werden neutral. Dasselbe gilt für Daten in Lücken und reservierten Feldern.
"""

from __future__ import annotations

import re
import struct

# Farbdaten, die die Umrechnung bestimmen
_COLOR = {b"wtpt", b"bkpt", b"rXYZ", b"gXYZ", b"bXYZ", b"rTRC", b"gTRC", b"bTRC", b"kTRC", b"chad", b"chrm",
          b"A2B0", b"A2B1", b"A2B2", b"A2B3", b"B2A0", b"B2A1", b"B2A2", b"B2A3", b"D2B0", b"D2B1", b"D2B2", b"D2B3",
          b"B2D0", b"B2D1", b"B2D2", b"B2D3", b"gamt", b"cicp", b"clro", b"clrt", b"clot", b"ncl2"}
# dürfen in einem unveränderten Profil stehen (Texte, Messbedingungen, Apples Kurven-Duplikate)
_HARMLESS = _COLOR | {b"desc", b"cprt", b"dscm", b"lumi", b"meas", b"view", b"tech", b"aarg", b"aagg", b"aabg"}
DESCRIPTION = "Display"
_TEXTS = (b"desc", b"cprt")
# Wörter, aus denen Beschreibung und Copyright allgemeiner Profile bestehen; alles andere könnte ein Name sein
_WORDS = frozenset("""
srgb scrgb esrgb urgb rgb rvb cmyk gray grey grayscale bw lab xyz yuv ycc iec61966 iec 61966 display p3 dci d50 d65 d93 adobe
adobergb wide gamut prophoto romm rimm apple colormatch cie ntsc pal secam smpte rec rec709 rec2020 bt bt709 bt2020 itu r st
2084 pq hlg hdr sdr transfer with relative perceptual black scaled linear gamma generic profile profil color colour space
custom camera built in gimp dot gain web coated uncoated swop fogra gracol japan euroscale iso newspaper sheetfed u s us v2
v4 v v1 v3 preference appearance media nomedia c2 c2ci s sg rel srg per nikon minolta canon sony fuji fujifilm samsung google
microsoft hewlett packard hp company co ltd inc llc corp corporation computer systems incorporated international consortium
icc the all rights reserved copyright c no public domain and cc by sa zero cc0 unported license licence https http
creativecommons org licenses legalcode code publicdomain electronics artifex software kodak eastman facebook meta use freely
none new monochrome primaries d of
""".split())


MAX_PROFILE = 64 * 1024 * 1024  # entpackt (Schutz vor Dekompressionsbomben); übliche Profile: unter 4 MB


class IccError(ValueError):
    pass


def _tags(icc: bytes) -> list[tuple[bytes, int, int]]:
    if len(icc) < 132 or icc[36:40] != b"acsp":
        raise IccError("kein gültiges ICC-Profil")
    n = struct.unpack_from(">I", icc, 128)[0]
    if n > 1000 or 132 + 12 * n > len(icc):
        raise IccError("ICC-Tag-Tabelle beschädigt")
    tags = [struct.unpack_from(">4sII", icc, 132 + 12 * i) for i in range(n)]
    for _sig, off, size in tags:
        if off + size > len(icc):
            raise IccError("ICC-Tag reicht über das Profilende")
    return tags


def _texts(raw: bytes) -> list[str]:
    """Texte eines Text-Tags (``text``, ``desc``, ``mluc``)."""
    kind = raw[:4]
    if kind == b"mluc" and len(raw) >= 16:
        n, size = struct.unpack_from(">II", raw, 8)
        out = []
        for i in range(min(n, (len(raw) - 16) // max(size, 12))):
            length, off = struct.unpack_from(">II", raw, 16 + i * size + 4)
            out.append(raw[off:off + length].decode("utf-16-be", "replace"))
        return out
    if kind == b"desc" and len(raw) >= 12:
        n = struct.unpack_from(">I", raw, 8)[0]
        # dahinter Unicode- und Macintosh-Fassung derselben Beschreibung
        return [raw[12:12 + n].decode("latin-1"), raw[12 + n:].replace(b"\0", b"").decode("latin-1")]
    return [raw[8:].decode("latin-1")]


def _known_text(text: str) -> bool:
    """Nur bekannte Wörter, Versionsnummern und Jahre (höchstens vier Ziffern)."""
    if not text.isprintable() and not text.replace("\0", "").replace("\n", "").replace("\r", "").isprintable():
        return False
    words = re.findall(r"[^\W_]+", text.lower())
    return all(w in _WORDS or (w.isdigit() and len(w) <= 4) for w in words)


def _known_tag(sig: bytes, raw: bytes) -> bool:
    if sig == b"dscm":  # Apples Übersetzungen der Beschreibung: viele Sprachen; ``desc`` ist gesondert geprüft
        return len(_texts(raw)) >= 10
    return all(map(_known_text, _texts(raw)))


def _hidden(icc: bytes, tags: list[tuple[bytes, int, int]]) -> bool:
    """Daten, auf die kein Tag zeigt, oder ein belegtes reserviertes Feld im Kopf."""
    if any(icc[100:128]):
        return True
    pos = 132 + 12 * len(tags)
    for _sig, off, size in sorted(tags, key=lambda x: x[1]):
        if off > pos and any(icc[pos:off]):
            return True
        pos = max(pos, off + size)
    return any(icc[pos:])


def is_generic(icc: bytes) -> bool:
    """Nur Farbdaten und bekannte Texte, kein Gerät im Kopf, keine versteckten Daten."""
    tags = _tags(icc)
    return (icc[48:56] == b"\0" * 8 and all(sig in _HARMLESS for sig, _, _ in tags) and not _hidden(icc, tags)
            and all(_known_tag(sig, icc[off:off + size]) for sig, off, size in tags if sig in (*_TEXTS, b"dscm")))


def _desc_tag(major: int, text: str) -> bytes:
    if major >= 4:  # multiLocalizedUnicodeType, ein Eintrag en-US
        u = text.encode("utf-16-be")
        return b"mluc" + b"\0" * 4 + struct.pack(">II", 1, 12) + b"enUS" + struct.pack(">II", len(u), 28) + u
    a = text.encode("ascii") + b"\0"  # textDescriptionType (v2)
    return b"desc" + b"\0" * 4 + struct.pack(">I", len(a)) + a + b"\0" * 8 + b"\0\0\0" + b"\0" * 67


def sanitize(icc: bytes) -> tuple[bytes, bool]:
    """(Profil, verändert?). Wirft ``IccError`` bei kaputtem Profil."""
    tags = _tags(icc)
    if is_generic(icc):
        return icc, False
    keep = [(sig, off, size) for sig, off, size in tags if sig in _COLOR or sig == b"cprt"]
    entries: list[tuple[bytes, bytes]] = []
    for sig, off, size in keep:
        raw = icc[off:off + size]
        if sig == b"cprt" and not _known_tag(sig, raw):  # Pflichtangabe, deshalb neutral statt weg
            raw = _desc_tag(icc[8], "-") if icc[8] >= 4 else b"text" + b"\0" * 4 + b"-\0"
        entries.append((sig, raw))
    entries.append((b"desc", _desc_tag(icc[8], DESCRIPTION)))
    table_end = 132 + 12 * len(entries)
    body = bytearray()
    placed: dict[bytes, int] = {}  # gleiche Daten nur einmal ablegen (z. B. gemeinsame Kurven)
    table = bytearray()
    for sig, data in entries:
        if data not in placed:
            while (table_end + len(body)) % 4:
                body += b"\0"
            placed[data] = table_end + len(body)
            body += data
        table += struct.pack(">4sII", sig, placed[data], len(data))
    header = bytearray(icc[:128])
    header[4:8] = b"\0" * 4  # bevorzugtes Farbmanagement-Modul
    header[24:36] = b"\0" * 12  # Erzeugungsdatum
    header[40:44] = b"\0" * 4  # Plattform
    header[48:56] = b"\0" * 8  # Gerätehersteller und -modell
    header[80:128] = b"\0" * 48  # Ersteller, Profil-ID (MD5) und reservierte Felder
    out = header + struct.pack(">I", len(entries)) + table + body
    while len(out) % 4:
        out += b"\0"
    out[0:4] = struct.pack(">I", len(out))
    return bytes(out), True


# --- Ein- und Auspacken ---------------------------------------------------------------------------

_JPEG_ICC = b"ICC_PROFILE\0"
_JPEG_CHUNK = 65519 - 14  # Nutzdaten je APP2-Segment


def jpeg_sanitize(data: bytes) -> tuple[bytes, bool]:
    """ICC-Profil in einem (schon neu aufgebauten) JPEG entschärfen."""
    from .jpegseg import scan

    segs, _ = scan(data)
    icc_segs = [s for s in segs if s.marker == 0xE2 and data[s.start + 4:s.start + 16] == _JPEG_ICC]
    if not icc_segs:
        return data, False
    parts = sorted((data[s.start + 16], data[s.start + 18:s.end]) for s in icc_segs)
    new, changed = sanitize(b"".join(p for _, p in parts))
    if not changed:
        return data, False
    chunks = [new[i:i + _JPEG_CHUNK] for i in range(0, len(new), _JPEG_CHUNK)]
    app2 = b"".join(b"\xff\xe2" + struct.pack(">H", 2 + 14 + len(c)) + _JPEG_ICC + bytes((i, len(chunks))) + c
                    for i, c in enumerate(chunks, 1))
    first, drop = icc_segs[0], {s.start for s in icc_segs}
    out = bytearray(data[:2])
    for s in segs:
        if s is first:
            out += app2
        elif s.start not in drop:
            out += data[s.start:s.end]
    return bytes(out + b"\xff\xd9"), True


def png_sanitize(data: bytes) -> tuple[bytes, bool]:
    """ICC-Profil (iCCP) in einem (schon neu aufgebauten) PNG entschärfen. Auch ein unverändertes Profil wird gleich
    gepackt: ExifTool packt es sonst je nach Vorgeschichte anders, und eine zweite Kopie wäre nicht bytegleich."""
    import zlib

    from .pngchunks import SIG, scan

    chunks, _ = scan(data)
    out = bytearray(SIG)
    changed = False
    for ctype, start, end in chunks:
        if ctype == b"iCCP":
            payload = data[start + 8:end - 4]
            _name, _, rest = payload.partition(b"\0")
            unpack = zlib.decompressobj()
            try:
                profile = unpack.decompress(rest[1:], MAX_PROFILE)
            except zlib.error as e:
                raise IccError(f"ICC-Profil nicht lesbar: {e}") from e
            if not unpack.eof:
                raise IccError("ICC-Profil nicht lesbar: unvollständig oder zu groß")
            new, changed = sanitize(profile)
            body = b"ICC Profile\0\0" + zlib.compress(new, 9)
            out += struct.pack(">I", len(body)) + b"iCCP" + body + struct.pack(">I", zlib.crc32(b"iCCP" + body))
            continue
        out += data[start:end]
    return bytes(out), changed


def webp_sanitize(data: bytes) -> tuple[bytes, bool]:
    """ICC-Profil (ICCP) in einem (schon neu aufgebauten) WebP entschärfen."""
    from .webpchunks import assemble, scan

    chunks, _ = scan(data)
    parts: list[tuple[bytes, bytes]] = []
    changed = False
    for fourcc, start, end in chunks:
        chunk = data[start:end]
        if fourcc == b"ICCP":
            size = struct.unpack_from("<I", data, start + 4)[0]
            new, changed = sanitize(data[start + 8:start + 8 + size])
            if changed:
                chunk = b"ICCP" + struct.pack("<I", len(new)) + new + b"\0" * (len(new) & 1)
        parts.append((fourcc, chunk))
    return (assemble(parts), True) if changed else (data, False)


def gif_sanitize(data: bytes) -> tuple[bytes, bool]:
    """ICC-Profil (Anwendungsblock ``ICCRGBG1012``) in einem (schon neu aufgebauten) GIF entschärfen."""
    from .gifblocks import scan

    gct_end, blocks, _end, _closed = scan(data)
    out = bytearray(data[:gct_end])
    changed = False
    for kind, start, end in blocks:
        if kind == "app:ICCRGBG1012":
            pos, profile = start + 14, bytearray()
            while data[pos]:
                profile += data[pos + 1:pos + 1 + data[pos]]
                pos += 1 + data[pos]
            new, changed = sanitize(bytes(profile))
            if changed:
                out += data[start:start + 14]
                for i in range(0, len(new), 255):
                    piece = new[i:i + 255]
                    out += bytes((len(piece),)) + piece
                out += b"\0"
                continue
        out += data[start:end]
    return (bytes(out + b"\x3b"), True) if changed else (data, False)
