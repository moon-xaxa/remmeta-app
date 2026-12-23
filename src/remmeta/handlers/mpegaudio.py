"""MP3 und AAC (ADTS) aus den reinen Audio-Frames neu zusammensetzen (PLAN.md Abschnitt 5.3, ohne ffmpeg).

Bleiben: alle gültigen Audio-Frames in ihrer Reihenfolge, auch der Xing/Info/LAME-Frame am Anfang (stummer Frame, nur
Encoder-Version und Längenangaben). Weg: ID3v2-Tags (Anfang, Mitte, angehängt mit Fußzeile), ID3v1 und „TAG+“,
APEv2, Lyrics3 und alles, was kein Frame ist (Daten vor, zwischen und nach den Frames).

Frames werden über ihre Kopfzeile gefunden; nach unbekannten Daten zählt ein Frame nur, wenn direkt danach noch einer
folgt (sonst könnten zufällige Bytes etwa in einem Cover-Bild als Frame durchgehen).
"""

from __future__ import annotations

import struct

_BR = {  # (MPEG-1?, Layer) → kbit/s je Index 0–14 (0 = „free format“, nicht unterstützt)
    (True, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_BR[(False, 3)] = _BR[(False, 2)]
_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_ADTS_SR = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)


class MpegError(ValueError):
    pass


def _mp3_frame(data: bytes, pos: int) -> tuple[int, tuple] | None:
    """(Länge, Stream-Kennung) des MP3-Frames bei ``pos`` oder None."""
    if pos + 4 > len(data) or data[pos] != 0xFF or data[pos + 1] & 0xE0 != 0xE0:
        return None
    b1, b2 = data[pos + 1], data[pos + 2]
    ver, layer = (b1 >> 3) & 3, 4 - ((b1 >> 1) & 3)
    bri, sri, pad = b2 >> 4, (b2 >> 2) & 3, (b2 >> 1) & 1
    if ver == 1 or layer == 4 or bri in (0, 15) or sri == 3:
        return None
    br = _BR[(ver == 3, layer)][bri] * 1000
    sr = _SR[ver][sri]
    if layer == 1:
        size = (12 * br // sr + pad) * 4
    elif layer == 3 and ver != 3:
        size = 72 * br // sr + pad
    else:
        size = 144 * br // sr + pad
    return size, ("mp3", ver, layer, sr)


def _adts_frame(data: bytes, pos: int) -> tuple[int, tuple] | None:
    if pos + 7 > len(data) or data[pos] != 0xFF or data[pos + 1] & 0xF6 != 0xF0:
        return None
    sri = (data[pos + 2] >> 2) & 0xF
    size = ((data[pos + 3] & 3) << 11) | (data[pos + 4] << 3) | (data[pos + 5] >> 5)
    if sri >= len(_ADTS_SR) or size < 7:
        return None
    return size, ("aac", data[pos + 1] & 0x08, data[pos + 2] >> 6, sri)


def _synchsafe(raw: bytes) -> int:
    return (raw[0] << 21) | (raw[1] << 14) | (raw[2] << 7) | raw[3]


def _id3v2_at(data: bytes, pos: int) -> int:
    """Länge eines ID3v2-Tags bei ``pos`` (0, wenn keiner)."""
    h = data[pos:pos + 10]
    if len(h) < 10 or h[:3] != b"ID3" or h[3] == 0xFF or h[4] == 0xFF or any(x & 0x80 for x in h[6:10]):
        return 0
    return 10 + _synchsafe(h[6:10]) + (10 if h[5] & 0x10 else 0)


def _ape_at(data: bytes, pos: int, end: int) -> int:
    """Länge eines APE-Tags, der bei ``pos`` mit Kopfzeile beginnt (0, wenn keiner)."""
    if data[pos:pos + 8] != b"APETAGEX" or pos + 32 > end:
        return 0
    size, _count, flags = struct.unpack_from("<III", data, pos + 12)
    return min(32 + size, end - pos) if flags & 0x80000000 else 0


def _trailing(data: bytes, end: int) -> tuple[int, list[str]]:
    """Ende der Audiodaten ohne angehängte Tags am Dateiende (ID3v1, TAG+, APE, Lyrics3, ID3v2 mit Fußzeile)."""
    labels: list[str] = []
    while True:
        if end >= 128 and data[end - 128:end - 125] == b"TAG":
            end -= 128
            labels.append("ID3v1-Tag (Ende)")
            if end >= 227 and data[end - 227:end - 223] == b"TAG+":
                end -= 227
                labels.append("Erweiterter ID3v1-Tag „TAG+“ (Ende)")
        elif end >= 32 and data[end - 32:end - 24] == b"APETAGEX":
            size, _count, flags = struct.unpack_from("<III", data, end - 20)
            total = size + (32 if flags & 0x80000000 else 0)
            if total < 32 or total > end:
                raise MpegError("APE-Tag am Ende beschädigt")
            end -= total
            labels.append("APE-Tag (Ende)")
        elif end >= 15 and data[end - 9:end] == b"LYRICS200" and data[end - 15:end - 9].isdigit():
            total = int(data[end - 15:end - 9]) + 15
            if total > end or data[end - total:end - total + 11] != b"LYRICSBEGIN":
                raise MpegError("Lyrics3-Tag am Ende beschädigt")
            end -= total
            labels.append("Liedtext-Tag Lyrics3 (Ende)")
        elif end >= 9 and data[end - 9:end] == b"LYRICSEND":
            start = data.rfind(b"LYRICSBEGIN", max(0, end - 5120), end)
            if start < 0:
                raise MpegError("Lyrics3-Tag am Ende beschädigt")
            end = start
            labels.append("Liedtext-Tag Lyrics3 (Ende)")
        elif end >= 20 and data[end - 10:end - 7] == b"3DI":
            total = _synchsafe(data[end - 4:end]) + 20
            if total > end or data[end - total:end - total + 3] != b"ID3":
                raise MpegError("angehängter ID3v2-Tag beschädigt")
            end -= total
            labels.append("ID3v2-Tag (Ende)")
        else:
            return end, labels


def scan(data: bytes, kind: str) -> tuple[list[tuple[int, int]], list[str], tuple | None]:
    """([(Start, Ende)] aller Frames, Bezeichnungen der übrigen Teile, Stream-Kennung).

    ``kind``: "mp3" oder "aac". Ein letzter, abgeschnittener Frame zählt mit (Ton, keine Metadaten).
    """
    frame = _mp3_frame if kind == "mp3" else _adts_frame
    end, tail = _trailing(data, len(data))
    frames: list[tuple[int, int]] = []
    labels: list[str] = []
    stream: tuple | None = None
    pos = junk = 0

    def flush_junk() -> None:
        nonlocal junk
        if junk:
            where = "vor" if not frames else "zwischen" if pos < end else "hinter"
            labels.append(f"Unbekannte Daten {where} den Audiodaten ({junk} Bytes)")
            junk = 0

    while pos < end:
        if (n := _id3v2_at(data, pos)) or (n := _ape_at(data, pos, end)):
            flush_junk()
            labels.append(("ID3v2-Tag" if data[pos] == 0x49 else "APE-Tag")
                          + (" (Anfang)" if not frames else " (mitten im Ton)"))
            pos = min(pos + n, end)
            continue
        f = frame(data, pos)
        if f and (stream is None or f[1] == stream):
            size, sid = f
            nxt = pos + size
            in_sync = bool(frames) and frames[-1][1] == pos
            # Ohne direkten Anschluss zählt ein Kopf nur, wenn ein zweiter folgt oder der Frame genau am Ende aufhört;
            # ein über das Ende reichender „Frame“ nach unbekannten Daten nähme sonst deren Rest mit in die Kopie.
            if in_sync or nxt == end or ((g := frame(data, nxt)) is not None and g[1] == sid):
                flush_junk()
                stream = sid
                frames.append((pos, min(nxt, end)))
                pos = nxt
                continue
        # unbekannte Daten: zur nächsten Stelle springen, an der ein Frame oder Tag beginnen könnte
        cands = [i for i in (data.find(b"\xff", pos + 1, end), data.find(b"ID3", pos + 1, end),
                             data.find(b"APETAGEX", pos + 1, end)) if i >= 0]
        nxt = min(cands, default=end)
        junk += nxt - pos
        pos = nxt
    flush_junk()
    if not frames:
        raise MpegError("keine Audio-Frames gefunden")
    return frames, labels + tail, stream


def rebuild(data: bytes, kind: str) -> tuple[bytes, list[str]]:
    """(nur die Audio-Frames, Bezeichnungen der weggelassenen Teile)."""
    frames, labels, _ = scan(data, kind)
    return b"".join(data[s:e] for s, e in frames), labels


def flac_after_id3(data: bytes) -> int:
    """Offset von „fLaC“ hinter ID3v2-Tags am Anfang (manche Programme setzen solche Tags davor), sonst -1."""
    pos = 0
    while n := _id3v2_at(data, pos):
        pos += n
    while pos < len(data) and data[pos] == 0 and pos < 65536:  # Füllbytes nach dem Tag
        pos += 1
    return pos if pos and data[pos:pos + 4] == b"fLaC" else -1


def adts_after_id3(data: bytes) -> bool:
    """Liegt hinter ID3v2-Tags am Anfang ein AAC-Strom (ADTS) statt MP3?"""
    pos = 0
    while n := _id3v2_at(data, pos):
        pos += n
    f = _adts_frame(data, pos)
    return bool(pos and f and _adts_frame(data, pos + f[0]))
