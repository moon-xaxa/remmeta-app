"""Fragmentierte MP4 bereinigen (M3b3): OBS im Fragment-Modus, DASH-/CMAF-Downloads, manche Bildschirmrekorder.

Aufbau: ``ftyp``, ``moov`` mit ``mvex`` (Spurbeschreibung ohne Samples, dazu Vorgaben je Spur in ``trex``), dann
beliebig viele Fragmente aus ``moof`` (Sample-Tabellen des Fragments: je Spur ein ``traf`` mit ``tfhd``, ``tfdt``,
``trun``) und ``mdat`` (die Daten). Dazu optional ``sidx`` (Segmentindex: Größen der Fragmente), ``styp``
(Segment-Marken) und hinten ``mfra`` (Sprungindex: Dateiposition der ``moof``).

Vorgehen wie bei normalen MP4 (``mp4boxes``), der fragmentierte Aufbau bleibt aber erhalten:
- Oben bleiben nur ``ftyp``, ``styp``, ``moov``, ``moof``, ``mdat``, ``sidx``, ``mfra`` in der Reihenfolge des
  Originals. Weg sind u. a. ``free``, ``uuid``, ``meta``, ``prft`` (Uhrzeit der Aufnahme/Kodierung), ``emsg``.
- ``moov`` wie bei normalen MP4; aus ``mvex`` bleiben ``mehd`` und die ``trex`` der übrigen Spuren.
- In ``moof`` bleiben ``mfhd`` und die ``traf`` der übrigen Spuren, darin nur, was das Abspielen braucht
  (``_KEEP``). Jedes ``mdat`` wird aus genau den Daten der übrigen Spuren neu zusammengesetzt, die darin lagen.
- Datenverweise neu: ``tfhd`` mit eigener Basis → Beginn des ``moof``; ``trun``-Versatz neu berechnet (fehlt er
  und stimmt die Lage ohne ihn nicht mehr, kommt er dazu). ``sidx`` und ``mfra`` werden auf die neuen Positionen
  umgerechnet; lassen sie sich nicht zuordnen, fallen sie weg (beide sind zum Abspielen nicht nötig).

Nicht unterstützt (Fehler): Verschlüsselung (``senc``/``saio``/``saiz``, Sample-Eintrag ``enc*``), Teilstücke ohne
``moov``, Daten außerhalb von ``mdat``.
"""

from __future__ import annotations

import bisect
import struct
from dataclasses import dataclass

from ..core import progress
from .mp4boxes import _U32, Box, Movie, Mp4Error, Plan, _box, _boxes, _stsd, _trex_id, _Writer
from . import mp4boxes as mb

_TOP = {b"ftyp", b"styp", b"moov", b"mdat", b"moof", b"sidx", b"mfra"}
_KEEP = {b"moof": {b"mfhd", b"traf"},
         b"traf": {b"tfhd", b"tfdt", b"trun", b"sbgp", b"sgpd", b"subs", b"sdtp"}}
_CRYPT = {b"senc", b"saio", b"saiz"}
_LABELS = {b"sidx": "Segmentindex (sidx)", b"mfra": "Sprungindex (mfra)"}


def _flags(data, box: Box) -> int:
    if box.end - box.data < 4:
        raise Mp4Error(f"Kasten {box.name()} ist zu kurz")
    return int.from_bytes(data[box.data + 1:box.data + 4], "big")


def _need(box: Box, n: int) -> None:
    if box.end - box.data < n:
        raise Mp4Error(f"Kasten {box.name()} im Fragment ist abgeschnitten")


@dataclass
class Run:
    box: Box
    start: int  # Lage der Daten im Original
    size: int


@dataclass
class Traf:
    box: Box
    tid: int
    flags: int
    runs: list[Run]
    keep: bool = True


@dataclass
class Frag:
    box: Box
    trafs: list[Traf]


