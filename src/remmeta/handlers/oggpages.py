"""Ogg Vorbis und Ogg Opus bereinigen (PLAN.md Abschnitt 5.3, ohne ffmpeg).

Der Kommentar-Kopf (Vorbis-Kommentar bzw. OpusTags: Titel, Künstler, Kommentar, Cover-Bild, Encoder-Angabe) wird
durch einen leeren ersetzt; Kennungs- und Setup-Kopf bleiben Byte für Byte. Die Kopf-Pakete werden neu auf Seiten
verteilt, die Audio-Seiten bleiben unverändert bis auf ihre laufende Nummer (und damit die Prüfsumme). Daten zwischen
und hinter den Seiten fallen weg. Aneinandergehängte Ströme (chained Ogg) werden einzeln bereinigt.

Nicht unterstützt (klare Fehlermeldung): mehrere gleichzeitige Spuren (z. B. Ogg-Video mit Ton), Ogg FLAC, Speex.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

_REV = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


class OggError(ValueError):
    pass


def crc(data: bytes) -> int:
    """Ogg-CRC-32 (Polynom 0x04C11DB7, nicht gespiegelt, Start 0) über zlib statt einer Python-Schleife."""
    raw = zlib.crc32(data.translate(_REV), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return int(f"{raw:032b}"[::-1], 2)


@dataclass
class Page:
    start: int
    end: int
    flags: int
    granule: int
    serial: int
    seq: int
    lacing: bytes
    body_start: int


def _page_at(data: bytes, pos: int) -> Page | None:
    if data[pos:pos + 4] != b"OggS" or pos + 27 > len(data) or data[pos + 4] != 0:
        return None
    flags, granule, serial, seq, stored = struct.unpack_from("<BqIII", data, pos + 5)
    nseg = data[pos + 26]
    body = pos + 27 + nseg
    end = body + sum(data[pos + 27:body])
    if end > len(data):
        return None
    raw = bytearray(data[pos:end])
    raw[22:26] = b"\0\0\0\0"
    if crc(bytes(raw)) != stored:
        return None
    return Page(pos, end, flags, granule, serial, seq, data[pos + 27:body], body)


def pages(data: bytes) -> tuple[list[Page], list[str]]:
    """Alle Seiten mit gültiger Prüfsumme und Bezeichnungen für Daten dazwischen/dahinter."""
    out: list[Page] = []
    labels: list[str] = []
    pos = 0
    while pos < len(data):
        p = _page_at(data, pos)
        if p:
            out.append(p)
            pos = p.end
            continue
        nxt = data.find(b"OggS", pos + 1)
        nxt = len(data) if nxt < 0 else nxt
        where = "vor" if not out else "hinter" if nxt == len(data) else "zwischen"
        labels.append(f"Unbekannte Daten {where} den Ogg-Seiten ({nxt - pos} Bytes)")
        pos = nxt
    if not out:
        raise OggError("keine gültige Ogg-Seite gefunden")
    return out, labels


def _packets(data: bytes, page: Page) -> list[tuple[bytes, bool]]:
    """(Teilstück, Paket endet auf dieser Seite) für jedes Paket(-stück) der Seite."""
    out, pos, cur = [], page.body_start, 0
    for lace in page.lacing:
        cur += lace
        if lace < 255:
            out.append((data[pos:pos + cur], True))
            pos, cur = pos + cur, 0
    if cur:
        out.append((data[pos:pos + cur], False))
    return out


def _codec(first: bytes) -> tuple[str, int]:
    if first.startswith(b"\x01vorbis"):
        return "Vorbis", 3
    if first.startswith(b"OpusHead"):
        return "Opus", 2
    name = ("FLAC" if first.startswith(b"\x7fFLAC") else "Speex" if first.startswith(b"Speex") else
            "Theora (Video)" if first.startswith(b"\x80theora") else "unbekannt")
    raise OggError(f"Ogg mit {name} wird noch nicht unterstützt")


def _empty_comment(codec: str) -> bytes:
    return b"\x03vorbis" + b"\0" * 8 + b"\x01" if codec == "Vorbis" else b"OpusTags" + b"\0" * 8


def _comment_label(codec: str, pkt: bytes) -> str | None:
    if pkt == _empty_comment(codec):
        return None
    off = 7 if codec == "Vorbis" else 8
    try:
        vlen = struct.unpack_from("<I", pkt, off)[0]
        count = struct.unpack_from("<I", pkt, off + 4 + vlen)[0]
    except struct.error:
        count = -1
    what = f"{count} Einträge" if count > 1 else "1 Eintrag" if count == 1 else "keine Einträge" if count == 0 \
        else "beschädigt"
    name = "Vorbis-Kommentar" if codec == "Vorbis" else "OpusTags"
    return f"Kommentar-Kopf geleert ({name}: {what}, Encoder-Angabe)"


def _paginate(packets: list[bytes], serial: int, seq: int) -> list[bytes]:
    """Kopf-Pakete auf neue Seiten verteilen (Granule 0, bzw. -1 auf Seiten ohne Paketende)."""
    lacing: list[tuple[int, int]] = []  # (Länge, Paket-Index)
    for i, pkt in enumerate(packets):
        n = len(pkt)
        lacing += [(255, i)] * (n // 255) + [(n % 255, i)]
    out, pos, data = [], 0, b"".join(packets)
    k = 0
    continued = False
    while k < len(lacing):
        seg = lacing[k:k + 255]
        body_len = sum(x for x, _ in seg)
        ends = any(x < 255 for x, _ in seg)
        head = struct.pack("<4sBBqIII", b"OggS", 0, 1 if continued else 0, 0 if ends else -1, serial, seq, 0)
        page = bytearray(head + bytes([len(seg)]) + bytes(x for x, _ in seg) + data[pos:pos + body_len])
        struct.pack_into("<I", page, 22, crc(bytes(page)))
        out.append(bytes(page))
        continued = seg[-1][0] == 255
        pos += body_len
        k += len(seg)
        seq += 1
    return out


def _renumber(data: bytes, p: Page, seq: int) -> bytes:
    if seq == p.seq:
        return data[p.start:p.end]
    page = bytearray(data[p.start:p.end])
    struct.pack_into("<II", page, 18, seq, 0)
    struct.pack_into("<I", page, 22, crc(bytes(page)))
    return bytes(page)


def rebuild(data: bytes, comment=None) -> tuple[bytes, list[str]]:
    """(neue Ogg-Datei, Bezeichnungen der weggelassenen Teile).

    ``comment(codec, altes Paket) -> neues Paket``: Kommentar-Kopf ersetzen statt leeren (für „Übertragen“)."""
    plist, labels = pages(data)
    try:
        return _rebuild(data, plist, labels, comment)
    except OggError as e:
        if any("zwischen" in x or "vor" in x for x in labels):
            raise OggError(f"{e} – die Datei enthält beschädigte Ogg-Seiten (Prüfsumme falsch)") from e
        raise


def _rebuild(data: bytes, plist: list[Page], labels: list[str], comment=None) -> tuple[bytes, list[str]]:
    out = bytearray()
    dropped: list[str] = []
    i = 0
    while i < len(plist):
        first = plist[i]
        if not first.flags & 2:
            raise OggError(f"Seite bei Offset {first.start} gehört zu keinem Strom (Anfang fehlt)")
        if i + 1 < len(plist) and plist[i + 1].flags & 2:
            raise OggError("Ogg mit mehreren gleichzeitigen Spuren (z. B. Video mit Ton) wird noch nicht unterstützt")
        serial = first.serial
        pk = _packets(data, first)
        if len(pk) != 1 or not pk[0][1]:
            raise OggError("ungewöhnlicher Aufbau der ersten Ogg-Seite")
        codec, n_headers = _codec(pk[0][0])
        # Kopf-Pakete sammeln (ab Seite 2), bis alle vollständig sind
        headers: list[bytes] = [pk[0][0]]
        buf = b""
        j = i + 1
        while len(headers) < n_headers:
            if j >= len(plist) or plist[j].serial != serial:
                raise OggError("Kopf-Pakete unvollständig (Datei abgeschnitten?)")
            parts = _packets(data, plist[j])
            for part, done in parts:
                buf += part
                if done:
                    headers.append(buf)
                    buf = b""
            if len(headers) > n_headers or (len(headers) == n_headers and buf):
                raise OggError("Audio beginnt auf derselben Seite wie die Kopf-Pakete (ungewöhnlicher Aufbau)")
            j += 1
        if comment is not None:
            new_heads = [comment(codec, headers[1])] + headers[2:]
        else:
            if label := _comment_label(codec, headers[1]):
                dropped.append(label)
            new_heads = [_empty_comment(codec)] + headers[2:]
        out += data[first.start:first.end]
        head_pages = _paginate(new_heads, serial, first.seq + 1)
        for pg in head_pages:
            out += pg
        seq = first.seq + 1 + len(head_pages)
        # Audio-Seiten dieses Stroms bis zum Strom-Ende (EOS) bzw. bis zum nächsten Strom
        while j < len(plist) and not plist[j].flags & 2:
            p = plist[j]
            if p.serial != serial:
                raise OggError("Ogg mit mehreren gleichzeitigen Spuren (z. B. Video mit Ton) wird noch nicht unterstützt")
            out += _renumber(data, p, seq)
            seq += 1
            j += 1
            if p.flags & 4:
                break
        i = j
    return bytes(out), dropped + labels


def signature(data: bytes) -> list[tuple[str, bytes, list[bytes]]]:
    """Je Strom: (Codec, Kopf-Pakete außer Kommentar, Audio-Seiten ohne Nummer/Prüfsumme) – zum Vergleich."""
    plist, _ = pages(data)
    out = []
    for p in plist:
        if p.flags & 2:
            pk = _packets(data, p)
            out.append([_codec(pk[0][0])[0], [pk[0][0]], [], b""])
            continue
        if not out:
            raise OggError("Seite ohne Strom-Anfang")
        cur = out[-1]
        n_headers = 3 if cur[0] == "Vorbis" else 2
        if len(cur[1]) < n_headers:
            for part, done in _packets(data, p):
                cur[3] += part
                if done:
                    cur[1].append(cur[3])
                    cur[3] = b""
            continue
        raw = bytearray(data[p.start:p.end])
        raw[18:26] = b"\0" * 8
        cur[2].append(bytes(raw))
    return [(c, h[:1] + h[2:], a) for c, h, a, _ in out]
