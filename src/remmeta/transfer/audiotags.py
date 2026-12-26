"""Felder in Audio-Ziele schreiben, in reinem Python (PLAN-UEBERTRAGEN.md Abschnitt 10, Ü4a).

ExifTool kann diese Formate nur lesen, ffmpeg sperrt Smart App Control. Deshalb eigene Schreiber auf Basis der
Bereinigen-Module (M3a); der Ton bleibt Byte für Byte:
- **FLAC** und **Ogg Vorbis/Opus**: Vorbis-Kommentare (``TITLE=…``). FLAC: Block ``VORBIS_COMMENT`` ersetzen bzw.
  hinter ``STREAMINFO`` einfügen; Ogg: Kommentar-Kopf ersetzen, Kopf-Seiten neu verteilen (``oggpages``).
- **WAV**: ``LIST``/``INFO``-Chunk (``INAM``, ``IART`` …), Text in Windows-1252 (so lesen ExifTool und der Explorer).
- **MP3** (und AAC mit ID3): ID3v2-Tag am Dateianfang (Ü4a2). Ein vorhandener Tag wird in seiner Version (2.3/2.4)
  fortgeschrieben, ein neuer als 2.3 angelegt (liest jeder Player und der Explorer). Datum in 2.4 als ``TDRC``, in 2.3
  als ``TYER``/``TDAT``/``TIME`` (nur auf die Minute genau).

Vorhandene Einträge bleiben; ein gewähltes Feld ersetzt alle Einträge mit demselben Namen. Geschrieben wird atomar
(Temp-Datei im selben Ordner, dann ersetzen); Erstell- und Änderungszeit des Ziels bleiben wie bei ExifTool mit
``-P`` erhalten (die Dateidaten setzt ``apply`` danach, falls gewählt).
"""

from __future__ import annotations

import os
import shutil
import struct
from pathlib import Path

from ..core import filetimes, progress
from ..handlers import audio, flacblocks, mkvelements, mpegaudio, oggpages, riffchunks
from ..handlers.mp4 import _mapped

ZIELARTEN = {"vorbis": frozenset({"flac", "ogg"}), "riffinfo": frozenset({"wav"}), "id3": frozenset({"mp3", "aac"}),
             "matroska": frozenset({"mkv", "webm"})}
_ERRORS = (flacblocks.FlacError, oggpages.OggError, riffchunks.WavError, mpegaudio.MpegError, ValueError)

# ExifTool-Name (so wird nachgeprüft) → Feldname in der Datei
VORBIS = {"Title": "TITLE", "Artist": "ARTIST", "Album": "ALBUM", "TrackNumber": "TRACKNUMBER", "Genre": "GENRE",
          "Date": "DATE", "Comment": "COMMENT", "Description": "DESCRIPTION", "Copyright": "COPYRIGHT",
          "Location": "LOCATION"}
RIFF_INFO = {"Title": b"INAM", "Artist": b"IART", "Product": b"IPRD", "TrackNumber": b"ITRK", "Genre": b"IGNR",
             "DateCreated": b"ICRD", "Comment": b"ICMT", "Copyright": b"ICOP", "Keywords": b"IKEY",
             "Subject": b"ISBJ"}


ID3 = {"Title": "TIT2", "Artist": "TPE1", "Album": "TALB", "Track": "TRCK", "Genre": "TCON",
       "Copyright": "TCOP", "Comment": "COMM"}
_ID3_DATES = ("TDRC", "TYER", "TDAT", "TIME")
# Matroska (Ü4b): Tags im globalen Tag; „DateUTC“ = Info/DateUTC (Wert: Nanosekunden seit 1970, UTC)
MATROSKA = {"Title": "TITLE", "Artist": "ARTIST", "Comment": "COMMENT", "Description": "DESCRIPTION",
            "Copyright": "COPYRIGHT", "Genre": "GENRE", "Keywords": "KEYWORDS", "DateTimeOriginal": "DATE_RECORDED"}


class TagWriteError(RuntimeError):
    """Schreiben gescheitert; die Meldung ist für den Nutzer gedacht."""


def zielart(kind: str) -> str | None:
    return next((za for za, kinds in ZIELARTEN.items() if kind in kinds), None)


def field_name(target: str) -> str:
    """Ziel-Tag (wie ExifTool ihn liest) → Name für ``write_file``."""
    return {"Info:Title": "InfoTitle", "Info:DateTimeOriginal": "DateUTC"}.get(target, target.partition(":")[2])


def expected(za: str | None, value):
    """So liest ExifTool den geschriebenen Wert zurück (mehrere Werte: WAV und ID3 als ein Text)."""
    if za in ("riffinfo", "id3", "matroska") and isinstance(value, list):
        return "; ".join(_texts(value))
    return value