class Fragments:
    """Alle ``moof`` einer Datei, gelesen samt Datenlage jedes ``trun``."""

    def __init__(self, mv: Movie) -> None:
        self.mv = mv
        d = mv.data
        mvex = mv.moov.child(b"mvex")
        self.trex: dict[int, Box] = {}
        for c in mvex.children if mvex else []:
            if c.type == b"trex":
                self.trex[_trex_id(d, c)] = c
        keep = {t.tid for t in mv.tracks if t.keep}
        self._moofs = [b.start for b in mv.top if b.type == b"moof"]
        self._starts = [s for s, _e in mv.mdats]
        self.frags = []
        for b in mv.top:
            if b.type == b"moof":
                f = self._moof(b, keep, False)
                if not self._inside(f) and self._inside(alt := self._moof(b, keep, True)):
                    f = alt
                self.frags.append(f)

    def _inside(self, f: Frag) -> bool:
        """True, wenn alle Daten des Fragments in einem mdat zwischen diesem und dem nächsten moof liegen."""
        mdats, starts = self.mv.mdats, self._starts
        k = bisect.bisect_right(self._moofs, f.box.start)
        limit = self._moofs[k] if k < len(self._moofs) else len(self.mv.data)
        for tr in f.trafs:
            for r in tr.runs:
                i = bisect.bisect_right(starts, r.start) - 1
                if r.size and (i < 0 or r.start + r.size > mdats[i][1] or not f.box.end <= r.start
                               or r.start + r.size > limit):
                    return False
        return True

    def _default(self, tid: int, field: int) -> int | None:
        """Vorgabe aus ``trex``: 0 = Sample-Eintrag, 1 = Dauer, 2 = Größe, 3 = Flags."""
        t = self.trex.get(tid)
        return None if t is None else struct.unpack_from(">I", self.mv.data, t.data + 8 + 4 * field)[0]

    def _moof(self, moof: Box, keep: set[int], relative: bool) -> Frag:
        """``relative``: Versatz jedes traf ab Beginn des moof (so lesen manche Player, z. B. Chromium), statt nach
        Norm ab dem Ende der Daten des vorigen traf, wenn tfhd keine Basis angibt."""
        d = self.mv.data
        if not moof.children:  # nur einmal zerlegen: beide Lesarten müssen dieselben Kästen sehen
            moof.children, pos, _ = _boxes(d, moof.data, moof.end)
            moof.junk = moof.end - pos
        trafs: list[Traf] = []
        prev_end: int | None = None
        for c in moof.children:
            if c.type != b"traf":
                continue
            if not c.children:
                c.children, pos, _ = _boxes(d, c.data, c.end)
                c.junk = c.end - pos
            tfhd = c.child(b"tfhd")
            if tfhd is None:
                raise Mp4Error("Fragment ohne Spurkopf (tfhd)")
            flags = _flags(d, tfhd)
            _need(tfhd, 8 + 8 * (flags & 1) + 4 * sum(bool(flags & f) for f in (2, 8, 0x10, 0x20)))
            tid = struct.unpack_from(">I", d, tfhd.data + 4)[0]
            p = tfhd.data + 8
            base = moof.start
            if flags & 1:
                base = struct.unpack_from(">Q", d, p)[0]
                p += 8
            elif not flags & 0x20000 and prev_end is not None and not relative:
                base = prev_end  # Daten folgen auf die des vorigen traf
            p += 4 * bool(flags & 2) + 4 * bool(flags & 8)
            size = struct.unpack_from(">I", d, p)[0] if flags & 0x10 else self._default(tid, 2)
            runs, cur = [], base
            for r in c.children:
                if r.type == b"trun":
                    run = self._trun(r, cur, base, size, tid)
                    runs.append(run)
                    cur = run.start + run.size
            prev_end = cur
            trafs.append(Traf(c, tid, flags, runs, tid in keep))
        return Frag(moof, trafs)

    def _trun(self, r: Box, cur: int, base: int, dsize: int | None, tid: int) -> Run:
        d = self.mv.data
        flags = _flags(d, r)
        _need(r, 8)
        n = struct.unpack_from(">I", d, r.data + 4)[0]
        q = r.data + 8
        start = cur
        if flags & 1:
            _need(r, 12)
            start = base + struct.unpack_from(">i", d, q)[0]
            q += 4
        q += 4 * bool(flags & 4)
        k = sum(bool(flags & f) for f in (0x100, 0x200, 0x400, 0x800))  # Felder je Sample
        if q + n * 4 * k > r.end:
            raise Mp4Error("Sample-Tabelle im Fragment (trun) ist abgeschnitten")
        if flags & 0x200:
            size = sum(struct.unpack_from(f">{n * k}I", d, q)[bool(flags & 0x100)::k])
        elif dsize is not None:
            size = n * dsize
        else:
            raise Mp4Error(f"Spur {tid}: Sample-Größen im Fragment fehlen")
        return Run(r, start, size)

    def ranges(self) -> dict[int, list[tuple[int, int]]]:
        out: dict[int, list[tuple[int, int]]] = {}
        for f in self.frags:
            for tr in f.trafs:
                out.setdefault(tr.tid, []).extend((r.start, r.size) for r in tr.runs)
        return out

    def hash(self, tid: int, h) -> None:
        """Prüfsumme der Fragment-Tabellen und -Daten einer Spur (ohne die Datenverweise, die sich ändern)."""
        d = self.mv.data
        t = self.trex.get(tid)
        h.update(bytes(d[t.data:t.end]) if t else b"-")
        for f in self.frags:
            for tr in f.trafs:
                if tr.tid != tid:
                    continue
                for c in tr.box.children:
                    raw = bytes(d[c.data:c.end])
                    if c.type == b"tfhd":
                        raw = raw[:1] + bytes([raw[1] & 0xFD]) + raw[2:]  # default-base-is-moof
                        if tr.flags & 1:
                            raw = raw[:8] + raw[16:]  # Basis-Versatz
                    elif c.type == b"trun":
                        if int.from_bytes(raw[1:4], "big") & 1:
                            raw = raw[:8] + raw[12:]  # Daten-Versatz
                        raw = raw[:3] + bytes([raw[3] & 0xFE]) + raw[4:]
                    elif c.type not in _KEEP[b"traf"]:
                        continue
                    h.update(c.type + len(raw).to_bytes(8, "big") + raw)
                for r in tr.runs:
                    h.update(r.size.to_bytes(8, "big"))
                    for pos in range(r.start, r.start + r.size, mb._BLOCK):
                        end = min(pos + mb._BLOCK, r.start + r.size)
                        h.update(d[pos:end])
                        progress.advance(end - pos)


