"""FLAC aus erlaubten Metadaten-Blöcken und den Audio-Frames neu zusammensetzen (PLAN.md Abschnitt 5.3, ohne ffmpeg).

Bleiben: STREAMINFO (Abtastrate, Kanäle, Länge, MD5 der Audiodaten) und SEEKTABLE (Sprungmarken, rein technisch),
dazu alle Audio-Frames Byte für Byte. Weg: Vorbis-Kommentar (Titel, Künstler, Kommentar, Encoder …), Bilder,
Programmdaten (APPLICATION), CD-Inhaltsverzeichnis (CUESHEET), Füllbereich (kann alte Daten enthalten), ID3-Tags
davor und dahinter, APE-Tags und Daten hinter dem letzten Frame.

Das Ende des letzten Frames wird so bestimmt: Frame-Kopf mit gültiger Prüfsumme (CRC-8), dessen Position im Strom
genau bis zur Gesamtlänge aus STREAMINFO reicht. Seine Länge ergibt sich aus dem Durchlesen der Subframes
(``_frame_size``), bestätigt durch die CRC-16. Nur wenn das nicht geht, gilt die Stelle, an der die CRC-16 aufgeht –
die kann bei angehängten Daten aber zufällig zu früh aufgehen (etwa jedes 65 536. Byte), dann fehlte ein Stück Ton.
"""

from __future__ import annotations

import struct

from .mpegaudio import _trailing, flac_after_id3

SIG = b"fLaC"
_KEEP = {0, 3}  # STREAMINFO, SEEKTABLE
_LABELS = {1: "Füllbereich (PADDING)", 2: "Programmdaten (APPLICATION)", 4: "Vorbis-Kommentar (Titel, Künstler …)",
           5: "CD-Inhaltsverzeichnis (CUESHEET)", 6: "Bild (PICTURE)"}
MAX_TAIL_SEARCH = 64 * 1024 * 1024


class FlacError(ValueError):
    pass


def _table(poly: int, bits: int) -> list[int]:
    top, mask = 1 << (bits - 1), (1 << bits) - 1
    out = []
    for i in range(256):
        c = i << (bits - 8)
        for _ in range(8):
            c = ((c << 1) ^ poly) if c & top else c << 1
        out.append(c & mask)
    return out


_CRC8 = _table(0x07, 8)
_CRC16 = _table(0x8005, 16)


def _crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c = _CRC8[c ^ b]
    return c


def _blocks(data: bytes, start: int) -> tuple[list[tuple[int, int, int]], int]:
    """[(Typ, Start, Ende)] der Metadaten-Blöcke und Offset des ersten Frames."""
    if data[start:start + 4] != SIG:
        raise FlacError("keine FLAC-Signatur")
    pos, out = start + 4, []
    while True:
        if pos + 4 > len(data):
            raise FlacError("Metadaten-Blöcke abgeschnitten")
        head = data[pos]
        btype, size = head & 0x7F, int.from_bytes(data[pos + 1:pos + 4], "big")
        end = pos + 4 + size
        if btype == 127 or end > len(data) or (not out and (btype != 0 or size != 34)):
            raise FlacError(f"beschädigter Metadaten-Block bei Offset {pos}")
        out.append((btype, pos, end))
        pos = end
        if head & 0x80:
            return out, pos


def _streaminfo(data: bytes, pos: int) -> tuple[int, int, int, int, int]:
    """(feste Blockgröße oder 0, kleinste Framegröße, größte Framegröße, Gesamtzahl Samples, Bits je Sample)."""
    min_bs, max_bs = struct.unpack_from(">HH", data, pos + 4)
    min_fs = int.from_bytes(data[pos + 8:pos + 11], "big")
    max_fs = int.from_bytes(data[pos + 11:pos + 14], "big")
    packed = int.from_bytes(data[pos + 14:pos + 22], "big")  # Abtastrate 20, Kanäle 3, Bits 5, Samples 36
    total, bps = packed & 0xFFFFFFFFF, ((packed >> 36) & 0x1F) + 1
    return (min_bs if min_bs == max_bs else 0), min_fs, max_fs, total, bps


