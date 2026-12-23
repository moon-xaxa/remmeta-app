"""WAV aus erlaubten Chunks neu zusammensetzen (PLAN.md Abschnitt 5.3, ohne ffmpeg).

Bleiben: ``fmt `` (Kodierung), ``fact`` (Länge bei komprimierten Formaten), ``data`` (Ton, Byte für Byte) und bei
RF64/BW64 der Größen-Chunk ``ds64``. Weg: LIST/INFO (Künstler, Kommentar, Software, Datum), Broadcast-WAV ``bext``
(Beschreibung, Urheber, Aufnahmegerät, Zeit), iXML, XMP (``_PMX``), ID3, Cue-Marken, Sampler-Daten, Füll-Chunks
(``JUNK``/``PAD``, können alte Daten enthalten) und alles hinter dem RIFF-Ende.
"""

from __future__ import annotations

import struct

_KEEP = {b"fmt ", b"fact", b"data", b"ds64"}
_LABELS = {b"LIST": "Liste", b"bext": "Broadcast-WAV-Angaben (bext: Urheber, Gerät, Zeit)", b"iXML": "iXML",
           b"_PMX": "XMP", b"id3 ": "ID3-Tag", b"ID3 ": "ID3-Tag", b"JUNK": "Füllbereich (JUNK)",
           b"PAD ": "Füllbereich (PAD)", b"cue ": "Cue-Marken", b"smpl": "Sampler-Daten", b"inst": "Instrument-Daten",
           b"acid": "ACID-Schleifendaten", b"axml": "XML (axml)", b"umid": "Material-Kennung (UMID)",
           b"DISP": "Anzeigetext (DISP)"}


class WavError(ValueError):
    pass


def scan(data: bytes) -> tuple[bytes, list[tuple[bytes, int, int, int]], int, list[str]]:
    """(Form „RIFF“/„RF64“/„BW64“, [(Kennung, Start, Länge des Inhalts, Ende inkl. Füllbyte)], Ende der verwertbaren
    Daten, Hinweise).

    Tondaten, die über das Dateiende hinausreichen (Aufnahme abgebrochen), werden bis zum Dateiende übernommen.
    Ein beschädigter Chunk hinter den Tondaten beendet das Lesen (der Rest fällt weg); davor ist er ein Fehler.
    """
    form = data[:4]
    if form not in (b"RIFF", b"RF64", b"BW64") or data[8:12] != b"WAVE":
        raise WavError("keine WAV-Datei")
    riff_end = 8 + struct.unpack_from("<I", data, 4)[0]
    data_size = None
    pos, chunks, notes = 12, [], []
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if form != b"RIFF" and not chunks:
            if cid != b"ds64" or size < 24 or pos + 32 > len(data):
                raise WavError("RF64 ohne ds64-Chunk")
            riff_size, data_size = struct.unpack_from("<QQ", data, pos + 8)
            riff_end = 8 + riff_size
        if size == 0xFFFFFFFF and cid == b"data" and data_size is not None:
            size = data_size
        if cid == b"data" and size == 0 and pos + 8 < len(data) and not _chunk_at(data, pos + 8):
            # Rekorder abgestürzt: Größe nie nachgetragen, der Ton steht trotzdem dahinter
            size = len(data) - pos - 8
            notes.append(f"Größe der Tondaten fehlt im Kopf (Aufnahme abgebrochen?): {size} Bytes bis zum Dateiende "
                         "als Ton übernommen – bitte das Ende der Kopie anhören.")
        after_data = any(c == b"data" for c, *_ in chunks)
        broken = not all(32 <= c < 127 for c in cid)
        if not broken and pos + 8 + size > len(data):
            if cid == b"data":
                notes.append(f"Tondaten unvollständig (Datei abgeschnitten?): {len(data) - pos - 8} von {size} "
                             "Bytes vorhanden, übernommen wie vorhanden.")
                size = len(data) - pos - 8
            else:
                broken = True
        if broken:
            if after_data:
                break  # hinter den Tondaten nur noch angehängte oder beschädigte Bytes
            raise WavError(f"beschädigter Chunk bei Offset {pos}")
        end = pos + 8 + size + (size & 1)
        chunks.append((cid, pos, size, min(end, len(data))))
        pos = end
        if pos >= riff_end and (after_data or cid == b"data"):
            break
    ids = [c for c, *_ in chunks]
    if b"fmt " not in ids or b"data" not in ids:
        raise WavError("fmt- oder data-Chunk fehlt")
    return form, chunks, min(max(pos, 12), len(data)), notes