def problem(za: str | None, value) -> str | None:
    """Grund, warum das Ziel diesen Wert nicht aufnehmen kann (sonst None)."""
    if za == "riffinfo":
        try:
            _info_text("; ".join(_texts(value)))
        except TagWriteError as e:
            return str(e)
    return None


def _texts(value) -> list[str]:
    vals = value if isinstance(value, list) else [value]
    return [" ".join(str(v).split("\0")).strip() for v in vals if str(v).strip()]


# --- Vorbis-Kommentare --------------------------------------------------------------------------------


def _parse_comment(raw: bytes) -> tuple[bytes, list[bytes]]:
    """(Herstellerangabe, Einträge) eines Vorbis-Kommentars (ohne Kennung davor)."""
    try:
        n = struct.unpack_from("<I", raw, 0)[0]
        vendor, pos = raw[4:4 + n], 4 + n
        count = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        out = []
        for _ in range(count):
            k = struct.unpack_from("<I", raw, pos)[0]
            if pos + 4 + k > len(raw):
                raise struct.error
            out.append(raw[pos + 4:pos + 4 + k])
            pos += 4 + k
    except struct.error:
        raise TagWriteError("Der vorhandene Kommentarblock des Ziels ist beschädigt") from None
    if len(vendor) != n:
        raise TagWriteError("Der vorhandene Kommentarblock des Ziels ist beschädigt")
    return vendor, out


def _merge_comment(raw: bytes, values: dict[str, list[str]]) -> bytes:
    vendor, entries = _parse_comment(raw)
    names = {k.upper() for k in values}
    keep = [e for e in entries if e.partition(b"=")[0].decode("ascii", "replace").upper() not in names]
    for key, vals in values.items():
        keep += [f"{key}={v}".encode() for v in vals]
    return struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(keep)) + b"".join(
        struct.pack("<I", len(e)) + e for e in keep)


def _vorbis_values(fields: dict[str, object]) -> dict[str, list[str]]:
    """Name → neue Werte; ``None`` (Feld löschen) wird zu einer leeren Liste: alte Einträge fallen weg."""
    return {VORBIS[k]: [] if v is None else _texts(v) for k, v in fields.items() if v is None or _texts(v)}


def write_flac(data: bytes, fields: dict[str, object]) -> bytes:
    start, blocks, frames_start, _stop, _labels, _notes = flacblocks.scan(data)
    vals = _vorbis_values(fields)
    found = [b for b in blocks if b[0] == 4]
    old = data[found[0][1] + 4:found[0][2]] if found else b"\0" * 8
    new = _merge_comment(old, vals)
    if len(new) >= 1 << 24:
        raise TagWriteError("Die Kommentare sind zu groß für FLAC (höchstens 16 MiB)")
    parts: list[tuple[int, bytes]] = []
    for t, s, e in blocks:
        if t == 4:
            if s == found[0][1]:
                parts.append((4, new))
            continue  # weitere Kommentarblöcke (ungültig) fallen weg
        parts.append((t, data[s + 4:e]))
        if t == 0 and not found:
            parts.append((4, new))
    out = bytearray(data[:start] + flacblocks.SIG)
    for i, (t, body) in enumerate(parts):
        out += bytes([t | (0x80 if i == len(parts) - 1 else 0)]) + len(body).to_bytes(3, "big") + body
    return bytes(out) + data[frames_start:]


def write_ogg(data: bytes, fields: dict[str, object]) -> bytes:
    vals = _vorbis_values(fields)

    def comment(codec: str, packet: bytes) -> bytes:
        head = b"\x03vorbis" if codec == "Vorbis" else b"OpusTags"
        if not packet.startswith(head):
            raise TagWriteError("Der Kommentar-Kopf des Ziels ist beschädigt")
        body = packet[len(head):-1] if codec == "Vorbis" else packet[len(head):]
        return head + _merge_comment(body, vals) + (b"\x01" if codec == "Vorbis" else b"")

    out, _dropped = oggpages.rebuild(data, comment=comment)
    return out


# --- WAV: LIST/INFO -----------------------------------------------------------------------------------


def _info_text(text: str) -> bytes:
    try:
        raw = text.encode("cp1252")
    except UnicodeEncodeError:
        raise TagWriteError(f"„{text[:40]}“ enthält Zeichen, die WAV-Infos nicht speichern können") from None
    raw += b"\0"
    return raw