def _frame_head(data: bytes, pos: int, fixed_bs: int) -> tuple[int, int, int] | None:
    """(erstes Sample, Blockgröße, Länge des Kopfs) eines Frame-Kopfs mit gültiger CRC-8 bei ``pos``, sonst None."""
    h = data[pos:pos + 16]
    if len(h) < 6 or h[0] != 0xFF or h[1] not in (0xF8, 0xF9) or h[3] & 1:
        return None
    bs_code, sr_code = h[2] >> 4, h[2] & 0xF
    if bs_code == 0 or sr_code == 15 or (h[3] >> 4) > 10 or (h[3] >> 1) & 7 == 3:
        return None
    i, b = 4, h[4]  # Frame- bzw. Sample-Nummer, UTF-8-artig kodiert
    n = 0 if b < 0x80 else 1 if b >= 0xC0 and b < 0xE0 else 2 if b < 0xF0 else 3 if b < 0xF8 else \
        4 if b < 0xFC else 5 if b < 0xFE else 6 if b == 0xFE else -1
    if n < 0 or (0x80 <= b < 0xC0):
        return None
    num = b & (0x3F >> n) if n else b
    for k in range(n):
        c = h[i + 1 + k] if i + 1 + k < len(h) else 0
        if c & 0xC0 != 0x80:
            return None
        num = (num << 6) | (c & 0x3F)
    i += 1 + n
    if bs_code == 1:
        bs = 192
    elif bs_code <= 5:
        bs = 576 << (bs_code - 2)
    elif bs_code == 6:
        bs, i = h[i] + 1, i + 1
    elif bs_code == 7:
        bs, i = int.from_bytes(h[i:i + 2], "big") + 1, i + 2
    else:
        bs = 256 << (bs_code - 8)
    i += {12: 1, 13: 2, 14: 2}.get(sr_code, 0)
    if i + 1 > len(h) or _crc8(h[:i]) != h[i]:
        return None
    first = num if h[1] == 0xF9 else num * (fixed_bs or bs)
    return first, bs, i + 1


class _Bits:
    """Bitweises Lesen (höchstwertiges Bit zuerst) in ``data[start:end]``; ``IndexError`` am Ende."""

    __slots__ = ("d", "pos", "end")

    def __init__(self, data, start: int, end: int) -> None:
        self.d, self.pos, self.end = data, start * 8, end * 8

    def skip(self, n: int) -> None:
        self.pos += n
        if self.pos > self.end:
            raise IndexError

    def read(self, n: int) -> int:
        p, q = self.pos, self.pos + n
        if q > self.end:
            raise IndexError
        a, b = p >> 3, (q + 7) >> 3
        self.pos = q
        return (int.from_bytes(self.d[a:b], "big") >> ((b << 3) - q)) & ((1 << n) - 1)

    def unary(self) -> int:
        """Anzahl Nullbits bis zur nächsten 1 (die 1 wird mitgelesen)."""
        n, p, d, end = 0, self.pos, self.d, self.end
        while p < end:
            off = p & 7
            rest = d[p >> 3] & (0xFF >> off)
            if rest:
                zeros = 8 - rest.bit_length() - off
                self.pos = p + zeros + 1
                return n + zeros
            n += 8 - off
            p = (p | 7) + 1
        raise IndexError


_SAMPLE_BITS = {1: 8, 2: 12, 4: 16, 5: 20, 6: 24, 7: 32}


def _residual(r: _Bits, bs: int, order: int) -> None:
    method = r.read(2)
    if method > 1:
        raise ValueError("unbekannte Residual-Kodierung")
    pbits, escape = (4, 15) if method == 0 else (5, 31)
    po = r.read(4)
    if bs % (1 << po) or (bs >> po) < order:
        raise ValueError("ungültige Partitionierung")
    for i in range(1 << po):
        n = (bs >> po) - (order if i == 0 else 0)
        k = r.read(pbits)
        if k == escape:
            r.skip(n * r.read(5))
        else:
            for _ in range(n):
                r.unary()
                r.skip(k)