def _chunk_at(data: bytes, pos: int) -> bool:
    """Beginnt bei ``pos`` ein plausibler Chunk (lesbare Kennung, Größe passt in die Datei)?"""
    if pos + 8 > len(data) or not all(32 <= c < 127 for c in data[pos:pos + 4]):
        return False
    return pos + 8 + struct.unpack_from("<I", data, pos + 4)[0] <= len(data)


def _label(data: bytes, cid: bytes, start: int) -> str:
    name = cid.decode("latin-1").strip()
    if cid == b"LIST":
        sub = data[start + 8:start + 12].decode("latin-1", "replace")
        what = {"INFO": "Textangaben (Künstler, Kommentar, Software …)", "adtl": "Marken-Beschriftungen"}.get(sub, sub)
        return f"Liste {what} (LIST/{sub})"
    return f"{_LABELS[cid]} ({name})" if cid in _LABELS else f"Unbekannter Chunk „{name}“"


def _used(cid: bytes, content: bytes) -> bytes:
    """Nur der genormte Teil von ``fmt``, ``fact`` und ``ds64``; dahinter könnte Beliebiges stehen."""
    if cid == b"fact":
        return content[:4]
    if cid == b"ds64" and len(content) >= 28:
        return content[:28 + 12 * struct.unpack_from("<I", content, 24)[0]]
    if cid == b"fmt " and len(content) > 16:
        tag = struct.unpack_from("<H", content)[0]
        if len(content) < 18 or (tag == 1 and struct.unpack_from("<H", content, 16)[0] > len(content) - 18):
            return content[:16]
        return content[:18 + struct.unpack_from("<H", content, 16)[0]]
    return content


def rebuild(data: bytes) -> tuple[bytes, list[str], list[str]]:
    """(neue WAV-Datei, Bezeichnungen der weggelassenen Teile, Hinweise)."""
    form, chunks, end, notes = scan(data)
    body = bytearray(b"WAVE")
    dropped: list[str] = []
    ds64_at = data_len = -1
    for cid, s, size, _ in chunks:
        if cid not in _KEEP:
            dropped.append(_label(data, cid, s))
            continue
        if cid == b"ds64":
            ds64_at = len(body)
        content = data[s + 8:s + 8 + size]
        if cid != b"data" and len(used := _used(cid, content)) < size:
            dropped.append(f"Zusätzliche Daten im Kopf ({cid.decode('latin-1').strip()}, {size - len(used)} Bytes)")
            content, size = used, len(used)
        big = form != b"RIFF" and cid == b"data"
        if big:
            data_len = size
        body += cid + struct.pack("<I", 0xFFFFFFFF if big else size) + content + (b"\0" if size & 1 else b"")
    if end < len(data):
        dropped.append(f"Angehängte oder beschädigte Daten am Dateiende ({len(data) - end} Bytes)")
    if form == b"RIFF":
        if len(body) > 0xFFFFFFFF:
            raise WavError("zu groß für RIFF")
        return b"RIFF" + struct.pack("<I", len(body)) + bytes(body), dropped, notes
    struct.pack_into("<QQ", body, ds64_at + 8, len(body), data_len)  # Größen stehen bei RF64 im ds64-Chunk
    return form + b"\xff\xff\xff\xff" + bytes(body), dropped, notes


def payload(data: bytes) -> tuple[bytes, bytes]:
    """(fmt-Inhalt, Tondaten) zum Vergleich von Original und Kopie."""
    _, chunks, _, _ = scan(data)
    get = {c: (s, n) for c, s, n, _ in reversed(chunks)}
    (fs, fn), (ds, dn) = get[b"fmt "], get[b"data"]
    return _used(b"fmt ", data[fs + 8:fs + 8 + fn]), data[ds + 8:ds + 8 + dn]
