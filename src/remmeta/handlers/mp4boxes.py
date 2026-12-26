"""MP4-Container (ISO BMFF / QuickTime) in reinem Python neu aufbauen: M4A, MP4, M4V, MOV (PLAN.md 5.3, M3a2/M3b1).

Grund: ffmpeg wird von Smart App Control blockiert (PLAN.md Abschnitt 11 Punkt 14). Aufbau eines MP4: ``ftyp``
(Markenkennung), ``moov`` (Beschreibung aller Spuren samt Sample-Tabellen) und ``mdat`` (die eigentlichen Ton- und
Bilddaten). Die Sample-Tabellen zeigen mit absoluten Datei-Offsets (``stco``/``co64``) auf Blöcke („Chunks“) im
``mdat``.

Vorgehen (Positivliste statt Negativliste):
- Auf oberster Ebene bleiben nur ``ftyp``, ``moov`` und ``mdat``; alles andere fällt weg (``free``, ``uuid``/XMP,
  ``meta``, Vorschaubilder, angehängte Daten).
- Im ``moov`` bleiben je Ebene nur die Kästen, die das Abspielen braucht (``_KEEP``). Weg sind damit ``udta``
  (iTunes-/Apple-Angaben, Ort ``©xyz``, Kapitel ``chpl``), ``meta`` (``keys``/``ilst``, Cover) und Herstellerkästen.
- Erstell- und Änderungszeiten in ``mvhd``, ``tkhd``, ``mdhd`` → 0; Handler-Namen und -Hersteller (``hdlr``) → leer; Datenverweise
  (``dref``) nur „in dieser Datei“, ohne Pfad.
- Es bleiben nur Ton-, Video- und Untertitelspuren; Kapitelspuren (``tref``/``chap``), Datenspuren (Ort, Zeitcode,
  Sensoren) und Streaming-Hinweisspuren fallen samt ihren Daten weg.
- ``mdat`` wird **neu** zusammengesetzt aus genau den Chunks der übrigen Spuren, in der ursprünglichen Reihenfolge
  (Verschachtelung bleibt). So bleiben weder Daten entfernter Spuren noch versteckte Reste im ``mdat`` zurück; die
  Chunk-Offsets werden neu berechnet (bei Bedarf ``stco`` → ``co64``).

``plan`` liefert nur den Bauplan (neues ``moov`` plus Bereiche des Originals); ``Plan.write`` schreibt stückweise,
damit auch große Videos nicht ganz in den Speicher müssen.

Fragmentierte Dateien (``moof``/``mvex``, z. B. OBS im Fragment-Modus, DASH-Downloads) baut ``mp4frag`` um.

Nicht unterstützt (Fehler statt halber Lösung): komprimierter Kopf (``cmov``), Verweise auf externe Dateien,
Nebeninformationen mit absoluten Offsets (``saio``, z. B. Verschlüsselung).
"""

from __future__ import annotations

import bisect
import hashlib
import io
import itertools
import re
import struct
from collections import Counter
from dataclasses import dataclass, field

from ..core import progress


class Mp4Error(ValueError):
    pass