def _subframe(r: _Bits, bs: int, bps: int) -> None:
    if r.read(1):
        raise ValueError("Füllbit gesetzt")
    kind = r.read(6)
    if r.read(1):  # „verschwendete“ Bits
        bps -= r.unary() + 1
        if bps <= 0:
            raise ValueError("ungültige Bitzahl")
    if kind == 0:  # CONSTANT
        r.skip(bps)
    elif kind == 1:  # VERBATIM
        r.skip(bps * bs)
    elif 8 <= kind <= 12:  # FIXED, Ordnung 0–4
        order = kind - 8
        r.skip(order * bps)
        _residual(r, bs, order)
    elif kind >= 32:  # LPC, Ordnung 1–32
        order = kind - 31
        r.skip(order * bps)
        precision = r.read(4) + 1
        if precision == 16:
            raise ValueError("ungültige Koeffizienten-Genauigkeit")
        r.skip(5 + order * precision)
        _residual(r, bs, order)
    else:
        raise ValueError("reservierter Subframe-Typ")


def _frame_size(data, pos: int, head_len: int, bs: int, stream_bps: int, limit: int) -> int | None:
    """Ende des Frames ab ``pos`` (hinter der CRC-16), aus den Subframes bestimmt; None, wenn nicht lesbar."""
    channels_code, size_code = data[pos + 3] >> 4, (data[pos + 3] >> 1) & 7
    bps = stream_bps if size_code == 0 else _SAMPLE_BITS.get(size_code)
    if not bps:
        return None
    side = {8: 1, 9: 0, 10: 1}.get(channels_code)  # Seitenkanal hat ein Bit mehr
    r = _Bits(data, pos + head_len, limit)
    try:
        for c in range(channels_code + 1 if channels_code < 8 else 2):
            _subframe(r, bs, bps + (c == side))
    except (IndexError, ValueError):
        return None
    end = (r.pos + 7) // 8 + 2
    return end if end <= limit else None


def _crc16_ok(data, start: int, end: int) -> bool:
    c = 0
    for p in range(start, end):
        c = ((c << 8) & 0xFFFF) ^ _CRC16[(c >> 8) ^ data[p]]
    return c == 0


def _frame_end(data: bytes, start: int, end: int, min_fs: int) -> int | None:
    """Stelle, an der die CRC-16 des Frames ab ``start`` aufgeht (bevorzugt genau ``end``)."""
    c, first = 0, None
    table = _CRC16
    for p in range(start, end):
        c = ((c << 8) & 0xFFFF) ^ table[(c >> 8) ^ data[p]]
        if c == 0 and first is None and p + 1 - start >= max(min_fs, 8):
            first = p + 1
    return end if c == 0 else first


def audio_end(data: bytes, frames_start: int, end: int, info: tuple[int, int, int, int, int]) -> int | None:
    """Ende des letzten Audio-Frames, oder None, wenn es sich nicht bestimmen lässt."""
    fixed_bs, min_fs, max_fs, total, bps = info
    if not total:
        return None
    pos = end
    lower = max(frames_start, end - MAX_TAIL_SEARCH)
    while (pos := max(data.rfind(b"\xff\xf8", lower, pos), data.rfind(b"\xff\xf9", lower, pos))) >= lower:
        head = _frame_head(data, pos, fixed_bs)
        if head and head[0] + head[1] >= total and head[0] < total:
            stop = min(end, pos + max_fs) if max_fs and end - pos > max_fs else end
            size = _frame_size(data, pos, head[2], head[1], bps, stop)
            if size is not None and _crc16_ok(data, pos, size):
                return size
            return _frame_end(data, pos, stop, min_fs)
    return None


