"""M3a2: M4A bereinigen ohne ffmpeg (MP4-Container in reinem Python umbauen).

Canary-Methode (PLAN.md Abschnitt 8). Testdateien in reinem Python (``fixtures_m3a2``), nur ausgedachte Daten.
Randfälle stehen in TESTLISTE.md Abschnitt 3 (TB1).
"""

from __future__ import annotations

import struct
from pathlib import Path

import fixtures_m3a2 as F

from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, ERROR
from remmeta.handlers import mp4boxes

PARTS = ["Füllbereich (free, 21 Bytes)", "Herstellerdaten (uuid, z. B. XMP) (uuid)",
         "Nutzerangaben (Titel, Künstler, Ort, Gerät, Kapitel …) (moov/trak/udta)",
         "Nutzerangaben (Titel, Künstler, Ort, Gerät, Kapitel …) (moov/udta)",
         "Spur 2: Kapitelspur (Text), samt 42 Bytes Daten", "Nicht zugeordnete Daten im mdat (54 Bytes)",
         "Erstell- und Änderungszeiten auf 0 gesetzt (mvhd, tkhd, mdhd)", "Handler-Namen geleert (1)",
         "Daten hinter dem letzten Kasten (19 Bytes)"]


def test_canary(tmp_path: Path, exiftool) -> None:
    src = F.m4a(tmp_path / "lied.m4a")
    before = src.read_bytes()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings, rep.residual)
    data = Path(rep.output).read_bytes()
    assert b"RMCANARY" not in data and b"Mustermann" not in data and b"47.1372" not in data
    assert any("RMCANARY" in v or "Mustermann" in v for v in rep.before.values())
    assert not any("RMCANARY" in v or "Mustermann" in v for v in rep.after.values())
    assert mp4boxes.signature(before) == mp4boxes.signature(data)  # Ton samt Tabellen unverändert
    assert src.read_bytes() == before
    assert rep.removed == PARTS, rep.removed
    mv = mp4boxes.Movie(data)
    assert [b.name() for b in mv.top] == ["ftyp", "mdat", "moov"]
    assert [t.tid for t in mv.tracks] == [1]
    assert mv.mdats[0][1] - mv.mdats[0][0] == sum(map(len, F.AUDIO))  # nur noch die Ton-Chunks


def test_layouts(tmp_path: Path, monkeypatch) -> None:
    """moov vorn, co64, tkhd Version 1: Aufbau bleibt; zweiter Durchlauf ändert nichts. Große Offsets (> 4 GiB,
    hier durch eine kleine Grenze nachgestellt) → stco wird co64, Kästen bekommen 64-Bit-Größen."""
    src = F.m4a(tmp_path / "buch.m4b", moov_first=True, v1=True, wide=True).read_bytes()
    out, _removed, _notes = mp4boxes.rebuild(src)
    mv = mp4boxes.Movie(out)
    assert [b.name() for b in mv.top] == ["ftyp", "moov", "mdat"] and mv.tracks[0].co64
    assert mp4boxes.signature(out) == mp4boxes.signature(src)
    assert mp4boxes.rebuild(out) == (out, [], [])

    plain = F.m4a(tmp_path / "klein.m4a", moov_first=True).read_bytes()
    monkeypatch.setattr(mp4boxes, "_U32", 400)
    big, _r, _n = mp4boxes.rebuild(plain)
    monkeypatch.undo()
    mv = mp4boxes.Movie(big)
    assert mv.tracks[0].co64 and struct.unpack_from(">I", big, mv.moov.start)[0] == 1  # 64-Bit-Größe
    assert mp4boxes.signature(big) == mp4boxes.signature(plain)


def test_errors(tmp_path: Path, exiftool) -> None:
    """Kaputte oder nicht unterstützte Dateien → Fehler mit Meldung, keine Kopie (fragmentierte: test_m3b3)."""
    good = F.m4a(tmp_path / "gut.m4a").read_bytes()
    cut = tmp_path / "abgeschnitten.m4a"  # moov vorn, Daten fehlen
    first = F.m4a(tmp_path / "vorn.m4a", moov_first=True).read_bytes()
    cut.write_bytes(first[:first.index(b"mdat") + 40])
    outside = tmp_path / "ausserhalb.m4a"  # erster Chunk zeigt in den ftyp-Kasten
    i = good.index(b"stco") + 12
    outside.write_bytes(good[:i] + struct.pack(">I", 8) + good[i + 4:])

    for path, msg in ((cut, "abgeschnitten"), (outside, "außerhalb von mdat")):
        rep = clean_file(path, et=exiftool)
        assert rep.status == ERROR and msg in (rep.error or ""), (path.name, rep.error)
        assert rep.output is None
    assert not list(tmp_path.glob("*_clean*"))