def write_wav(data: bytes, fields: dict[str, object]) -> bytes:
    form, chunks, end, notes = riffchunks.scan(data)
    if form != b"RIFF":
        raise TagWriteError("WAV-Dateien über 4 GB (RF64/BW64) werden als Ziel noch nicht unterstützt")
    if notes:
        raise TagWriteError("Die Tondaten des Ziels sind unvollständig (Datei abgeschnitten?)")
    new = {RIFF_INFO[k]: _info_text("; ".join(_texts(v))) for k, v in fields.items() if v is not None and _texts(v)}
    drop = {RIFF_INFO[k] for k, v in fields.items() if v is None}
    info_at = next((i for i, (cid, s, size, _e) in enumerate(chunks)
                    if cid == b"LIST" and data[s + 8:s + 12] == b"INFO"), None)
    subs: list[tuple[bytes, bytes]] = []
    if info_at is not None:
        _cid, s, size, _e = chunks[info_at]
        pos, stop = s + 12, s + 8 + size
        while pos + 8 <= stop:
            sid, n = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
            if pos + 8 + n > stop:
                raise TagWriteError("Der vorhandene INFO-Block des Ziels ist beschädigt")
            if sid not in new and sid not in drop:
                subs.append((sid, data[pos + 8:pos + 8 + n]))
            pos += 8 + n + (n & 1)
    subs += list(new.items())
    body = b"INFO" + b"".join(sid + struct.pack("<I", len(v)) + v + (b"\0" if len(v) & 1 else b"")
                              for sid, v in subs)
    info = b"LIST" + struct.pack("<I", len(body)) + body if subs else b""  # leer: INFO-Block fällt weg
    out = bytearray(b"WAVE")
    for i, (_cid, s, _size, e) in enumerate(chunks):
        out += info if i == info_at else data[s:e]
    if info_at is None:
        out += info
    tail = data[end:]
    if len(out) + len(tail) > 0xFFFFFFFF:
        raise TagWriteError("Die WAV-Datei würde zu groß")
    return b"RIFF" + struct.pack("<I", len(out)) + bytes(out) + tail


# --- MP3: ID3v2 ---------------------------------------------------------------------------------------


def _id3_frames(data: bytes) -> tuple[int, list[tuple[str, bytes, bytes]], int]:
    """(Hauptversion, [(Kennung, Flags, Inhalt)], Länge des alten Tags) eines ID3v2-Tags am Dateianfang."""
    if data[:3] != b"ID3":
        return 3, [], 0
    total = mpegaudio._id3v2_at(data, 0)
    major, flags = data[3], data[5]
    if major not in (3, 4):
        raise TagWriteError(f"ID3-Version 2.{major} wird als Ziel nicht unterstützt (nur 2.3 und 2.4)")
    if not total:
        raise TagWriteError("Der ID3-Tag des Ziels ist beschädigt")
    if flags & 0xC0:
        raise TagWriteError("ID3-Tag mit Unsynchronisation oder erweitertem Kopf wird als Ziel noch nicht unterstützt")
    if total > len(data):
        raise TagWriteError("Der ID3-Tag des Ziels ist abgeschnitten")
    end = 10 + mpegaudio._synchsafe(data[6:10])
    frames, pos = [], 10
    while pos + 10 <= end and data[pos]:
        fid, raw = data[pos:pos + 4], data[pos + 4:pos + 8]
        if major == 4:
            if any(c & 0x80 for c in raw):
                raise TagWriteError("Der ID3-Tag des Ziels ist beschädigt")
            size = mpegaudio._synchsafe(raw)
        else:
            size = struct.unpack(">I", raw)[0]
        if not all(48 <= c <= 57 or 65 <= c <= 90 for c in fid) or pos + 10 + size > end:
            raise TagWriteError("Der ID3-Tag des Ziels ist beschädigt")
        frames.append((fid.decode("ascii"), data[pos + 8:pos + 10], data[pos + 10:pos + 10 + size]))
        pos += 10 + size
    return major, frames, total


def _id3_text(major: int, text: str) -> bytes:
    if major == 4:
        return b"\x03" + text.encode("utf-8")
    try:
        return b"\x00" + text.encode("latin-1")
    except UnicodeEncodeError:
        return b"\x01" + text.encode("utf-16")  # mit BOM


def _id3_frame(major: int, fid: str, flags: bytes, body: bytes) -> bytes:
    n = len(body)
    size = bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F]) if major == 4 else \
        struct.pack(">I", n)
    return fid.encode("ascii") + size + flags + body


def _comm_desc_empty(body: bytes) -> bool:
    """COMM ohne Beschreibung (der „normale“ Kommentar; iTunNORM o. ä. haben eine)."""
    if len(body) < 5:
        return True
    enc, rest = body[0], body[4:]
    return rest.startswith(b"\0\0" if enc in (1, 2) else b"\0") or (enc == 1 and rest[2:4] == b"\0\0")


