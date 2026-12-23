"""M3b1: MP4/MOV/M4V-Video bereinigen ohne ffmpeg (MP4-Container in reinem Python, stückweise geschrieben).

Canary-Methode (PLAN.md Abschnitt 8). Testdateien in reinem Python (``fixtures_m3b1``), nur ausgedachte Daten.
Randfälle stehen in TESTLISTE.md Abschnitt 3 (TB1).
"""

from __future__ import annotations

import io
from pathlib import Path

import fixtures_m3b1 as F

from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, HINTS
from remmeta.handlers import mp4boxes

CANARIES = (b"RMCANARY", b"Mustermann", b"47.1372", b"iPhone", b"appl")
PARTS = ["Füllbereich (wide, 8 Bytes)", "Metadaten (iTunes-/Apple-Angaben, Cover …) (moov/trak/meta) (2×)",
         "Metadaten (iTunes-/Apple-Angaben, Cover …) (moov/meta)",
         "Nutzerangaben (Titel, Künstler, Ort, Gerät, Kapitel …) (moov/udta)",
         "Spur 3: Metadaten-Spur (z. B. Ort), samt 86 Bytes Daten", "Spur 4: Zeitcode, samt 4 Bytes Daten",
         "Nicht zugeordnete Daten im mdat (27 Bytes)",
         "Erstell- und Änderungszeiten auf 0 gesetzt (mvhd, tkhd, mdhd)", "Handler-Namen geleert (4)",
         "Daten hinter dem letzten Kasten (19 Bytes)"]


def test_canary_iphone_mov(tmp_path: Path, exiftool) -> None:
    """iPhone-artiges MOV: Ort (mebx-Spur, Apple-keys, ©xyz), Gerät, Zeitcode, Handler-Hersteller → alles weg,
    Bild- und Tonspur samt Tabellen unverändert, Nachkontrolle leer."""
    src = F.mov(tmp_path / "IMG_0001.MOV")
    before = src.read_bytes()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings, rep.residual)
    assert rep.kind == "mov"
    data = Path(rep.output).read_bytes()
    assert not [c for c in CANARIES if c in data]
    assert any("47.1372" in v or "iPhone" in v for v in rep.before.values())
    assert mp4boxes.signature(before) == mp4boxes.signature(data)
    assert src.read_bytes() == before
    assert rep.removed == PARTS, rep.removed
    mv = mp4boxes.Movie(data)
    assert [b.name() for b in mv.top] == ["ftyp", "mdat", "moov"]
    assert [(t.tid, t.handler) for t in mv.tracks] == [(1, b"vide"), (2, b"soun")]
    assert mv.tracks[0].box.child(b"tref") is None  # Verweis auf die Zeitcode-Spur fällt mit ihr weg
    assert mv.mdats[0][1] - mv.mdats[0][0] == sum(map(len, F.VIDEO + F.AUDIO))


def test_layouts(tmp_path: Path, exiftool) -> None:
    """QuickTime ohne ftyp mit moov vorn bleibt so; MP4 mit Hersteller-uuid im Sample-Eintrag → bereinigt,
    uuid bleibt (Decoder kann sie brauchen) mit Hinweis. Stückweises Schreiben ergibt dieselbe Datei."""
    old = F.mov(tmp_path / "alt.mov", ftyp=False, moov_first=True).read_bytes()
    p = mp4boxes.plan(old)
    whole = mp4boxes.rebuild(old)[0]
    small = io.BytesIO()
    p.write(old, small, block=5)  # Blöcke kleiner als jeder Chunk
    assert small.getvalue() == whole and p.size() == len(whole)
    mv = mp4boxes.Movie(whole)
    assert [b.name() for b in mv.top] == ["moov", "mdat"]
    assert mp4boxes.signature(whole) == mp4boxes.signature(old)
    again = mp4boxes.plan(whole)
    assert again.removed == [] and again.unchanged(whole) and not p.unchanged(old)
    # direkt anschließende Chunks werden zu einem Bereich zusammengefasst
    assert sum(isinstance(x, tuple) for x in p.parts) == 3

    rep = clean_file(F.mov(tmp_path / "film.m4v", mp4=True, vendor=True), et=exiftool)
    assert rep.status == HINTS and rep.kind == "mp4", (rep.error, rep.warnings)
    assert "Herstellerdaten (uuid)" in rep.warnings[0]
    assert rep.residual == ["Track1:Unknown_uuid"]
    assert b"RMCANARY" not in Path(rep.output).read_bytes()