_U32 = 0xFFFFFFFF
_BLOCK = 1 << 24  # 16 MiB je Lese-/Schreibschritt
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"dinf", b"edts", b"tref", b"mvex"}
_KEEP = {  # je Elternkasten die Kinder, die bleiben
    b"moov": {b"mvhd", b"trak", b"iods", b"mvex"},
    b"mvex": {b"mehd", b"trex"},  # Fragment-Vorgaben (nur bei fragmentierten Dateien)
    b"trak": {b"tkhd", b"edts", b"mdia", b"tref", b"tapt"},
    b"edts": {b"elst"},
    b"mdia": {b"mdhd", b"hdlr", b"minf", b"elng"},
    b"minf": {b"vmhd", b"smhd", b"hmhd", b"nmhd", b"sthd", b"gmhd", b"dinf", b"hdlr", b"stbl"},
    b"dinf": {b"dref"},
    b"stbl": {b"stsd", b"stts", b"ctts", b"cslg", b"stss", b"stps", b"stsh", b"sdtp", b"sbgp", b"sgpd", b"subs",
              b"stsc", b"stsz", b"stz2", b"stco", b"co64", b"padb", b"stdp"},
}
_TIMES = (b"mvhd", b"tkhd", b"mdhd")
_FRAGMENTED = {b"moof", b"mfra", b"mvex", b"sidx", b"styp", b"ssix"}
_LABELS = {
    b"udta": "Nutzerangaben (Titel, Künstler, Ort, Gerät, Kapitel …)",
    b"meta": "Metadaten (iTunes-/Apple-Angaben, Cover …)",
    b"uuid": "Herstellerdaten (uuid, z. B. XMP)",
    b"free": "Füllbereich", b"skip": "Füllbereich", b"wide": "Füllbereich",
    b"pnot": "Vorschau-Verweis", b"PICT": "Vorschaubild",
    b"prft": "Erzeugungszeit (prft, Uhrzeit der Aufnahme oder Kodierung)", b"emsg": "Ereignismeldungen (emsg)",
    b"pssh": "Kopierschutz-Angaben (pssh)", b"bloc": "Herkunftsangaben (bloc)", b"pdin": "Download-Hinweise (pdin)",
    b"ssix": "Teilsegment-Index (ssix)",
}
_AV = {b"soun", b"vide"}
_SUBTITLES = {b"text", b"sbtl", b"subt", b"clcp"}
# Ort oder Uhrzeit im Untertiteltext (Drohnen von DJI, Action-Kameras, Dashcams schreiben Messwerte als Untertitel)
_TELEMETRY = re.compile(rb"GPS|[Ll]atitude|[Ll]ongitude|\d{4}[-./:]\d{2}[-./:]\d{2}[ T]\d{2}:\d{2}|"
                        rb"[-+]?\d{1,3}\.\d{4,}[^\d.]{1,4}[-+]?\d{1,3}\.\d{4,}")


def telemetry(samples) -> bool:
    """True, wenn die ersten Untertitel-Samples nach Ort oder Uhrzeit der Aufnahme aussehen."""
    return any(_TELEMETRY.search(bytes(x)) for x in itertools.islice(samples, 20))


def telemetry_note(tracks: list) -> str:
    return (f"Die Untertitelspur {', '.join(map(str, tracks))} enthält offenbar Ort oder Uhrzeit der Aufnahme (wie bei "
            "Drohnen und Action-Kameras). Untertitel bleiben als Inhalt unverändert – wer das nicht weitergeben will, "
            "entfernt die Spur vorher (z. B. mit HandBrake oder MKVToolNix).")


_HANDLER_LABELS = {
    b"text": "Text", b"meta": "Metadaten-Spur (z. B. Ort)", b"tmcd": "Zeitcode", b"hint": "Streaming-Hinweisspur",
    b"sdsm": "MPEG-4-Systemspur", b"odsm": "MPEG-4-Systemspur", b"camm": "Kamera-Bewegungsdaten",
    b"vide": "Bild", b"soun": "Ton",
}


@dataclass
class Box:
    type: bytes
    start: int  # Beginn des Kopfes
    data: int  # Beginn der Nutzdaten
    end: int
    children: list[Box] = field(default_factory=list)
    junk: int = 0  # unlesbare Bytes am Ende eines Containers

    def name(self) -> str:
        return self.type.decode("latin-1")

    def child(self, typ: bytes) -> Box | None:
        return next((c for c in self.children if c.type == typ), None)


@dataclass
class Track:
    box: Box
    tid: int
    handler: bytes
    chunks: list[tuple[int, int]]  # (Offset, Länge)
    co64: bool
    stbl: Box
    refs: dict[bytes, list[int]]
    keep: bool = True