def write_mp3(data: bytes, fields: dict[str, object]) -> bytes:
    major, frames, old = _id3_frames(data)
    new: list[tuple[str, bytes]] = []
    drop: set[str] = set()
    for key, value in fields.items():
        if value is None:  # Feld löschen
            drop |= set(_ID3_DATES) if key == "RecordingTime" else {ID3[key]}
            continue
        text = "; ".join(_texts(value))
        if not text:
            continue
        if key == "RecordingTime":
            drop |= set(_ID3_DATES)
            if major == 4:
                new.append(("TDRC", _id3_text(4, text)))
            else:  # 2026-12-01T14:30:00 → TYER 2026, TDAT 0112, TIME 1430
                new += [("TYER", _id3_text(3, text[:4]))]
                if len(text) >= 10:
                    new.append(("TDAT", _id3_text(3, text[8:10] + text[5:7])))
                if len(text) >= 16:
                    new.append(("TIME", _id3_text(3, text[11:13] + text[14:16])))
            continue
        fid = ID3[key]
        drop.add(fid)
        if fid == "COMM":
            enc = _id3_text(major, text)
            term = b"\0\0" if enc[0] in (1, 2) else b"\0"
            bom = b"\xff\xfe" if enc[0] == 1 else b""
            new.append(("COMM", enc[:1] + b"eng" + bom + term + enc[1:]))  # „eng“: so zeigt ExifTool „Comment“
        else:
            new.append((fid, _id3_text(major, text)))
    kept = [(f, fl, b) for f, fl, b in frames
            if f not in drop or (f == "COMM" and not _comm_desc_empty(b))]
    body = b"".join(_id3_frame(major, f, fl, b) for f, fl, b in kept)
    body += b"".join(_id3_frame(major, f, b"\0\0", b) for f, b in new)
    if len(body) >= 1 << 28:
        raise TagWriteError("Der ID3-Tag würde zu groß")
    n = len(body)
    head = b"ID3" + bytes([major, 0, 0]) + bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])
    return head + body + data[old:]


_WRITERS = {"flac": write_flac, "ogg": write_ogg, "wav": write_wav, "mp3": write_mp3, "aac": write_mp3}


def update(data: bytes, kind: str, fields: dict[str, object]) -> bytes:
    """Neue Datei mit den Feldern (ExifTool-Name ohne Gruppe → Wert); der Ton bleibt unverändert."""
    fmt = audio._format(kind, data)
    if fmt not in _WRITERS:
        raise TagWriteError(f"In {fmt.upper()}-Dateien kann remmeta noch nicht schreiben")
    try:
        new = _WRITERS[fmt](data, fields)
        same = audio._payload(fmt, data) == audio._payload(fmt, new)
    except TagWriteError:
        raise
    except _ERRORS as e:
        raise TagWriteError(str(e)[:1].upper() + str(e)[1:]) from e
    if not same:
        raise TagWriteError("Interner Fehler: die Tondaten hätten sich verändert – nichts geschrieben")
    return new


def _write_matroska(src: Path, tmp: Path, fields: dict[str, object]) -> None:
    """MKV/WebM: stückweise (Videos sind groß); Bild und Ton werden danach verglichen."""
    values = {MATROSKA[k]: [] if v is None else ["; ".join(_texts(v))] for k, v in fields.items()
              if k in MATROSKA and (v is None or _texts(v))}
    ns = fields.get("DateUTC")
    title = "; ".join(_texts(fields["InfoTitle"])) if fields.get("InfoTitle") is not None else None
    remove = frozenset(k for k in ("DateUTC", "InfoTitle") if k in fields and fields[k] is None)
    with _mapped(src) as data:
        try:
            p = mkvelements.plan_tags(data, values, mkvelements.date_utc_ns(ns / 1e9) if ns is not None else None,
                                      title, remove)
            with open(tmp, "xb") as fh:
                p.write(data, fh)
            with _mapped(tmp) as new:
                same = mkvelements.signature(data) == mkvelements.signature(new)
        except mkvelements.MkvError as e:
            raise TagWriteError(str(e)[:1].upper() + str(e)[1:]) from e
    if not same:
        raise TagWriteError("Interner Fehler: Bild- oder Tondaten hätten sich verändert – nichts geschrieben")


def write_file(path: Path, kind: str, fields: dict[str, object]) -> None:
    """Felder atomar in ``path`` schreiben; Erstell- und Änderungszeit sowie Zugriffsrechte bleiben."""
    times = filetimes.read(path)
    tmp = path.with_name(f".{path.name}.remmeta-tmp")
    tmp.unlink(missing_ok=True)  # Rest eines abgebrochenen Laufs (eigener Name)
    try:
        if kind in ZIELARTEN["matroska"]:
            _write_matroska(path, tmp, fields)
        else:
            new = update(path.read_bytes(), kind, fields)
            with open(tmp, "xb") as fh:
                fh.write(new)
            progress.advance(len(new))
        if os.name != "nt":
            shutil.copymode(path, tmp)
        filetimes.set_times(tmp, created=times.created if filetimes.can_set_created() else None,
                            modified=times.modified)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