def walk_end(data, frames_start: int, end: int, info: tuple[int, int, int, int, int]) -> tuple[int, int] | None:
    """(Ende des letzten vollständigen Frames, Anzahl Samples bis dahin), von vorn Frame für Frame gelesen (langsamer;
    für Dateien ohne Gesamtlänge, alte Flake-Dateien und abgeschnittene Dateien). None, wenn schon der erste Frame
    nicht lesbar ist."""
    fixed_bs, bps = info[0], info[4]
    pos, samples = frames_start, 0
    while pos < end:
        head = _frame_head(data, pos, fixed_bs)
        size = _frame_size(data, pos, head[2], head[1], bps, end) if head else None
        if size is None or not _crc16_ok(data, pos, size):
            break
        pos, samples = size, samples + head[1]
    return (pos, samples) if pos > frames_start else None


def scan(data: bytes) -> tuple[int, list[tuple[int, int, int]], int, int, list[str], list[str]]:
    """(Start von fLaC, Blöcke, Start der Frames, Ende der Frames, Bezeichnungen der übrigen Teile, Hinweise)."""
    labels: list[str] = []
    notes: list[str] = []
    start = 0
    if not data.startswith(SIG):
        start = flac_after_id3(data)
        if start < 0:
            raise FlacError("keine FLAC-Signatur")
        labels.append("ID3v2-Tag (Anfang)")
    blocks, frames_start = _blocks(data, start)
    end, tail = _trailing(data, len(data))
    info = _streaminfo(data, blocks[0][1])
    stop = audio_end(data, frames_start, end, info)
    if stop is None:
        walked = walk_end(data, frames_start, end, info)
        if walked is not None:
            stop, samples = walked
            if info[3] and samples < info[3]:
                notes.append("Ton kürzer als angegeben (Datei abgeschnitten oder beschädigt?): übernommen bis zum "
                             "letzten vollständigen Frame.")
        else:  # bis zum Dateiende (ohne angehängte Tags) übernehmen
            notes.append("Letzter Audio-Frame nicht gefunden (Datei abgeschnitten oder beschädigt?): angehängte "
                         "Daten hinter dem Ton ließen sich nicht erkennen." if info[3] else
                         "Länge des Tons steht nicht in der Datei: angehängte Daten hinter dem Ton ließen sich nicht "
                         "erkennen.")
            stop = end
    if stop < end:
        labels.append(f"Daten hinter den Audiodaten ({end - stop} Bytes)")
    return start, blocks, frames_start, stop, labels + tail, notes


def _label(data: bytes, btype: int, start: int, end: int) -> str:
    if btype == 2:
        return f"Programmdaten „{data[start + 4:start + 8].decode('latin-1')}“ (APPLICATION)"
    if btype == 1:
        return f"Füllbereich (PADDING, {end - start - 4} Bytes)"
    return _LABELS.get(btype, f"Unbekannter Block (Typ {btype})")


def rebuild(data: bytes) -> tuple[bytes, list[str], list[str]]:
    """(neue FLAC-Datei, Bezeichnungen der weggelassenen Teile, Hinweise)."""
    start, blocks, frames_start, stop, labels, notes = scan(data)
    keep = [(t, s, e) for t, s, e in blocks if t in _KEEP]
    out = bytearray(SIG)
    for i, (_, s, e) in enumerate(keep):
        head = data[s] & 0x7F | (0x80 if i == len(keep) - 1 else 0)
        out += bytes([head]) + data[s + 1:e]
    out += data[frames_start:stop]
    dropped = labels[:1] if start else []
    dropped += [_label(data, t, s, e) for t, s, e in blocks if t not in _KEEP]
    dropped += labels[1:] if start else labels
    return bytes(out), dropped, notes


def frames(data: bytes) -> bytes:
    """Die reinen Audio-Frames (zum Vergleich von Original und Kopie)."""
    _, _, frames_start, stop, _, _ = scan(data)
    return data[frames_start:stop]