class _Layout:
    """Neuer Aufbau: welche Kästen oben bleiben, wohin die Daten wandern, wie die Verweise lauten."""

    def __init__(self, mv: Movie, fr: Fragments) -> None:
        self.mv, self.fr, self.d = mv, fr, mv.data
        self.by_moof = {id(f.box): f for f in fr.frags}
        self.order = [b for b in mv.top if b.type in _TOP]
        self.w = _Writer(mv)
        for b in mv.top:
            if b.type not in _TOP:
                self.w.drop(b, [])
        self.removed: list[str] = []  # Entferntes oben und in moof sammelt self.w
        self.add: set[int] = set()  # trun, die einen Daten-Versatz bekommen
        self._mdats()
        self.sidx = {id(b): self._sidx_ok(b) for b in self.order if b.type == b"sidx"}
        for b in self.order:
            if b.type == b"sidx" and not self.sidx[id(b)]:
                self.removed.append(f"{_LABELS[b'sidx']} – ließ sich nicht anpassen, zum Abspielen nicht nötig")
        self.order = [b for b in self.order if b.type != b"sidx" or self.sidx[id(b)]]

    # -- Daten ------------------------------------------------------------------------------------------------
    def _mdats(self) -> None:
        """Je mdat die Bereiche, die bleiben, und die neue Lage (relativ zum mdat-Inhalt) jedes Bereichs."""
        mv = self.mv
        mdats = [b for b in mv.top if b.type == b"mdat"]
        starts = [b.data for b in mdats]
        items: list[tuple[int, int, object]] = []
        for t in mv.tracks:
            if t.keep:
                items += [(o, s, ("c", t.tid, i)) for i, (o, s) in enumerate(t.chunks)]
        for f in self.fr.frags:
            for tr in f.trafs:
                if tr.keep:
                    items += [(r.start, r.size, id(r)) for r in tr.runs if r.size]
        groups: dict[int, list[tuple[int, int, object]]] = {}
        for off, size, key in items:
            i = bisect.bisect_right(starts, off) - 1
            if i < 0 or off + size > mdats[i].end:
                if off + size > len(mv.data):
                    raise Mp4Error("Daten fehlen (Datei abgeschnitten)")
                raise Mp4Error("Daten eines Fragments liegen außerhalb von mdat")
            groups.setdefault(i, []).append((off, size, key))
        self.rel: dict[object, tuple[int, int]] = {}  # Schlüssel → (mdat-Nummer, Lage im neuen mdat)
        self.pieces: list[list[tuple[int, int]]] = []
        kept = 0
        for i in range(len(mdats)):
            pieces: list[tuple[int, int]] = []
            pos, last = 0, (-1, -1, -1)
            for off, size, key in sorted(groups.get(i, []), key=lambda x: x[:2]):
                if (off, size) == last[:2]:
                    self.rel[key] = (i, last[2])
                    continue
                if pieces and off < pieces[-1][0] + pieces[-1][1]:
                    raise Mp4Error("Datenblöcke der Spuren überlappen sich")
                self.rel[key] = (i, pos)
                if pieces and pieces[-1][0] + pieces[-1][1] == off:
                    pieces[-1] = (pieces[-1][0], pieces[-1][1] + size)
                else:
                    pieces.append((off, size))
                last = (off, size, pos)
                pos += size
            kept += pos
            self.pieces.append(pieces)
        self.mdat_no = {id(b): i for i, b in enumerate(mdats)}
        ranges = self.fr.ranges()
        for t in mv.tracks:
            ranges.setdefault(t.tid, []).extend(t.chunks)
        self.ranges = ranges
        self.removed += mb.dropped_tracks(mv, ranges)
        if lost := sorted({tr.tid for f in self.fr.frags for tr in f.trafs} - {t.tid for t in mv.tracks}):
            self.removed.append(f"Fragmente ohne Spurbeschreibung (Spur {', '.join(map(str, lost))})")
        dropped = sum(r.size for f in self.fr.frags for tr in f.trafs if not tr.keep for r in tr.runs)
        dropped += sum(s for t in mv.tracks if not t.keep for _o, s in t.chunks)
        total = sum(b.end - b.data for b in mdats)
        if (rest := total - kept - dropped) > 0:
            self.removed.append(f"Nicht zugeordnete Daten im mdat ({rest} Bytes)")

    # -- Verweise auf Positionen (sidx, mfra) ---------------------------------------------------------------
    def _bounds(self) -> list[int]:
        return [b.start for b in self.mv.top] + [len(self.mv.data) - self.mv.tail]

    def _sidx_refs(self, b: Box) -> tuple[int, int, list[int]] | None:
        """(Version, Lage der Felder ab Versatz, [Grenzen im Original]) oder None, wenn unlesbar."""
        d = self.d
        if b.end - b.data < 4:
            return None
        v = d[b.data]
        p = b.data + 16 + (4 if v else 0)  # Version/Flags, reference_ID, timescale, earliest_presentation_time
        if p + (8 if v else 4) + 4 > b.end:
            return None
        first = struct.unpack_from(">Q" if v else ">I", d, p)[0]
        n = struct.unpack_from(">H", d, p + (8 if v else 4) + 2)[0]
        q = p + (8 if v else 4) + 4
        if q + 12 * n != b.end:
            return None
        edges = [b.end + first]
        for i in range(n):
            edges.append(edges[-1] + (struct.unpack_from(">I", d, q + 12 * i)[0] & 0x7FFFFFFF))
        return v, p, edges

    def _sidx_ok(self, b: Box) -> bool:
        info = self._sidx_refs(b)
        if info is None or struct.unpack_from(">I", self.d, b.data + 4)[0] not in {t.tid for t in self.mv.tracks
                                                                                  if t.keep}:
            return False
        bounds = set(self._bounds())
        return all(e in bounds for e in info[2])

    def _newpos(self, old: int, new_start: dict[int, int], end: int) -> int:
        """Neue Lage einer Kastengrenze des Originals (entfernte Kästen: Beginn des nächsten, der bleibt)."""
        i = bisect.bisect_left(self._kept, old)  # Anfänge der Kästen, die bleiben (build)
        return new_start[id(self.order[i])] if i < len(self._kept) else end

    def _sidx(self, b: Box, start: int, new_start: dict[int, int], end: int) -> bytes:
        v, p, edges = self._sidx_refs(b)
        raw = bytearray(self.d[b.start:b.end])
        anchor = start + (b.end - b.start)
        new = [self._newpos(e, new_start, end) for e in edges]
        k = p - b.start
        first = new[0] - anchor
        if v:
            struct.pack_into(">Q", raw, k, first)
        elif first > _U32:
            raise Mp4Error("Segmentindex (sidx) lässt sich nicht anpassen")
        else:
            struct.pack_into(">I", raw, k, first)
        q = k + (8 if v else 4) + 4
        for i in range(len(edges) - 1):
            size = new[i + 1] - new[i]
            if not 0 <= size < 1 << 31:
                raise Mp4Error("Segmentindex (sidx) lässt sich nicht anpassen")
            typ = struct.unpack_from(">I", raw, q + 12 * i)[0] & 0x80000000
            struct.pack_into(">I", raw, q + 12 * i, typ | size)
        return bytes(raw)

    def _mfra(self, b: Box, new_start: dict[int, int] | None, starts: dict[int, int] | None) -> bytes | None:
        """Neuer Sprungindex; None, wenn er sich nicht zuordnen lässt."""
        d = self.d
        kids, _pos, _ = _boxes(d, b.data, b.end)
        keep = {t.tid for t in self.mv.tracks if t.keep}
        moofs = {f.box.start: f for f in self.fr.frags}
        parts = []
        for c in kids:
            if c.type != b"tfra":
                continue
            if c.end - c.data < 16:
                return None
            v = d[c.data]
            tid, sizes, n = struct.unpack_from(">III", d, c.data + 4)
            if tid not in keep:
                continue
            lt, lr, ls = (sizes >> 4 & 3) + 1, (sizes >> 2 & 3) + 1, (sizes & 3) + 1
            w = (16 if v else 8) + lt + lr + ls
            if c.data + 16 + n * w != c.end:
                return None
            out = bytearray(d[c.data:c.end])
            for i in range(n):
                q = 16 + i * w
                off = struct.unpack_from(">Q" if v else ">I", out, q + (8 if v else 4))[0]
                f = moofs.get(off)
                tq = q + (16 if v else 8)
                traf = int.from_bytes(out[tq:tq + lt], "big")
                if f is None:
                    return None
                if new_start is None:
                    continue
                new_off = new_start[id(f.box)]
                if not v and new_off > _U32:
                    return None
                struct.pack_into(">Q" if v else ">I", out, q + (8 if v else 4), new_off)
                # Nummer des traf im moof (ffmpeg schreibt immer 1): auf die übrigen traf umzählen
                new_traf = max(1, sum(tr.keep for tr in f.trafs[:traf]))
                out[tq:tq + lt] = new_traf.to_bytes(lt, "big")
            parts.append(_box(b"tfra", bytes(out)))
        body = b"".join(parts)
        mfro = struct.pack(">I4sII", 16, b"mfro", 0, len(body) + 8 + 16)
        return _box(b"mfra", body + mfro)

    # -- moof ------------------------------------------------------------------------------------------------
    def _walk(self, f: Frag, start: int, pos: dict[int, int] | None):
        """Je übrigem traf: (traf, Basis, [(trun, neue Lage, Lage ohne Versatz-Feld)]).

        Basis ist in der Kopie immer der Beginn des moof: eigene Basis → wird darauf gesetzt; sonst ab dem zweiten
        traf default-base-is-moof (``_traf``), damit Player mit und ohne Norm-Regel dasselbe lesen."""
        for tr in f.trafs:
            if not tr.keep:
                continue
            cur, runs = start, []
            for r in tr.runs:
                at = pos.get(id(r), cur) if pos is not None else cur
                runs.append((r, at, cur))
                cur = at + r.size
            yield tr, start, runs

    def _moof(self, f: Frag, start: int, pos: dict[int, int] | None, report: bool) -> bytes:
        d, parts = self.d, []
        walked = {id(tr.box): (tr, base, runs) for tr, base, runs in self._walk(f, start, pos)}
        first = True
        for c in f.box.children:
            if c.type == b"traf":
                if id(c) not in walked:
                    continue
                tr, base, runs = walked[id(c)]
                parts.append(self._traf(tr, start, base, runs, report, first))
                first = False
            elif c.type in _KEEP[b"moof"]:
                parts.append(bytes(d[c.start:c.end]))
            elif report:
                self.w.drop(c, ["moof"])
        if report and f.box.junk and any(d[f.box.end - f.box.junk:f.box.end]):
            self.removed.append(f"Unlesbare Daten (moof, {f.box.junk} Bytes)")
        return _box(b"moof", b"".join(parts))

    def _traf(self, tr: Traf, start: int, base: int, runs: list, report: bool, first: bool) -> bytes:
        d, parts = self.d, []
        new = {id(r.box): (at, cur) for r, at, cur in runs}
        for c in tr.box.children:
            raw = bytearray(d[c.start:c.end])
            k = c.data - c.start
            if c.type == b"tfhd" and tr.flags & 1:
                struct.pack_into(">Q", raw, k + 8, start)
            elif c.type == b"tfhd" and not tr.flags & 0x20000 and not first:
                raw[k + 1] |= 0x02  # default-base-is-moof
            elif c.type == b"trun":
                at, cur = new[id(c)]
                fl = int.from_bytes(raw[k + 1:k + 4], "big")
                if fl & 1 or id(c) in self.add:
                    off = at - base
                    if not -(1 << 31) <= off < 1 << 31:
                        raise Mp4Error("Daten eines Fragments liegen zu weit von seinem Kopf entfernt")
                    rest = raw[k + 12:] if fl & 1 else raw[k + 8:]
                    raw = raw[:k] + bytes([raw[k]]) + (fl | 1).to_bytes(3, "big") + raw[k + 4:k + 8] \
                        + struct.pack(">i", off) + rest
                    parts.append(_box(b"trun", bytes(raw[k:])))
                    continue
            elif c.type not in _KEEP[b"traf"]:
                if report:
                    self.w.drop(c, ["moof", "traf"])
                continue
            parts.append(bytes(raw))
        if report and tr.box.junk and any(d[tr.box.end - tr.box.junk:tr.box.end]):
            self.removed.append(f"Unlesbare Daten (moof/traf, {tr.box.junk} Bytes)")
        return _box(b"traf", b"".join(parts))

    # -- Zusammensetzen --------------------------------------------------------------------------------------
    def build(self) -> tuple[list[bytes | tuple[int, int]], _Writer]:
        mv = self.mv
        co64 = {t.tid: t.co64 for t in mv.tracks}
        mfra_ok = {id(b): self._mfra(b, None, None) is not None for b in self.order if b.type == b"mfra"}
        for b in self.order:
            if b.type == b"mfra" and not mfra_ok[id(b)]:
                self.removed.append(f"{_LABELS[b'mfra']} – ließ sich nicht anpassen, zum Abspielen nicht nötig")
        order = self.order = [b for b in self.order if b.type != b"mfra" or mfra_ok[id(b)]]
        self._kept = [b.start for b in order]
        for _ in range(8):
            # 1. Größen (Inhalte mit Platzhaltern)
            sizes: dict[int, int] = {}
            for b in order:
                if b.type == b"moov":
                    sizes[id(b)] = len(self._moov(co64, {}).moov)
                elif b.type == b"moof":
                    sizes[id(b)] = len(self._moof(self.by_moof[id(b)], 0, None, False))
                elif b.type == b"mdat":
                    sizes[id(b)] = self._mdat_hdr(b) + self._payload(b)
                elif b.type == b"mfra":
                    sizes[id(b)] = len(self._mfra(b, None, None))
                else:
                    sizes[id(b)] = b.end - b.start
            # 2. Lage
            new_start, p = {}, 0
            for b in order:
                new_start[id(b)] = p
                p += sizes[id(b)]
            end = p
            data_at = {self.mdat_no[id(b)]: new_start[id(b)] + self._mdat_hdr(b) for b in order if b.type == b"mdat"}
            pos = {k: data_at[i] + r for k, (i, r) in self.rel.items()}
            # 3. Prüfen: 64-Bit-Offsets im moov, fehlende Versatz-Felder
            more = False
            for t in mv.tracks:
                if t.keep and not co64[t.tid] and any(pos[("c", t.tid, i)] > _U32 for i in range(len(t.chunks))):
                    co64[t.tid] = more = True
            for b in order:
                if b.type == b"moof":
                    for _tr, _base, runs in self._walk(self.by_moof[id(b)], new_start[id(b)], pos):
                        for r, at, cur in runs:
                            if at != cur and id(r.box) not in self.add:
                                self.add.add(id(r.box))
                                more = True
            if not more:
                break
        # 4. endgültig schreiben
        final = self._moov(co64, pos)
        parts: list[bytes | tuple[int, int]] = []
        for b in order:
            s = new_start[id(b)]
            if b.type == b"moov":
                parts.append(final.moov)
            elif b.type == b"moof":
                parts.append(self._moof(self.by_moof[id(b)], s, pos, True))
            elif b.type == b"mdat":
                n = self._payload(b)
                parts.append(struct.pack(">I4sQ", 1, b"mdat", n + 16) if self._mdat_hdr(b) == 16
                             else struct.pack(">I4s", n + 8, b"mdat"))
                parts += self.pieces[self.mdat_no[id(b)]]
            elif b.type == b"sidx":
                parts.append(self._sidx(b, s, new_start, end))
            elif b.type == b"mfra":
                parts.append(self._mfra(b, new_start, None))
            else:
                parts.append((b.start, b.end - b.start))
        return parts, final

    def _payload(self, b: Box) -> int:
        return sum(s for _o, s in self.pieces[self.mdat_no[id(b)]])

    def _mdat_hdr(self, b: Box) -> int:
        return 16 if self._payload(b) + 8 > _U32 else 8

    def _moov(self, co64: dict[int, bool], pos: dict) -> _Writer:
        wr = _Writer(self.mv)
        wr.co64 = dict(co64)
        for t in self.mv.tracks:
            if t.keep:
                wr.offsets[t.tid] = [pos.get(("c", t.tid, i), 0) for i in range(len(t.chunks))]
        wr.moov = wr.build(self.mv.moov, [])
        return wr


def plan(mv: Movie) -> Plan:
    fr = Fragments(mv)
    for t in mv.tracks:
        if not t.keep:
            continue
        stsd = bytes(_stsd(mv.data, t))
        crypt = len(stsd) >= 16 and stsd[12:15] == b"enc"
        crypt |= any(c.type in _CRYPT for f in fr.frags for tr in f.trafs if tr.tid == t.tid for c in tr.box.children)
        if crypt:
            raise Mp4Error(f"Spur {t.tid} ist verschlüsselt (Kopierschutz); solche Dateien werden nicht unterstützt")
    lay = _Layout(mv, fr)
    parts, final = lay.build()
    notes = []
    if mv.cut:
        notes.append("Die Datei scheint abgeschnitten (mdat endet früher als angegeben); übernommen wurde, was da ist.")
    removed = mb.summary(mv, lay.w.removed + lay.removed + final.removed, final)
    notes += mb.track_notes(mv, lay.ranges)
    return Plan(parts, removed, notes)