def _boxes(data, start: int, end: int, top: bool = False) -> tuple[list[Box], int, bool]:
    """Kästen in [start, end): (Liste, Ende des letzten lesbaren Kastens, mdat abgeschnitten)."""
    out: list[Box] = []
    pos, cut = start, False
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", data, pos)
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size, hdr = struct.unpack_from(">Q", data, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if typ == b"uuid":
            hdr += 16
        if size < hdr:
            break
        if pos + size > end:
            if not (top and typ == b"mdat"):
                break
            size, cut = end - pos, True
        out.append(Box(typ, pos, pos + hdr, pos + size))
        pos += size
    return out, pos, cut


def _tree(data, box: Box) -> None:
    if box.type not in _CONTAINERS:
        return
    box.children, pos, _ = _boxes(data, box.data, box.end)
    box.junk = box.end - pos
    for c in box.children:
        _tree(data, c)


def _full(data, box: Box) -> int:
    if box.end - box.data < 4:
        raise Mp4Error(f"Kasten {box.name()} ist zu kurz")
    return data[box.data]


def _u32s(data, pos: int, n: int, end: int, width: int = 4) -> list[int]:
    if n < 0 or pos + n * width > end:
        raise Mp4Error("Sample-Tabelle ist abgeschnitten")
    return list(struct.unpack_from(f">{n}{'I' if width == 4 else 'Q'}", data, pos))


def _hdlr_type(data, hdlr: Box | None) -> bytes:
    if hdlr is None or hdlr.end - hdlr.data < 12:
        return b""
    return bytes(data[hdlr.data + 8:hdlr.data + 12])


def _sample_sizes(data, stbl: Box) -> tuple[list[int] | None, int, int]:
    """(Liste der Größen oder None, feste Größe, Anzahl)."""
    if (b := stbl.child(b"stsz")) is not None:
        _full(data, b)
        if b.end - b.data < 12:
            raise Mp4Error("Sample-Tabelle (stsz) ist abgeschnitten")
        const, n = struct.unpack_from(">II", data, b.data + 4)
        return (None, const, n) if const else (_u32s(data, b.data + 12, n, b.end), 0, n)
    if (b := stbl.child(b"stz2")) is not None:
        _full(data, b)
        if b.end - b.data < 12:
            raise Mp4Error("Sample-Tabelle (stz2) ist abgeschnitten")
        bits = data[b.data + 7]
        n = struct.unpack_from(">I", data, b.data + 8)[0]
        raw = bytes(data[b.data + 12:b.end])
        if bits == 16:
            if len(raw) < 2 * n:
                raise Mp4Error("Sample-Tabelle (stz2) ist abgeschnitten")
            return list(struct.unpack_from(f">{n}H", raw)), 0, n
        if bits == 8:
            if len(raw) < n:
                raise Mp4Error("Sample-Tabelle (stz2) ist abgeschnitten")
            return list(raw[:n]), 0, n
        if bits == 4:
            if len(raw) < (n + 1) // 2:
                raise Mp4Error("Sample-Tabelle (stz2) ist abgeschnitten")
            return [(raw[i // 2] >> (4 if i % 2 == 0 else 0)) & 15 for i in range(n)], 0, n
        raise Mp4Error(f"Sample-Tabelle (stz2) mit {bits} Bit je Eintrag ist ungültig")
    raise Mp4Error("Sample-Größen (stsz) fehlen")


def _chunks(data, stbl: Box) -> tuple[list[tuple[int, int]], bool]:
    co = stbl.child(b"stco") or stbl.child(b"co64")
    stsc = stbl.child(b"stsc")
    if co is None or stsc is None:
        raise Mp4Error("Chunk-Tabellen (stco/stsc) fehlen")
    wide = co.type == b"co64"
    _full(data, co)
    n = struct.unpack_from(">I", data, co.data + 4)[0] if co.end - co.data >= 8 else -1
    offsets = _u32s(data, co.data + 8, n, co.end, 8 if wide else 4)
    _full(data, stsc)
    m = struct.unpack_from(">I", data, stsc.data + 4)[0] if stsc.end - stsc.data >= 8 else -1
    flat = _u32s(data, stsc.data + 8, m * 3 if m >= 0 else -1, stsc.end)
    runs = [flat[i:i + 3] for i in range(0, len(flat), 3)]
    sizes, const, count = _sample_sizes(data, stbl)
    prefix = [0, *itertools.accumulate(sizes)] if sizes is not None else None

    out: list[tuple[int, int]] = []
    s = 0
    if n and (not runs or runs[0][0] != 1):
        raise Mp4Error("Sample-zu-Chunk-Tabelle (stsc) ist ungültig")
    for i, (first, per, _desc) in enumerate(runs):
        last = runs[i + 1][0] - 1 if i + 1 < len(runs) else n
        if last < first - 1 or first < 1:
            raise Mp4Error("Sample-zu-Chunk-Tabelle (stsc) ist ungültig")
        for c in range(first, min(last, n) + 1):
            if s + per > count:
                raise Mp4Error("Sample-Tabellen passen nicht zusammen")
            size = per * const if prefix is None else prefix[s + per] - prefix[s]
            out.append((offsets[c - 1], size))
            s += per
    if s != count or len(out) != n:
        raise Mp4Error("Sample-Tabellen passen nicht zusammen")
    return out, wide


def _tref(data, trak: Box) -> dict[bytes, list[int]]:
    t = trak.child(b"tref")
    refs: dict[bytes, list[int]] = {}
    for r in t.children if t else []:
        k = (r.end - r.data) // 4
        refs.setdefault(r.type, []).extend(struct.unpack_from(f">{k}I", data, r.data))
    return refs


class Movie:
    """Gelesene Datei: oberste Kästen, moov-Baum, Spuren."""

    def __init__(self, data) -> None:
        self.data = data
        self.top, end, self.cut = _boxes(data, 0, len(data), top=True)
        self.tail = len(data) - end
        self.fragmented = any(b.type in _FRAGMENTED for b in self.top)
        moovs = [b for b in self.top if b.type == b"moov"]
        if not moovs and self.fragmented:
            raise Mp4Error("die Datei ist nur ein Teilstück (Segment) eines Streams ohne Spurbeschreibung (moov); "
                           "solche Teilstücke lassen sich allein nicht abspielen und werden nicht unterstützt")
        if not moovs and (self.tail or self.cut):
            raise Mp4Error("die Spurbeschreibung (moov) fehlt – die Datei ist vermutlich abgeschnitten")
        if len(moovs) != 1:
            raise Mp4Error("kein moov-Kasten gefunden" if not moovs else "mehrere moov-Kästen")
        self.moov = moovs[0]
        _tree(data, self.moov)
        for c in self.moov.children:
            if c.type == b"mvex":
                self.fragmented = True
            if c.type == b"cmov":
                raise Mp4Error("komprimierter Dateikopf (cmov) wird nicht unterstützt")
        self.mdats = sorted((b.data, b.end) for b in self.top if b.type == b"mdat")
        self.tracks = [self._track(t) for t in self.moov.children if t.type == b"trak"]
        chapters = {i for t in self.tracks for i in t.refs.get(b"chap", [])}
        for t in self.tracks:
            t.keep = (t.handler in _AV or t.handler in _SUBTITLES) and not (
                t.tid in chapters and t.handler != b"soun")
        if not any(t.keep for t in self.tracks):
            raise Mp4Error("keine Ton- oder Videospur gefunden")
        for t in self.tracks:
            if t.keep:
                self._check(t)

    def _track(self, trak: Box) -> Track:
        d = self.data
        tkhd = trak.child(b"tkhd")
        if tkhd is None:
            raise Mp4Error("Spur ohne Kopf (tkhd)")
        v = _full(d, tkhd)
        pos = tkhd.data + (20 if v == 1 else 12)
        if pos + 4 > tkhd.end:
            raise Mp4Error("Spurkopf (tkhd) ist abgeschnitten")
        tid = struct.unpack_from(">I", d, pos)[0]
        mdia = trak.child(b"mdia")
        minf = mdia.child(b"minf") if mdia else None
        stbl = minf.child(b"stbl") if minf else None
        handler = _hdlr_type(d, mdia.child(b"hdlr") if mdia else None)
        if stbl is None:
            if handler in _AV or handler in _SUBTITLES:
                raise Mp4Error(f"Spur {tid}: Sample-Tabellen (stbl) fehlen")
            return Track(trak, tid, handler, [], False, Box(b"stbl", 0, 0, 0), _tref(d, trak))
        try:
            chunks, wide = _chunks(d, stbl)
        except Mp4Error as e:
            if handler in _AV or handler in _SUBTITLES:
                raise Mp4Error(f"Spur {tid}: {e}") from e
            chunks, wide = [], False  # fällt ohnehin weg
        return Track(trak, tid, handler, chunks, wide, stbl, _tref(d, trak))

    def _check(self, t: Track) -> None:
        if t.stbl.child(b"saio") or t.stbl.child(b"saiz"):
            stsd = bytes(_stsd(self.data, t))
            if len(stsd) >= 16 and stsd[12:15] == b"enc":  # Sample-Eintrag encv/enca/enct (Common Encryption)
                raise Mp4Error(f"Spur {t.tid} ist verschlüsselt (Kopierschutz); solche Dateien werden nicht "
                               "unterstützt")
            raise Mp4Error(f"Spur {t.tid}: Nebeninformationen (saio) mit Verweisen in die Datei werden nicht "
                           "unterstützt")
        minf = t.box.child(b"mdia").child(b"minf")
        dinf = minf.child(b"dinf")
        dref = dinf.child(b"dref") if dinf else None
        for typ, flags, _extra in self._dref_entries(dref):
            if not flags & 1:
                raise Mp4Error(f"Spur {t.tid}: die Bild- oder Tondaten liegen in einer anderen Datei "
                               f"(Verweis „{typ.decode('latin-1').strip()}“) – solche Referenzfilme werden nicht "
                               "unterstützt")
        starts = [s for s, _e in self.mdats]
        for off, size in t.chunks:
            i = bisect.bisect_right(starts, off) - 1
            if size and (i < 0 or off + size > self.mdats[i][1]):
                if off + size > len(self.data):
                    raise Mp4Error(f"Spur {t.tid}: Daten fehlen (Datei abgeschnitten)")
                raise Mp4Error(f"Spur {t.tid}: Daten liegen außerhalb von mdat")

    def _dref_entries(self, dref: Box | None) -> list[tuple[bytes, int, int]]:
        """[(Typ, Flags, Länge der Zusatzdaten)]."""
        if dref is None:
            return []
        d = self.data
        _full(d, dref)
        if dref.end - dref.data < 8:
            raise Mp4Error("Datenverweis (dref) ist abgeschnitten")
        entries, _pos, _cut = _boxes(d, dref.data + 8, dref.end)
        out = []
        for e in entries:
            if e.end - e.data < 4:
                raise Mp4Error("Datenverweis (dref) ist ungültig")
            out.append((e.type, int.from_bytes(d[e.data + 1:e.data + 4], "big"), e.end - e.data - 4))
        return out


def _trex_id(data, trex: Box) -> int:
    if trex.end - trex.data < 24:
        raise Mp4Error("Fragment-Vorgaben (trex) sind abgeschnitten")
    return struct.unpack_from(">I", data, trex.data + 4)[0]


def _box(typ: bytes, payload: bytes) -> bytes:
    n = len(payload) + 8
    if n > _U32:
        return struct.pack(">I4sQ", 1, typ, n + 8) + payload
    return struct.pack(">I4s", n, typ) + payload


class _Writer:
    def __init__(self, mv: Movie) -> None:
        self.mv = mv
        self.d = mv.data
        self.removed: list[str] = []
        self.times: list[str] = []
        self.names = 0
        self.co64 = {t.tid: t.co64 for t in mv.tracks}
        self.offsets: dict[int, list[int]] = {}
        self.by_box = {id(t.box): t for t in mv.tracks}
        self.keep = {t.tid for t in mv.tracks if t.keep}
        self.moov = b""

    def drop(self, box: Box, path: list[str]) -> None:
        where = "/".join([*path, box.name()])
        label = _LABELS.get(box.type)
        if label is None:
            self.removed.append(f"Unbekannter Kasten ({where}, {box.end - box.start} Bytes)")
        elif label == "Füllbereich":
            self.removed.append(f"Füllbereich ({where}, {box.end - box.start} Bytes)")
        else:
            self.removed.append(f"{label} ({where})")

    def build(self, box: Box, path: list[str], track: Track | None = None) -> bytes:
        d, t = self.d, box.type
        if t == b"trak":
            track = self.by_box[id(box)]
        if t in _CONTAINERS:
            here = [*path, box.name()]
            parts = []
            for c in box.children:
                if t == b"tref":
                    parts.append(self._tref(c))
                elif c.type not in _KEEP.get(t, ()):
                    self.drop(c, here)
                elif c.type == b"trak" and not self.by_box[id(c)].keep:
                    continue  # wird in rebuild() gemeldet
                elif c.type == b"trex" and _trex_id(d, c) not in self.keep:
                    continue  # Fragment-Vorgaben einer entfernten Spur
                else:
                    parts.append(self.build(c, here, track))
            if box.junk and any(d[box.end - box.junk:box.end]):
                self.removed.append(f"Unlesbare Daten ({'/'.join(here)}, {box.junk} Bytes)")
            body = b"".join(parts)
            return b"" if t == b"tref" and not body else _box(t, body)
        raw = bytearray(d[box.start:box.end])
        off = box.data - box.start
        if t in _TIMES:
            n = 16 if _full(d, box) == 1 else 8
            if len(raw) < off + 4 + n:
                raise Mp4Error(f"Kasten {box.name()} ist abgeschnitten")
            if any(raw[off + 4:off + 4 + n]):
                self.times.append(box.name())
                raw[off + 4:off + 4 + n] = bytes(n)
        elif t == b"hdlr":
            if len(raw) < off + 24:
                raise Mp4Error("Handler-Kasten (hdlr) ist abgeschnitten")
            if any(raw[off + 24:]) or any(raw[off + 12:off + 24]):  # Name, QuickTime-Hersteller („appl“)
                self.names += 1
            if len(raw) != off + 25 or raw[-1] or any(raw[off + 12:off + 24]):
                return _box(t, bytes(raw[off:off + 12]) + bytes(13))
        elif t == b"dref":
            entries = self.mv._dref_entries(box)
            if any(extra for _t, _f, extra in entries):
                self.removed.append("Pfadangabe im Datenverweis (dref)")
            body = bytes(raw[off:off + 4]) + struct.pack(">I", len(entries)) + b"".join(
                struct.pack(">I4sI", 12, typ, 1) for typ, _f, _x in entries)
            return _box(t, body)
        elif t in (b"stco", b"co64"):
            offs = self.offsets[track.tid]
            if self.co64[track.tid]:
                return _box(b"co64", bytes(raw[off:off + 4]) + struct.pack(f">I{len(offs)}Q", len(offs), *offs))
            return _box(b"stco", bytes(raw[off:off + 4]) + struct.pack(f">I{len(offs)}I", len(offs), *offs))
        return bytes(raw)

    def _tref(self, ref: Box) -> bytes:
        keep = {t.tid for t in self.mv.tracks if t.keep}
        if ref.type == b"chap":
            return b""
        k = (ref.end - ref.data) // 4
        ids = [i for i in struct.unpack_from(f">{k}I", self.d, ref.data) if i in keep]
        return _box(ref.type, struct.pack(f">{len(ids)}I", *ids)) if ids else b""


@dataclass
class Plan:
    """Bauplan der bereinigten Datei: feste Teile (ftyp, moov, mdat-Kopf) und Bereiche aus dem Original."""
    parts: list[bytes | tuple[int, int]]  # bytes = neu geschrieben, (Offset, Länge) = aus dem Original
    removed: list[str]
    notes: list[str]

    def size(self) -> int:
        return sum(len(p) if isinstance(p, bytes) else p[1] for p in self.parts)

    def write(self, data, fh, block: int = _BLOCK) -> None:
        """Stückweise schreiben (höchstens ``block`` Bytes auf einmal im Speicher)."""
        for p in self.parts:
            if isinstance(p, bytes):
                fh.write(p)
                continue
            off, size = p
            for pos in range(off, off + size, block):
                end = min(pos + block, off + size)
                fh.write(data[pos:end])
                progress.advance(end - pos)

    def unchanged(self, data) -> bool:
        """True, wenn der Bauplan genau ``data`` ergibt (ohne die Datei neu zu schreiben)."""
        pos = 0
        for p in self.parts:
            if isinstance(p, bytes):
                if data[pos:pos + len(p)] != p:
                    return False
                pos += len(p)
            else:
                if p[0] != pos:
                    return False
                pos += p[1]
        return pos == len(data)


def plan(data) -> Plan:
    mv = Movie(data)
    if mv.fragmented:
        from . import mp4frag
        return mp4frag.plan(mv)
    removed: list[str] = []
    notes: list[str] = []
    if mv.cut:
        notes.append("Die Datei scheint abgeschnitten (mdat endet früher als angegeben); übernommen wurde, was da ist.")

    # 1. neuer mdat-Inhalt: Chunks der übrigen Spuren in Dateireihenfolge, gleiche Bereiche nur einmal
    items = sorted((off, size, t.tid, i) for t in mv.tracks if t.keep for i, (off, size) in enumerate(t.chunks))
    rel: dict[tuple[int, int], int] = {}
    pieces: list[tuple[int, int]] = []
    pos = kept = 0
    last = (-1, -1, -1)  # (Offset, Länge, neue Position)
    for off, size, tid, i in items:
        if (off, size) == last[:2]:
            rel[(tid, i)] = last[2]
            continue
        if pieces and off < pieces[-1][0] + pieces[-1][1]:
            raise Mp4Error("Datenblöcke der Spuren überlappen sich")
        rel[(tid, i)] = pos
        if pieces and pieces[-1][0] + pieces[-1][1] == off:
            pieces[-1] = (pieces[-1][0], pieces[-1][1] + size)  # direkt anschließend → ein Bereich
        else:
            pieces.append((off, size))
        last = (off, size, pos)
        pos += size
        kept += size
    total = sum(e - s for s, e in mv.mdats)

    removed += dropped_tracks(mv, {t.tid: t.chunks for t in mv.tracks})
    dropped = sum(s for t in mv.tracks if not t.keep for _o, s in t.chunks)
    if (rest := total - kept - dropped) > 0:
        removed.append(f"Nicht zugeordnete Daten im mdat ({rest} Bytes)")

    # 2. Reihenfolge wie im Original (moov vor oder hinter den Daten)
    ftyp = next((b for b in mv.top if b.type == b"ftyp"), None)
    head = bytes(data[ftyp.start:ftyp.end]) if ftyp else b""
    order = [b for b in mv.top if b is ftyp or b is mv.moov or b.type == b"mdat"]
    moov_first = not mv.mdats or mv.moov.start < mv.mdats[0][0]
    w = _Writer(mv)
    for b in mv.top:
        if b not in order:
            w.drop(b, [])
    top_removed = list(w.removed)
    mdat_hdr = (16 if pos + 8 > _U32 else 8) if mv.mdats else 0

    def build(base: int) -> _Writer:
        wr = _Writer(mv)
        wr.co64 = dict(w.co64)
        for t in mv.tracks:
            if t.keep:
                wr.offsets[t.tid] = [base + rel[(t.tid, i)] for i in range(len(t.chunks))]
        wr.moov = wr.build(mv.moov, [])
        return wr

    for _ in range(4):
        moov_len = len(build(0).moov)
        base = len(head) + (moov_len if moov_first else 0) + mdat_hdr
        wide = {t.tid for t in mv.tracks if t.keep and not w.co64[t.tid] and t.chunks
                and base + max(rel[(t.tid, i)] for i in range(len(t.chunks))) > _U32}
        if not wide:
            break
        for tid in wide:
            w.co64[tid] = True
    final = build(base)

    removed = summary(mv, top_removed + final.removed + removed, final)
    notes += track_notes(mv, {t.tid: t.chunks for t in mv.tracks})

    parts: list[bytes | tuple[int, int]] = [head] if head else []
    mdat: list[bytes | tuple[int, int]] = []
    if mv.mdats:
        mdat.append(struct.pack(">I4sQ", 1, b"mdat", pos + 16) if mdat_hdr == 16
                    else struct.pack(">I4s", pos + 8, b"mdat"))
        mdat += pieces
    parts += [final.moov, *mdat] if moov_first else [*mdat, final.moov]
    return Plan(parts, removed, notes)


def dropped_tracks(mv: Movie, ranges: dict[int, list[tuple[int, int]]]) -> list[str]:
    """Meldungen zu entfernten Spuren; ``ranges``: Datenbereiche je Spur."""
    out = []
    chapters = {i for x in mv.tracks for i in x.refs.get(b"chap", [])}
    for t in mv.tracks:
        if not t.keep:
            size = sum(s for _o, s in ranges.get(t.tid, []))
            label = _HANDLER_LABELS.get(t.handler, f"Datenspur „{t.handler.decode('latin-1')}“")
            if t.handler in (b"text", b"vide") or t.tid in chapters:
                label = f"Kapitelspur ({_HANDLER_LABELS.get(t.handler, 'Daten')})"
            out.append(f"Spur {t.tid}: {label}, samt {size} Bytes Daten")
    return out


def summary(mv: Movie, removed: list[str], final: _Writer) -> list[str]:
    many = Counter(removed)  # gleiche Einträge (z. B. meta in mehreren Spuren) einmal mit Anzahl
    removed = [x if many[x] == 1 else f"{x} ({many[x]}×)" for x in dict.fromkeys(removed)]
    if final.times:
        removed.append(f"Erstell- und Änderungszeiten auf 0 gesetzt ({', '.join(dict.fromkeys(final.times))})")
    if final.names:
        removed.append(f"Handler-Namen geleert ({final.names})")
    if mv.tail:
        removed.append(f"Daten hinter dem letzten Kasten ({mv.tail} Bytes)")
    return removed


def track_notes(mv: Movie, ranges: dict[int, list[tuple[int, int]]]) -> list[str]:
    """Hinweise zu den übrigen Spuren; ``ranges``: Datenbereiche je Spur (für die Untertitel-Prüfung)."""
    data, notes = mv.data, []
    if vendor := sorted({t.tid for t in mv.tracks if t.keep and b"uuid" in bytes(_stsd(data, t))}):
        notes.append("Im Sample-Eintrag (stsd) von Spur " + ", ".join(map(str, vendor))
                     + " stecken Herstellerdaten (uuid); sie wurden nicht verändert, weil der Decoder sie brauchen kann.")
    subs = [t.tid for t in mv.tracks if t.keep and t.handler in _SUBTITLES
            and telemetry(data[o:o + min(n, 4096)] for o, n in ranges.get(t.tid, []))]
    if subs:
        notes.append(telemetry_note(subs))
    # iTunes-Kauf (FairPlay, Schema „itun“): sinf/schi enthält Apple-ID (name) und Kundennummer (user) des Käufers;
    # ohne sie spielt die Datei nicht mehr → bleibt, aber deutlich sagen
    if any(b"sinf" in (e := bytes(_stsd(data, t))) and b"itun" in e for t in mv.tracks if t.keep):
        notes.append("Kopierschutz (iTunes-Kauf, FairPlay): Apple-ID und Kundennummer des Käufers bleiben in der "
                     "Kopie, weil die Datei ohne sie nicht mehr abspielt. Wer die Datei weitergibt, gibt diese Angaben mit.")
    return notes


def _stsd(data, t: Track):
    b = t.stbl.child(b"stsd")
    return data[b.data:b.end] if b else b""


def rebuild(data) -> tuple[bytes, list[str], list[str]]:
    """(bereinigte Datei, Liste des Entfernten, Hinweise) – für kleine Dateien im Speicher."""
    p = plan(data)
    out = io.BytesIO()
    p.write(data, out)
    return out.getvalue(), p.removed, p.notes


def signature(data) -> list[str]:
    """Prüfsummen der übrigen Spuren: Kodierung, Zeit- und Sample-Tabellen und alle Daten-Chunks."""
    mv = Movie(data)
    frags = None
    if mv.fragmented:
        from . import mp4frag
        frags = mp4frag.Fragments(mv)
    out = []
    for t in mv.tracks:
        if not t.keep:
            continue
        h = hashlib.sha256(t.handler)
        boxes = [t.stbl.child(x) for x in (b"stsd", b"stts", b"ctts", b"stss", b"stsc", b"stsz", b"stz2")]
        edts = t.box.child(b"edts")
        boxes.append(edts.child(b"elst") if edts else None)
        for b in boxes:
            part = bytes(data[b.data:b.end]) if b else b"-"
            h.update(len(part).to_bytes(8, "big") + part)
        for off, size in t.chunks:
            h.update(size.to_bytes(8, "big"))
            for pos in range(off, off + size, _BLOCK):  # blockweise: große Chunks nicht ganz in den Speicher
                end = min(pos + _BLOCK, off + size)
                h.update(data[pos:end])
                progress.advance(end - pos)
        if frags is not None:
            frags.hash(t.tid, h)
        out.append(h.hexdigest())
    return out
