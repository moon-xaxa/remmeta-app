"""Matroska/WebM (EBML) in reinem Python neu aufbauen: MKV, MKA, WebM (PLAN.md 5.3, M3b2).

Grund: ffmpeg wird von Smart App Control blockiert (PLAN.md Abschnitt 11 Punkt 14). Aufbau einer Matroska-Datei:
EBML-Kopf (Dateityp), dann ein ``Segment`` mit ``SeekHead`` (Inhaltsverzeichnis), ``Info`` (Dauer, Zeitbasis,
Titel, Datum, Programm), ``Tracks`` (Spurbeschreibung), ``Cluster`` (die eigentlichen Bild- und Tondaten in Blöcken),
``Cues`` (Sprungmarken), ``Chapters``, ``Tags`` und ``Attachments``. Positionen in ``SeekHead`` und ``Cues`` zählen
ab dem Beginn der Segment-Daten.

Vorgehen (Positivliste statt Negativliste):
- EBML-Kopf nur mit den Pflichtangaben (Version, Dateityp); Füllbereiche (``Void``) und Prüfsummen (``CRC-32``)
  fallen überall weg (Prüfsummen stimmen nach dem Umbau nicht mehr, sie sind freiwillig).
- Im Segment bleiben nur ``Info``, ``Tracks``, ``Cluster`` und ``Cues``; ``SeekHead`` wird neu geschrieben. Weg:
  ``Tags`` (Titel, Datum, Encoder, Kommentare), ``Attachments`` (Schriften, Cover), ``Chapters``, Unbekanntes.
- ``Info`` nur mit Zeitbasis und Dauer; ``MuxingApp``/``WritingApp`` (Pflichtfelder) bleiben, aber leer. Weg:
  ``Title``, ``DateUTC``, Segment-Kennung und Verweise auf andere Dateien (UUIDs, Dateinamen).
- ``Tracks``: es bleiben Bild-, Ton- und Untertitelspuren (Untertitel sind Inhalt) mit allen Angaben, die das
  Abspielen braucht; Spur- und Codec-Namen fallen weg. Andere Spuren (Metadaten, Logo, Steuerung) samt ihren Blöcken.
  Im Kopf von ASS/SSA-Untertiteln fallen Namen, Pfade, Kommentare und Aegisub-Projektdaten weg (``ass_header``).
- ``Cluster``: Zeitstempel und Blöcke der übrigen Spuren bleiben Byte für Byte; weg sind Blöcke entfernter oder
  unbekannter Spuren, ``Position``/``PrevSize`` (freiwillig, würden nicht mehr stimmen), Füllbereiche, Unbekanntes.
- ``Cues``: Cluster-Positionen neu berechnet; Einträge zu entfernten Spuren oder Clustern fallen weg.

Elemente unbekannter Größe (Live-Aufnahmen, z. B. WebM aus dem Browser) werden mit fester Größe geschrieben.
Positionen in ``SeekHead`` und ``Cues`` werden immer mit 8 Bytes geschrieben; so hängen die Größen nicht von den
Positionen ab, und ein zweiter Durchlauf ergibt genau dieselbe Datei.

``plan`` liefert nur den Bauplan (neue Teile plus Bereiche des Originals, ``mp4boxes.Plan``); geschrieben wird
stückweise, damit auch große Videos nicht ganz in den Speicher müssen.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import progress
from .mp4boxes import Plan, telemetry, telemetry_note


class MkvError(ValueError):
    pass


class _Trunc(Exception):
    """Element-Kopf reicht über das Ende."""


# Element-IDs (Matroska-Spezifikation, RFC 9559)
EBML, SEGMENT = 0x1A45DFA3, 0x18538067
SEEKHEAD, INFO, TRACKS, CLUSTER, CUES = 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B
CHAPTERS, TAGS, ATTACHMENTS = 0x1043A770, 0x1254C367, 0x1941A469
VOID, CRC32 = 0xEC, 0xBF
SEEK, SEEKID, SEEKPOS = 0x4DBB, 0x53AB, 0x53AC
TIMESTAMPSCALE, DURATION, MUXINGAPP, WRITINGAPP, DATEUTC, TITLE = 0x2AD7B1, 0x4489, 0x4D80, 0x5741, 0x4461, 0x7BA9
TRACKENTRY, TRACKNUMBER, TRACKTYPE, NAME, CODECNAME = 0xAE, 0xD7, 0x83, 0x536E, 0x258688
CODECID, CODECPRIVATE, VIDEO, AUDIO, CONTENTENCODINGS = 0x86, 0x63A2, 0xE0, 0xE1, 0x6D80
TIMESTAMP, SIMPLEBLOCK, BLOCKGROUP, BLOCK = 0xE7, 0xA3, 0xA0, 0xA1
CUEPOINT, CUETIME, CUETRACKPOS, CUETRACK, CUECLUSTER, CUEREL = 0xBB, 0xB3, 0xB7, 0xF7, 0xF1, 0xF0
ATTACHEDFILE = 0x61A7

_EBML_KEEP = {0x4286, 0x42F7, 0x42F2, 0x42F3, 0x4282, 0x4287, 0x4285, 0x4281}
_INFO_KEEP = {TIMESTAMPSCALE, DURATION}
_INFO_LABELS = {
    TITLE: "Titel (Title)", DATEUTC: "Erstellzeit (DateUTC)", 0x73A4: "Segment-Kennung (SegmentUUID)",
    0x7384: "Dateiname (SegmentFilename)", 0x3CB923: "Verweis auf vorige Datei (PrevUUID)",
    0x3C83AB: "Verweis auf vorige Datei (PrevFilename)", 0x3EB923: "Verweis auf nächste Datei (NextUUID)",
    0x3E83BB: "Verweis auf nächste Datei (NextFilename)", 0x4444: "Dateifamilie (SegmentFamily)",
    0x6924: "Kapitel-Zuordnung (ChapterTranslate)",
}
_TRACK_KEEP = {TRACKNUMBER, 0x73C5, TRACKTYPE, 0xB9, 0x88, 0x55AA, 0x55AB, 0x55AC, 0x55AD, 0x55AE, 0x55AF, 0x9C,
               0x6DE7, 0x6DF8, 0x23E383, 0x234E7A, 0x23314F, 0x55EE, 0x41E4, 0x22B59C, 0x22B59D, CODECID,
               CODECPRIVATE, 0xAA, 0x6FAB, 0x56AA, 0x56BB, VIDEO, AUDIO, 0xE2, CONTENTENCODINGS}
_TRACK_RAW = {0x41E4, 0xE2, CONTENTENCODINGS}  # technische Unterbäume, unverändert übernommen
_VIDEO_KEEP = {0x9A, 0x9D, 0x53B8, 0x53C0, 0x53B9, 0xB0, 0xBA, 0x54AA, 0x54BB, 0x54CC, 0x54DD, 0x54B0, 0x54BA,
               0x54B2, 0x54B3, 0x2EB524, 0x2FB523, 0x2383E3, 0x55B0, 0x7670}
_AUDIO_KEEP = {0xB5, 0x78B5, 0x9F, 0x7D7B, 0x6264, 0x52F1}
_TRACK_LABELS = {NAME: "Spurnamen", CODECNAME: "Codec-Namen", 0x7446: "Verweise auf Anhänge",
                 0x6624: "Kapitel-Zuordnungen der Spuren", 0x3A9697: "Codec-Einstellungen",
                 0x3B4040: "Codec-Webadressen", 0x26B240: "Codec-Webadressen"}
_KEEP_TYPES = {1: "Bild", 2: "Ton", 3: "Bild und Ton", 0x11: "Untertitel"}
_DROP_TYPES = {0x10: "Logo", 0x12: "Schaltflächen", 0x20: "Steuerdaten", 0x21: "Metadaten"}
_CLUSTER_CHILD = {TIMESTAMP, 0x5854, 0xA7, 0xAB, SIMPLEBLOCK, BLOCKGROUP, 0xAF, VOID, CRC32}
_GROUP_KEEP = {BLOCK, 0x75A1, 0x9B, 0xFA, 0xFB, 0xA4, 0x75A2}
_SEGMENT_LABELS = {TAGS: "Tags (Titel, Datum, Encoder, Kommentare …)", CHAPTERS: "Kapitel (Chapters)"}
_ASS_CODECS = {b"S_TEXT/ASS", b"S_TEXT/SSA", b"S_ASS", b"S_SSA"}
# Kopf von ASS/SSA-Untertiteln (CodecPrivate): Namen der Bearbeiter, Pfade zu Video-/Audiodateien (oft mit
# Benutzernamen), Kommentare des Programms und Aegisub-Projektdaten. Für das Abspielen nötig sind nur Titel,
# Auflösung, Stile und Formatangaben.
_ASS_DROP = re.compile(rb"^\s*(;|!:|Original (Script|Translation|Editing|Timing)\s*:|Synch Point\s*:|"
                       rb"Script Updated By\s*:|Update Details\s*:|(Video|Audio|Keyframes) File\s*:|"
                       rb"Last Style Storage\s*:|Video (Zoom|Position|Aspect Ratio|Zoom Percent)\s*:|"
                       rb"Scroll Position\s*:|Active Line\s*:|Automation Scripts\s*:)", re.I)
_ASS_GARBAGE = {b"[aegisub project garbage]", b"[aegisub extradata]"}


def ass_header(raw: bytes) -> bytes:
    """ASS/SSA-Kopf ohne Namen, Pfade, Kommentare und Aegisub-Projektdaten (wiederholt angewandt: gleich)."""
    out, skip = [], False
    for line in raw.split(b"\n"):
        head = line.strip().lower()
        if head.startswith(b"["):
            skip = head in _ASS_GARBAGE
        if skip or _ASS_DROP.match(line):
            continue
        out.append(line)
    return b"\n".join(out)


@dataclass(slots=True)
class El:
    id: int
    start: int  # Beginn des Kopfes
    data: int  # Beginn der Nutzdaten
    end: int
    cut: bool = False  # reicht über das Dateiende hinaus (abgeschnitten)


# Länge einer EBML-Zahl aus dem ersten Byte (Anzahl führender Nullbits + 1); 0 = ungültig
_LEN = bytes([0] + [8 - n.bit_length() + 1 for n in range(1, 256)])


def _vint(data, pos: int, end: int, marker: bool, maxlen: int = 8) -> tuple[int, int]:
    """(Wert, neue Position); Wert -1 = „unbekannte Größe“."""
    if pos >= end:
        raise _Trunc
    first = data[pos]
    n = _LEN[first]
    if not n or n > maxlen:
        raise MkvError(f"Datei beschädigt (ungültiges Element bei Byte {pos})")
    if n == 1:
        if marker:
            return first, pos + 1
        return (-1 if first == 0xFF else first & 0x7F), pos + 1
    if pos + n > end:
        raise _Trunc
    value = int.from_bytes(data[pos:pos + n], "big")
    if marker:
        return value, pos + n
    all_ones = (1 << (7 * n)) - 1
    value &= all_ones
    return (-1 if value == all_ones else value), pos + n


JUNK = -1  # Pseudo-Element: unlesbare Bytes, beim Lesen des Segments übersprungen
_LEVEL1 = frozenset({SEEKHEAD, INFO, TRACKS, CLUSTER, CUES, CHAPTERS, TAGS, ATTACHMENTS})
_LEVEL1_BYTES = [i.to_bytes(4, "big") for i in _LEVEL1]
# erlaubte Kinder der Elemente, die in Live-Aufnahmen ohne Größe vorkommen (Chrome/libwebm: auch Cues und CuePoint)
_KIDS = {
    CLUSTER: _CLUSTER_CHILD,
    CUES: frozenset({CUEPOINT, VOID, CRC32}),
    CUEPOINT: frozenset({CUETIME, CUETRACKPOS, VOID, CRC32}),
    CUETRACKPOS: frozenset({CUETRACK, CUECLUSTER, CUEREL, 0xB2, 0x5378, 0xEA, 0xDB, VOID, CRC32}),
    TRACKS: frozenset({TRACKENTRY, VOID, CRC32}),
}


def _unknown_until(eid: int, up: Callable[[int], bool] | None) -> Callable[[int], bool]:
    """Wo endet ein Element unbekannter Größe? Am ersten Element, das kein Kind sein kann (RFC 8794, 6.2)."""
    if eid == SEGMENT:
        return lambda i: i in (EBML, SEGMENT)
    if eid in _KIDS:
        allowed = _KIDS[eid]
        return lambda i: i not in allowed
    return lambda i: i == eid or i in _LEVEL1 or i in (EBML, SEGMENT) or (up is not None and up(i))


def _resync(data, pos: int, end: int) -> int:
    """Nächste Kennung eines Hauptelements (Cluster, Cues …) hinter ``pos`` – wie Player nach einem Fehler."""
    best = end
    for pat in _LEVEL1_BYTES:
        i = data.find(pat, pos + 1, best)
        if i >= 0:
            best = i
    return best


def _children(data, start: int, end: int, until: Callable[[int], bool] | None = None,
              file_end: int | None = None, *, resync: bool = False, lenient: bool = False) -> tuple[list[El], int]:
    """Kind-Elemente in [start, end). ``until``: bei dieser ID endet ein Element unbekannter Größe.
    ``resync``: unlesbare Stellen bis zum nächsten Hauptelement überspringen (als ``JUNK``); ``lenient``: an einer
    unlesbaren Stelle aufhören statt abzubrechen. (Liste, Position nach dem letzten lesbaren Element)."""
    out: list[El] = []
    pos = start
    file_end = len(data) if file_end is None else file_end
    while pos < end:
        try:
            try:
                eid, p = _vint(data, pos, end, True, 4)
                if until is not None and until(eid):
                    break
                size, p = _vint(data, p, end, False)
            except _Trunc:
                if end == file_end:
                    break  # abgeschnittener Kopf am Dateiende
                raise MkvError(f"Datei beschädigt (unvollständiges Element bei Byte {pos})") from None
            if size < 0:
                _, stop = _children(data, p, end, _unknown_until(eid, until), file_end, resync=eid == SEGMENT)
                el = El(eid, pos, p, stop)
            else:
                el = El(eid, pos, p, p + size)
                if el.end > end:
                    if end != file_end:
                        raise MkvError(f"Datei beschädigt (Element 0x{eid:X} bei Byte {pos} ragt über sein "
                                       "Elternelement hinaus)")
                    el.end, el.cut = end, True
        except MkvError:
            if lenient:
                break
            if not resync:
                raise
            nxt = _resync(data, pos, end)
            out.append(El(JUNK, pos, pos, nxt))
            pos = nxt
            continue
        out.append(el)
        pos = el.end
    return out, pos


def _uint(data, el: El) -> int:
    n = el.end - el.data
    if n > 8 or el.cut:
        raise MkvError(f"Zahl in Element 0x{el.id:X} ist ungültig")
    return int.from_bytes(bytes(data[el.data:el.end]), "big")


def enc_id(eid: int) -> bytes:
    return eid.to_bytes((eid.bit_length() + 7) // 8, "big")


def enc_size(n: int) -> bytes:
    for k in range(1, 9):
        if n < (1 << (7 * k)) - 1:
            return (n | (1 << (7 * k))).to_bytes(k, "big")
    raise MkvError("Element zu groß")


def _el(eid: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return enc_id(eid) + enc_size(len(body)) + body


def _u64(eid: int, value: int) -> bytes:
    return _el(eid, value.to_bytes(8, "big"))


Part = bytes | tuple[int, int]


def _plen(parts: list[Part]) -> int:
    return sum(len(p) if isinstance(p, bytes) else p[1] for p in parts)


def _add(parts: list[Part], p: Part) -> None:
    """Anhängen, direkt anschließende Bereiche des Originals zusammenfassen."""
    if isinstance(p, tuple) and parts and isinstance(parts[-1], tuple) and sum(parts[-1]) == p[0]:
        parts[-1] = (parts[-1][0], parts[-1][1] + p[1])
    elif not isinstance(p, bytes) or p:
        parts.append(p)


@dataclass
class Track:
    number: int
    type: int
    el: El
    keep: bool


@dataclass
class Segment:
    el: El  # Segment selbst
    children: list[El]
    junk: int  # unlesbare Bytes am Ende
    info: El | None = None
    tracks: dict[int, Track] = field(default_factory=dict)
    tracks_el: El | None = None


class File:
    """Gelesene Datei: EBML-Kopf, Segmente, Spuren."""

    def __init__(self, data) -> None:
        self.data = data
        n = len(data)
        # oben nur Dateikopf, Segmente und Füllbereiche; alles ab dem ersten anderen Element gilt als angehängt
        self.top, end = _children(data, 0, n, lambda i: i not in (EBML, SEGMENT, VOID, CRC32))
        self.tail = n - end
        if not self.top or self.top[0].id != EBML:
            raise MkvError("kein Matroska-Dateikopf (EBML) am Dateianfang")
        self.head = self.top[0]
        if self.head.cut:
            raise MkvError("der Dateikopf ist abgeschnitten")
        self.cut = any(e.cut for e in self.top)
        self.segments: list[Segment] = []
        for el in self.top:
            if el.id != SEGMENT:
                continue
            kids, stop = _children(data, el.data, el.end, None, resync=True)
            seg = Segment(el, kids, el.end - stop)
            self.cut = self.cut or any(k.cut for k in kids) or (el.cut and stop < el.end)
            for k in kids:
                if k.id == INFO and seg.info is None:
                    seg.info = k
                elif k.id == TRACKS:
                    if seg.tracks_el is not None:
                        raise MkvError("mehrere Spurlisten (Tracks) in einem Segment")
                    seg.tracks_el = k
            if seg.info is None or seg.tracks_el is None:
                raise MkvError("Segment-Angaben (Info) oder Spurliste (Tracks) fehlen – Datei abgeschnitten?")
            if seg.info.cut or seg.tracks_el.cut:
                raise MkvError("Segment-Angaben oder Spurliste sind abgeschnitten")
            self._tracks(seg)
            self.segments.append(seg)
        if not self.segments:
            raise MkvError("kein Segment gefunden")
        if not any(t.keep for s in self.segments for t in s.tracks.values()):
            raise MkvError("keine Bild-, Ton- oder Untertitelspur gefunden")

    def _tracks(self, seg: Segment) -> None:
        d = self.data
        entries, _ = _children(d, seg.tracks_el.data, seg.tracks_el.end)
        for e in entries:
            if e.id != TRACKENTRY:
                continue
            kids, _ = _children(d, e.data, e.end)
            num = next((_uint(d, k) for k in kids if k.id == TRACKNUMBER), 0)
            typ = next((_uint(d, k) for k in kids if k.id == TRACKTYPE), 0)
            if not num:
                raise MkvError("Spur ohne Nummer (TrackNumber)")
            if num in seg.tracks:
                raise MkvError(f"Spurnummer {num} doppelt vergeben")
            seg.tracks[num] = Track(num, typ, e, typ in _KEEP_TYPES)

    def blocks(self, cluster: El) -> tuple[list[tuple[El, int | None, list[El] | None]], int]:
        """(je Kind eines Clusters: (Element, Spurnummer oder None, Kinder einer BlockGroup oder None),
        unlesbare Bytes am Ende des Clusters). Nach einer unlesbaren Stelle geht es erst im nächsten Cluster weiter
        (wie in Playern); eine unlesbare BlockGroup zählt als Block ohne Spur."""
        d = self.data
        kids, stop = _children(d, cluster.data, cluster.end, None, lenient=True)
        damaged = 0 if cluster.cut else cluster.end - stop
        out = []
        for k in kids:
            if k.id == SIMPLEBLOCK:
                out.append((k, _block_track(d, k), None))
            elif k.id == BLOCKGROUP:
                sub, s_stop = _children(d, k.data, k.end, lenient=True) if not k.cut else ([], k.end)
                blk = next((s for s in sub if s.id == BLOCK), None)
                if s_stop < k.end:
                    damaged += k.end - k.start
                    blk = None
                out.append((k, _block_track(d, blk) if blk is not None else None, sub))
            else:
                out.append((k, None, None))
        return out, damaged


def _codec(data, kids: list[El]) -> bytes:
    return next((bytes(data[k.data:k.end]).rstrip(b"\0") for k in kids if k.id == CODECID), b"")


def _block_track(data, el: El) -> int | None:
    if el.cut:
        return None
    try:
        num, p = _vint(data, el.data, el.end, False)
    except (_Trunc, MkvError):
        return None
    return num if num > 0 and p + 3 <= el.end else None


class _Builder:
    def __init__(self, f: File) -> None:
        self.f = f
        self.d = f.data
        self.removed: list[str] = []
        self.counts: Counter[str] = Counter()
        self.void = 0
        self.damaged = 0  # übersprungene unlesbare Bytes
        self.subs: dict[int, list[bytes]] = {}  # erste Blöcke der Untertitelspuren (Ort/Uhrzeit im Text?)

    def note_drop(self, el: El, where: str) -> None:
        if el.id == CRC32:
            return
        if el.id == VOID:
            self.void += el.end - el.start
        elif el.id == JUNK:
            self.damaged += el.end - el.start
        else:
            self.removed.append(f"Unbekanntes Element (0x{el.id:X} in {where}, {el.end - el.start} Bytes)")

    def raw(self, el: El) -> bytes:
        return bytes(self.d[el.start:el.end])

    def filtered(self, el: El, keep: set[int], where: str, labels: dict[int, str] | None = None,
                 raw: set[int] = frozenset()) -> bytes:
        """Element mit den Kindern aus ``keep`` neu schreiben (Kinder unverändert)."""
        kids, stop = _children(self.d, el.data, el.end)
        parts = []
        for k in kids:
            if k.id in keep:
                parts.append(self.raw(k))
            elif labels and k.id in labels:
                self.counts[labels[k.id]] += 1
            else:
                self.note_drop(k, where)
        if stop < el.end and any(self.d[stop:el.end]):
            self.removed.append(f"Unlesbare Daten ({where}, {el.end - stop} Bytes)")
        return _el(el.id, *parts)

    def ebml_head(self) -> bytes:
        return self.filtered(self.f.head, _EBML_KEEP, "Dateikopf")

    def info(self, el: El) -> bytes:
        d = self.d
        kids, _ = _children(d, el.data, el.end)
        parts, apps = [], {MUXINGAPP: False, WRITINGAPP: False}
        for k in kids:
            if k.id in _INFO_KEEP:
                parts.append(self.raw(k))
            elif k.id in apps:
                if not apps[k.id]:
                    apps[k.id] = True
                    parts.append(_el(k.id))
                if any(d[k.data:k.end]):
                    self.removed.append("Muxing-Programm (MuxingApp)" if k.id == MUXINGAPP
                                        else "Schreibprogramm (WritingApp)")
            elif k.id in _INFO_LABELS:
                self.removed.append(_INFO_LABELS[k.id])
            else:
                self.note_drop(k, "Info")
        parts += [_el(i) for i, seen in apps.items() if not seen]  # Pflichtfelder, leer
        return _el(INFO, *parts)

    def tracks(self, seg: Segment) -> bytes:
        parts = []
        for t in seg.tracks.values():
            if not t.keep:
                kind = _DROP_TYPES.get(t.type, f"Typ {t.type}")
                self.removed.append(f"Spur {t.number}: {kind}-Spur")
                continue
            kids, _ = _children(self.d, t.el.data, t.el.end)
            ass = _codec(self.d, kids) in _ASS_CODECS
            sub = []
            for k in kids:
                if k.id == CODECPRIVATE and ass:
                    raw = bytes(self.d[k.data:k.end])
                    if (new := ass_header(raw)) != raw:
                        self.counts["Namen, Pfade und Kommentare im Untertitel-Kopf (ASS)"] += 1
                    sub.append(_el(CODECPRIVATE, new))
                elif k.id == VIDEO:
                    sub.append(self.filtered(k, _VIDEO_KEEP, "Video-Angaben"))
                elif k.id == AUDIO:
                    sub.append(self.filtered(k, _AUDIO_KEEP, "Ton-Angaben"))
                elif k.id in _TRACK_KEEP:
                    sub.append(self.raw(k))
                elif k.id in _TRACK_LABELS:
                    self.counts[_TRACK_LABELS[k.id]] += 1
                else:
                    self.note_drop(k, f"Spur {t.number}")
            parts.append(_el(TRACKENTRY, *sub))
        for e in _children(self.d, seg.tracks_el.data, seg.tracks_el.end)[0]:
            if e.id != TRACKENTRY:
                self.note_drop(e, "Tracks")
        return _el(TRACKS, *parts)

    def cluster(self, seg: Segment, cl: El, rel_wanted: set[int]) -> tuple[list[Part], dict[int, int]] | None:
        """(Teile ohne Kopf, alte → neue Position der gesuchten Blöcke) oder None, wenn kein Block bleibt."""
        body: list[Part] = []
        rel: dict[int, int] = {}
        pos = 0
        blocks = 0
        items, damaged = self.f.blocks(cl)
        self.damaged += damaged
        for k, track, sub in items:
            if k.id == TIMESTAMP:
                piece: list[Part] = [(k.start, k.end - k.start)]
            elif k.id in (SIMPLEBLOCK, BLOCKGROUP):
                t = seg.tracks.get(track) if track is not None else None
                if k.cut:
                    self.counts["abgeschnittene Blöcke am Dateiende"] += 1
                    continue
                if t is None:
                    self.counts["Blöcke ohne gültige Spur"] += 1
                    continue
                if not t.keep:
                    self.counts[f"Blöcke der entfernten Spur {t.number}"] += 1
                    continue
                if t.type == 0x11 and len(seen := self.subs.setdefault(t.number, [])) < 20:
                    blk = k if sub is None else next((x for x in sub if x.id == BLOCK), k)
                    seen.append(bytes(self.d[blk.data:min(blk.end, blk.data + 4096)]))
                if sub is not None and any(s.id not in _GROUP_KEEP for s in sub):
                    inner: list[Part] = []
                    for s in sub:
                        if s.id in _GROUP_KEEP:
                            _add(inner, (s.start, s.end - s.start))
                        else:
                            self.note_drop(s, "BlockGroup")
                    piece = [enc_id(BLOCKGROUP) + enc_size(_plen(inner)), *inner]
                else:
                    piece = [(k.start, k.end - k.start)]
                blocks += 1
            else:
                if k.id not in (0x5854, 0xA7, 0xAB):  # SilentTracks, Position, PrevSize: stillschweigend
                    self.note_drop(k, "Cluster")
                continue
            if k.start - cl.data in rel_wanted:
                rel[k.start - cl.data] = pos
            for p in piece:
                _add(body, p)
            pos += _plen(piece)
        return (body, rel) if blocks else None

    def cues(self, seg: Segment, el: El, cluster_pos: Callable[[int], int | None],
             rel_pos: Callable[[int, int], int | None]) -> bytes:
        d = self.d
        points = []
        for cp in _children(d, el.data, el.end)[0]:
            if cp.id != CUEPOINT:
                continue
            time, tps = None, []
            for k in _children(d, cp.data, cp.end)[0]:
                if k.id == CUETIME:
                    time = self.raw(k)
                elif k.id == CUETRACKPOS:
                    tps.append(k)
            out = []
            for tp in tps:
                kids = _children(d, tp.data, tp.end)[0]
                track = next((_uint(d, k) for k in kids if k.id == CUETRACK), None)
                cpos = next((_uint(d, k) for k in kids if k.id == CUECLUSTER), None)
                t = seg.tracks.get(track) if track is not None else None
                if t is None or not t.keep or cpos is None or (new := cluster_pos(cpos)) is None:
                    continue
                sub = []
                for k in kids:
                    if k.id in (CUETRACK, 0xB2):  # Spur, Dauer
                        sub.append(self.raw(k))
                    elif k.id == CUECLUSTER:
                        sub.append(_u64(CUECLUSTER, new))
                    elif k.id == CUEREL and (r := rel_pos(cpos, _uint(d, k))) is not None:
                        sub.append(_u64(CUEREL, r))
                out.append(_el(CUETRACKPOS, *sub))
            if time is not None and out:
                points.append(_el(CUEPOINT, time, *out))
        return _el(CUES, *points) if points else b""

    def rel_wanted(self, seg: Segment) -> dict[int, set[int]]:
        """Cluster-Position → Block-Positionen, auf die die Cues zeigen (CueRelativePosition)."""
        d = self.d
        out: dict[int, set[int]] = {}
        for el in seg.children:
            if el.id != CUES or el.cut:
                continue
            for cp in _children(d, el.data, el.end)[0]:
                if cp.id != CUEPOINT:  # CRC-32, Void: keine Kinder
                    continue
                for tp in (k for k in _children(d, cp.data, cp.end)[0] if k.id == CUETRACKPOS):
                    kids = _children(d, tp.data, tp.end)[0]
                    c = next((_uint(d, k) for k in kids if k.id == CUECLUSTER), None)
                    r = next((_uint(d, k) for k in kids if k.id == CUEREL), None)
                    if c is not None and r is not None:
                        out.setdefault(c, set()).add(r)
        return out


def _seekhead(entries: list[tuple[int, int]]) -> bytes:
    return _el(SEEKHEAD, *(_el(SEEK, _el(SEEKID, enc_id(i)), _u64(SEEKPOS, p)) for i, p in entries))


def _segment(b: _Builder, seg: Segment) -> list[Part]:
    d = b.d
    wanted = b.rel_wanted(seg)
    items: list[tuple[int, list[Part], El]] = []  # (ID, Teile, Original)
    rels: dict[int, dict[int, int]] = {}
    attachments = 0
    for el in seg.children:
        if el.id == INFO:
            if el is seg.info:
                items.append((INFO, [b.info(el)], el))
            else:
                b.removed.append("Weitere Segment-Angaben (Info)")
        elif el.id == TRACKS:
            items.append((TRACKS, [b.tracks(seg)], el))
        elif el.id == CLUSTER:
            res = b.cluster(seg, el, wanted.get(el.start - seg.el.data, set()))
            if res is not None:
                body, rel = res
                rels[el.start - seg.el.data] = rel
                items.append((CLUSTER, [enc_id(CLUSTER) + enc_size(_plen(body)), *body], el))
        elif el.id == CUES:
            if el.cut:
                b.counts["abgeschnittene Sprungmarken (Cues)"] += 1
            else:
                items.append((CUES, [], el))  # Inhalt erst nach der Platzverteilung
        elif el.id == SEEKHEAD:
            pass  # wird neu geschrieben
        elif el.id == ATTACHMENTS:
            attachments += sum(1 for k in _children(d, el.data, el.end)[0] if k.id == ATTACHEDFILE) if not el.cut else 1
        elif el.id in _SEGMENT_LABELS:
            b.removed.append(_SEGMENT_LABELS[el.id])
        else:
            b.note_drop(el, "Segment")
    if attachments:
        b.removed.append(f"Anhänge (Attachments: {attachments} Datei{'en' if attachments != 1 else ''}, "
                         "z. B. Schriften oder Cover)")
    if seg.junk and any(d[seg.el.end - seg.junk:seg.el.end]):
        b.removed.append(f"Unlesbare Daten (Segment, {seg.junk} Bytes)")

    # Platz verteilen: Größen hängen nicht von Positionen ab (Positionen immer 8 Bytes). Erst die Cues mit
    # vorläufigen Positionen bauen (nur ihre Länge zählt), dann die Lage aller Elemente, dann endgültig.
    old_new: dict[int, int] = dict.fromkeys(rels, 0)

    def cluster_pos(old: int) -> int | None:
        return old_new.get(old)

    def rel_pos(old: int, r: int) -> int | None:
        return rels.get(old, {}).get(r)

    def build_cues() -> None:
        for i, (eid, _parts, el) in enumerate(items):
            if eid == CUES:
                items[i] = (eid, [b.cues(seg, el, cluster_pos, rel_pos)], el)

    build_cues()
    firsts: dict[int, int] = {}
    pos = 0
    for eid, parts, el in items:
        if eid == CLUSTER:
            old_new[el.start - seg.el.data] = pos
        if eid in (INFO, TRACKS, CUES) and eid not in firsts and _plen(parts):
            firsts[eid] = pos
        pos += _plen(parts)
    head_len = len(_seekhead([(eid, 0) for eid in firsts]))
    old_new = {k: v + head_len for k, v in old_new.items()}
    before = [_plen(p) for _e, p, _x in items]
    build_cues()
    if [_plen(p) for _e, p, _x in items] != before:
        raise MkvError("interner Fehler beim Neuschreiben der Sprungmarken (Cues)")
    body: list[Part] = [_seekhead([(eid, p + head_len) for eid, p in sorted(firsts.items(), key=lambda x: x[1])])]
    for _eid, parts, _el_ in items:
        for p in parts:
            _add(body, p)
    return [enc_id(SEGMENT) + enc_size(_plen(body)), *body]


def plan(data) -> Plan:
    f = File(data)
    b = _Builder(f)
    parts: list[Part] = [b.ebml_head()]
    for el in f.top[1:]:
        if el.id != SEGMENT:
            b.note_drop(el, "Datei")
    for seg in f.segments:
        for p in _segment(b, seg):
            _add(parts, p)
    many = Counter(b.removed)  # mehrere Segmente oder Cluster: gleiche Einträge einmal mit Anzahl
    removed = [x if many[x] == 1 else f"{x} ({many[x]}×)" for x in dict.fromkeys(b.removed)]
    removed += [f"{label} ({n})" for label, n in b.counts.items() if not label.startswith("abgeschnittene")]
    if b.void:
        removed.append(f"Füllbereiche (Void, {b.void} Bytes)")
    if f.tail:
        removed.append(f"Daten hinter dem letzten Element ({f.tail} Bytes)")
    notes = []
    if tele := sorted(n for n, xs in b.subs.items() if telemetry(xs)):
        notes.append(telemetry_note(tele))
    if b.damaged:
        notes.append(f"Die Datei hat beschädigte Stellen ({b.damaged} Bytes); sie wurden wie in Playern übersprungen "
                     "(dort fehlen ein paar Bilder oder Töne).")
    if f.cut or b.counts["abgeschnittene Blöcke am Dateiende"] or b.counts["abgeschnittene Sprungmarken (Cues)"]:
        notes.append("Die Datei scheint abgeschnitten (z. B. Aufnahme abgebrochen); übernommen wurde, was vollständig "
                     "da ist.")
    return Plan(parts, removed, notes)


def rebuild(data) -> tuple[bytes, list[str], list[str]]:
    """(bereinigte Datei, Liste des Entfernten, Hinweise) – für kleine Dateien im Speicher."""
    import io
    p = plan(data)
    out = io.BytesIO()
    p.write(data, out)
    return out.getvalue(), p.removed, p.notes


def signature(data) -> list[str]:
    """Prüfsummen der übrigen Spuren: Kodierung und alle Blöcke (samt Cluster-Zeitstempel) in Dateireihenfolge."""
    f = File(data)
    d = f.data
    out = []
    for seg in f.segments:
        hashes = {}
        info = _children(d, seg.info.data, seg.info.end)[0]
        scale = next((bytes(d[k.data:k.end]) for k in info if k.id == TIMESTAMPSCALE), b"")
        for t in seg.tracks.values():
            if not t.keep:
                continue
            h = hashlib.sha256(scale)
            kids = _children(d, t.el.data, t.el.end)[0]
            ass = _codec(d, kids) in _ASS_CODECS
            for k in kids:
                if k.id in (TRACKNUMBER, TRACKTYPE, CODECID, CODECPRIVATE, CONTENTENCODINGS, 0x56AA, 0x56BB,
                            0x23E383):
                    part = bytes(d[k.data:k.end])
                    if k.id == CODECPRIVATE and ass:  # Kopf ohne Namen und Pfade (wird beim Bereinigen gekürzt)
                        part = ass_header(part)
                    h.update(k.id.to_bytes(4, "big") + len(part).to_bytes(8, "big") + part)
            hashes[t.number] = h
        for cl in (c for c in seg.children if c.id == CLUSTER):
            ts = b""
            for k, track, sub in f.blocks(cl)[0]:
                if k.id == TIMESTAMP:
                    ts = bytes(d[k.data:k.end]).lstrip(b"\0")
                    continue
                if k.cut or track not in hashes:
                    continue
                h = hashes[track]
                pieces = [k] if sub is None else [s for s in sub if s.id in _GROUP_KEEP]
                h.update(b"T" + ts)
                for s in pieces:
                    content = bytes(d[s.data:s.end])
                    h.update(s.id.to_bytes(4, "big") + len(content).to_bytes(8, "big") + content)
            progress.advance(cl.end - cl.data)
        out += [f"{n}:{h.hexdigest()}" for n, h in sorted(hashes.items())]
    return out


# --- Übertragen (Ü4b): alles behalten, nur Tags (und DateUTC) setzen -----------------------------------

TAG, TARGETS, SIMPLETAG, TAGNAME, TAGSTRING, TARGETTYPE = 0x7373, 0x63C0, 0x67C8, 0x45A3, 0x4487, 0x68CA
_TARGET_UIDS = {0x63C5, 0x63C9, 0x63C4, 0x63C6}  # Spur, Edition, Kapitel, Anhang
_INDEXED = (INFO, TRACKS, CHAPTERS, ATTACHMENTS, TAGS, CUES)  # Einträge im neuen SeekHead
_EPOCH_2001 = 978307200  # 2001-01-01 in Sekunden seit 1970


def _tag_name(data, simple: El) -> str:
    for k in _children(data, simple.data, simple.end)[0]:
        if k.id == TAGNAME:
            return bytes(data[k.data:k.end]).decode("utf-8", "replace").upper()
    return ""


def _merge_tags(data, olds: list[El], values: dict[str, list[str]]) -> bytes:
    """Alle Tags-Elemente des Segments zu einem; im globalen Tag (ohne Ziel-Kennung, Ebene 50) die gewählten
    SimpleTags ersetzen bzw. anhängen. Andere Tags (je Spur, Kapitel …) bleiben unverändert."""
    names = set(values)
    # ohne TagLanguage (Standard „und“): so zeigt ExifTool „Title“ statt „Title-und“
    new = [_el(SIMPLETAG, _el(TAGNAME, k.encode()), _el(TAGSTRING, v.encode())) for k, vs in values.items() for v in vs]
    out: list[bytes] = []
    done = False
    for tags in olds:
        for tag in _children(data, tags.data, tags.end)[0]:
            if tag.id != TAG:
                continue
            kids = _children(data, tag.data, tag.end)[0]
            targets = next((k for k in kids if k.id == TARGETS), None)
            tkids = _children(data, targets.data, targets.end)[0] if targets else []
            level = next((_uint(data, k) for k in tkids if k.id == TARGETTYPE), 50)
            if done or level != 50 or any(k.id in _TARGET_UIDS for k in tkids):
                out.append(bytes(data[tag.start:tag.end]))
                continue
            keep = [bytes(data[k.start:k.end]) for k in kids if k.id not in (VOID, CRC32) and not (
                k.id == SIMPLETAG and _tag_name(data, k) in names)]
            out.append(_el(TAG, *keep, *new))
            done = True
    if not done:
        out.append(_el(TAG, _el(TARGETS), *new))
    return _el(TAGS, *out)


def _info_update(data, info: El, date_ns: int | None, title: str | None,
                 remove: frozenset[str] = frozenset()) -> bytes:
    """Info mit neuem DateUTC (Nanosekunden seit 2001-01-01 UTC) und/oder Titel, oder ohne sie (``remove``); alles
    andere unverändert."""
    drop = {i for k, i in (("DateUTC", DATEUTC), ("InfoTitle", TITLE)) if k in remove}
    kids = [k for k in _children(data, info.data, info.end)[0] if k.id not in drop]
    new = {}
    if date_ns is not None:
        new[DATEUTC] = _el(DATEUTC, date_ns.to_bytes(8, "big", signed=True))
    if title is not None:
        new[TITLE] = _el(TITLE, title.encode())
    parts = [new.get(k.id, bytes(data[k.start:k.end])) for k in kids if k.id != CRC32]
    parts += [v for i, v in new.items() if not any(k.id == i for k in kids)]
    return _el(INFO, *parts)


def _cues_keep(data, el: El, cluster_pos: Callable[[int], int | None]) -> bytes:
    """Cues mit neuen Cluster-Positionen; Verweise mit absoluten Positionen (CueCodecState, CueReference) fallen weg."""
    points = []
    for cp in _children(data, el.data, el.end)[0]:
        if cp.id != CUEPOINT:
            continue
        parts, has_pos = [], False
        for k in _children(data, cp.data, cp.end)[0]:
            if k.id != CUETRACKPOS:
                if k.id != CRC32:
                    parts.append(bytes(data[k.start:k.end]))
                continue
            kids = _children(data, k.data, k.end)[0]
            cpos = next((_uint(data, x) for x in kids if x.id == CUECLUSTER), None)
            if cpos is None or (new := cluster_pos(cpos)) is None:
                continue
            parts.append(_el(CUETRACKPOS, *(_u64(CUECLUSTER, new) if x.id == CUECLUSTER else bytes(data[x.start:x.end])
                                            for x in kids if x.id not in (0xEA, 0xDB, CRC32))))
            has_pos = True
        if has_pos:
            points.append(_el(CUEPOINT, *parts))
    return _el(CUES, *points) if points else b""


def plan_tags(data, values: dict[str, list[str]], date_ns: int | None = None, title: str | None = None,
              remove: frozenset[str] = frozenset()) -> Plan:
    """Bauplan: Datei unverändert bis auf Tags (``values``: Matroska-Name → Werte; leere Liste = löschen), ggf.
    ``Info/DateUTC`` und ``Info/Title`` (den Titel zeigen Player an); ``remove`` löscht sie (``DateUTC``,
    ``InfoTitle``).
    SeekHead neu, Cluster-Positionen in den Cues neu; Cluster Byte für Byte."""
    f = File(data)
    if f.cut:
        raise MkvError("die Datei ist abgeschnitten; remmeta schreibt nicht hinein")
    parts: list[Part] = [(0, f.head.end)]
    for el in f.top[1:]:
        if el.id != SEGMENT:
            _add(parts, (el.start, el.end - el.start))
            continue
        seg = next(s for s in f.segments if s.el is el)
        for p in _segment_keep(f, seg, values, date_ns, title, remove):
            _add(parts, p)
    if f.tail:
        _add(parts, (len(data) - f.tail, f.tail))
    return Plan(parts, [], [])


def _segment_keep(f: File, seg: Segment, values: dict[str, list[str]], date_ns: int | None,
                  title: str | None, remove: frozenset[str] = frozenset()) -> list[Part]:
    d = f.data
    base = seg.el.data
    olds = [k for k in seg.children if k.id == TAGS]
    tags = _merge_tags(d, olds, values) if values else None
    items: list[tuple[int, list[Part], El | None]] = []
    for el in seg.children:
        if el.id == SEEKHEAD or (el.id == TAGS and tags is not None and el is not olds[0]):
            continue
        if el.id == TAGS and tags is not None:
            items.append((TAGS, [tags], el))
        elif el.id == INFO and el is seg.info and (date_ns is not None or title is not None or remove):
            items.append((INFO, [_info_update(d, el, date_ns, title, remove)], el))
        elif el.id == CLUSTER:
            items.append((CLUSTER, [enc_id(CLUSTER) + enc_size(el.end - el.data), (el.data, el.end - el.data)], el))
        elif el.id == CUES:
            items.append((CUES, [], el))
        else:
            items.append((el.id, [(el.start, el.end - el.start)], el))
    if tags is not None and not olds:  # neue Tags hinter die Spurliste
        at = next(i for i, it in enumerate(items) if it[0] == TRACKS) + 1
        items.insert(at, (TAGS, [tags], None))
    if seg.junk:
        items.append((VOID, [(seg.el.end - seg.junk, seg.junk)], None))

    clusters = {it[2].start - base for it in items if it[0] == CLUSTER}
    old_new: dict[int, int] = dict.fromkeys(clusters, 0)

    def build_cues() -> None:
        for i, (eid, _p, el) in enumerate(items):
            if eid == CUES:
                items[i] = (eid, [_cues_keep(d, el, old_new.get)], el)

    build_cues()
    firsts: dict[int, int] = {}
    pos = 0
    for eid, p, el in items:
        if eid == CLUSTER:
            old_new[el.start - base] = pos
        if eid in _INDEXED and eid not in firsts and _plen(p):
            firsts[eid] = pos
        pos += _plen(p)
    head_len = len(_seekhead([(eid, 0) for eid in firsts]))
    old_new = {k: v + head_len for k, v in old_new.items()}
    before = [_plen(p) for _e, p, _x in items]
    build_cues()
    if [_plen(p) for _e, p, _x in items] != before:
        raise MkvError("interner Fehler beim Neuschreiben der Sprungmarken (Cues)")
    body: list[Part] = [_seekhead([(eid, p + head_len) for eid, p in sorted(firsts.items(), key=lambda x: x[1])])]
    for _eid, p, _el_ in items:
        for x in p:
            _add(body, x)
    return [enc_id(SEGMENT) + enc_size(_plen(body)), *body]


def date_utc_ns(utc_epoch_seconds: float) -> int:
    """Nanosekunden seit 2001-01-01 UTC (Matroska ``DateUTC``)."""
    return round((utc_epoch_seconds - _EPOCH_2001) * 1_000_000_000)
