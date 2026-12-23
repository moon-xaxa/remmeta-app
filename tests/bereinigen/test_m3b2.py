"""M3b2: MKV/WebM bereinigen ohne ffmpeg (Matroska in reinem Python neu aufgebaut, stückweise geschrieben).

Canary-Methode (PLAN.md Abschnitt 8). Testdateien in reinem Python (``fixtures_m3b2``), nur ausgedachte Daten.
Randfälle stehen in TESTLISTE.md Abschnitt 3 (TB1).
"""

from __future__ import annotations

import io
from pathlib import Path

import fixtures_m3b2 as F
import pytest

from remmeta.core import mediainfo
from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, ERROR, HINTS
from remmeta.handlers import mkvelements as M

CANARIES = (b"RMCANARY", b"Mustermann", b"47.1372", b"mkvmerge", b"libebml", b"Chrome")
PARTS = ["Titel (Title)", "Erstellzeit (DateUTC)", "Muxing-Programm (MuxingApp)", "Schreibprogramm (WritingApp)",
         "Segment-Kennung (SegmentUUID)", "Dateiname (SegmentFilename)",
         "Unbekanntes Element (0x7E7E in Info, 21 Bytes)", "Spur 4: Metadaten-Spur",
         "Unbekanntes Element (0xC8 in BlockGroup, 10 Bytes)", "Kapitel (Chapters)",
         "Tags (Titel, Datum, Encoder, Kommentare …)", "Anhänge (Attachments: 1 Datei, z. B. Schriften oder Cover)",
         "Spurnamen (2)", "Codec-Namen (1)", "Verweise auf Anhänge (1)", "Blöcke der entfernten Spur 4 (2)",
         "Blöcke ohne gültige Spur (2)", "Füllbereiche (Void, 116 Bytes)",
         "Daten hinter dem letzten Element (19 Bytes)"]


def _check_index(data: bytes) -> int:
    """SeekHead und Cues zeigen auf die richtigen Elemente bzw. Blöcke. Ergebnis: Anzahl geprüfter Cue-Einträge."""
    f = M.File(data)
    seg = f.segments[0]
    base = seg.el.data
    at = {k.start - base: k for k in seg.children}
    seek = next(k for k in seg.children if k.id == M.SEEKHEAD)
    for entry in M._children(data, seek.data, seek.end)[0]:
        kids = {k.id: k for k in M._children(data, entry.data, entry.end)[0]}
        target = at[M._uint(data, kids[M.SEEKPOS])]
        assert M.enc_id(target.id) == data[kids[M.SEEKID].data:kids[M.SEEKID].end]
    checked = 0
    for cues in (k for k in seg.children if k.id == M.CUES):
        for cp in M._children(data, cues.data, cues.end)[0]:
            for tp in (k for k in M._children(data, cp.data, cp.end)[0] if k.id == M.CUETRACKPOS):
                kids = {k.id: k for k in M._children(data, tp.data, tp.end)[0]}
                cluster = at[M._uint(data, kids[M.CUECLUSTER])]
                assert cluster.id == M.CLUSTER
                if M.CUEREL in kids:
                    rel = M._uint(data, kids[M.CUEREL])
                    blk = next(b for b in f.blocks(cluster)[0] if b[0].start - cluster.data == rel)
                    assert blk[1] == M._uint(data, kids[M.CUETRACK])
                checked += 1
    return checked


def test_canary_mkv(tmp_path: Path, exiftool) -> None:
    """mkvmerge-artiges MKV: Titel, Datum, Programme, Kennungen, Spurnamen, Ortsspur, Kapitel, Tags, Anhang,
    Füllbereiche, angehängte Daten → alles weg; Bild-, Ton- und Untertitelblöcke unverändert, Sprungmarken stimmen."""
    src = F.mkv(tmp_path / "Urlaub.mkv")
    before = src.read_bytes()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings, rep.residual)
    assert rep.kind == "mkv"
    data = Path(rep.output).read_bytes()
    assert not [c for c in CANARIES if c in data]
    assert any("RMCANARY" in v for v in rep.before.values())
    assert M.signature(before) == M.signature(data)
    assert src.read_bytes() == before
    assert rep.removed == PARTS, rep.removed
    f = M.File(data)
    assert sorted((t.number, t.type) for t in f.segments[0].tracks.values()) == [(1, 1), (2, 2), (3, 0x11)]
    assert [M.enc_id(k.id) for k in f.segments[0].children][:3] == [M.enc_id(i) for i in (M.SEEKHEAD, M.INFO,
                                                                                            M.TRACKS)]
    assert _check_index(data) == 2  # Eintrag zur Ortsspur fällt weg, CueRelativePosition zeigt auf die BlockGroup
    if mediainfo.library_version():  # unabhängige Gegenprobe (ffprobe ist gesperrt)
        kinds = [t["track_type"] for t in mediainfo.read(rep.output)["tracks"]]
        assert kinds == ["General", "Video", "Audio", "Text"]


def test_live_webm(tmp_path: Path, exiftool) -> None:
    """Browser-Aufnahme (Segment und Cluster ohne Größe) → feste Größen, eigener SeekHead; abgeschnitten → Hinweis.
    Stückweises Schreiben ergibt dieselbe Datei, ein zweiter Durchlauf ändert nichts."""
    rep = clean_file(F.live(tmp_path / "aufnahme.webm"), et=exiftool)
    assert rep.status == CLEAN and rep.kind == "webm", (rep.error, rep.warnings, rep.residual)
    assert rep.removed == ["Muxing-Programm (MuxingApp)", "Schreibprogramm (WritingApp)", "Spurnamen (1)"]
    data = Path(rep.output).read_bytes()
    assert F.UNKNOWN not in data and not [c for c in CANARIES if c in data]
    _check_index(data)

    old = F.live(tmp_path / "kaputt.webm", cut=5).read_bytes()
    p = M.plan(old)
    whole = M.rebuild(old)[0]
    small = io.BytesIO()
    p.write(old, small, block=3)
    assert small.getvalue() == whole and p.size() == len(whole)
    assert p.notes and "abgeschnitten" in p.notes[0]
    sig_old, sig_new = M.signature(old), M.signature(whole)
    assert sig_old == sig_new  # der abgeschnittene letzte Block zählt in beiden nicht
    again = M.plan(whole)
    assert again.removed == [] and again.unchanged(whole) and not p.unchanged(old)
    rep = clean_file(tmp_path / "kaputt.webm", et=exiftool)
    assert rep.status == HINTS and "abgeschnitten" in rep.warnings[0]


@pytest.mark.parametrize("make, message", [
    (lambda d: d[:len(F.header()) + 30], "abgeschnitten"),  # Segment endet mitten im SeekHead
    (lambda d: F.header() + b"\x18\x53\x80\x67\x80", "Spurliste (Tracks) fehlen"),  # leeres Segment
    (lambda d: b"\x1a\x45\xdf\xa3\x84" + d[5:], "Kein Segment gefunden"),  # Dateikopf zu kurz angegeben
])
def test_errors(tmp_path: Path, exiftool, make, message) -> None:
    good = F.mkv(tmp_path / "gut.mkv", full=False).read_bytes()
    bad = tmp_path / "kaputt.mkv"
    bad.write_bytes(make(good))
    rep = clean_file(bad, et=exiftool)
    assert rep.status == ERROR and message in rep.error, rep.error
    assert rep.output is None
