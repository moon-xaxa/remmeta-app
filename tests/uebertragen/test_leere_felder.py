"""Übertragen: „Auch leere Felder im Ziel löschen“ und Hinweis auf verlorene Zusatzdaten (ADS/xattr) des Ziels
(PLAN-UEBERTRAGEN.md Abschnitte 4, 6.7 und 11). Nur ausgedachte Daten.
"""

from __future__ import annotations

import sys
from pathlib import Path

import fixtures_m3a as A
import fixtures_m3b2 as M
import pytest
from make_fixtures import _exiftool_write

from remmeta.handlers import audio
from remmeta.inspect.universal.ads_xattr import fs_extras
from remmeta.transfer.apply import TransferResult, _note_lost_extras, apply_plan
from remmeta.transfer.plan import build_plan


def _jpeg(path: Path, *tags: str) -> Path:
    from PIL import Image

    Image.new("RGB", (32, 24), (90, 90, 160)).save(path, quality=90)
    _exiftool_write(path, "-DateTimeOriginal=2024:05:06 07:08:09", *tags)
    return path


def test_jpeg_alter_ort_wird_geloescht(tmp_path: Path, exiftool) -> None:
    """Quelle ohne Ort, Ziel mit altem Ort: ohne Option bleibt er, mit Option ist er danach weg."""
    src = _jpeg(tmp_path / "quelle.jpg")
    tgt = _jpeg(tmp_path / "ziel.jpg", "-GPSLatitude=47.1234", "-GPSLatitudeRef=N", "-GPSLongitude=19.5678",
                "-GPSLongitudeRef=E", "-XMP-exif:GPSLatitude=47.1234 N", "-Make=RMCANARY_Make")

    ohne = build_plan(src, tgt, preset="datum-ort", et=exiftool)
    assert not ohne.row("ort").usable and not ohne.row("ort").clears

    plan = build_plan(src, tgt, preset="datum-ort", clear_empty=True, et=exiftool)
    ort = plan.row("ort")
    assert ort.usable and ort.clears and ort.selected
    assert {a.conv for a in ort.actions} == {"delete"}
    res = apply_plan(plan, et=exiftool, recent_seconds=0)
    assert res.exit_code == 0, (res.message, res.errors, [(r.key, r.result) for r in plan.rows if r.status != "ok"])
    assert ort.status == "ok" and ort.result == "gelöscht"
    meta = exiftool.read(tgt)
    assert not any("GPS" in k for k in meta), [k for k in meta if "GPS" in k]
    assert meta["IFD0:Make"] == "RMCANARY_Make"  # Gerät war nicht gewählt: bleibt


@pytest.mark.parametrize("ext", ["flac", "wav", "mp3"])
def test_audio_kuenstler_wird_geloescht(tmp_path: Path, exiftool, ext: str) -> None:
    """Eigene Schreiber (Ü4a/Ü4a2): Künstler fehlt in der Quelle → im Ziel gelöscht, der Ton bleibt gleich."""
    src = _jpeg(tmp_path / "quelle.jpg")
    tgt = {"flac": A.flac, "wav": A.wav, "mp3": A.mp3}[ext](tmp_path / f"ziel.{ext}")
    kind = {"flac": "flac", "wav": "wav", "mp3": "mp3"}[ext]
    data = tgt.read_bytes()
    sound = audio._payload(audio._format(kind, data), data)

    plan = build_plan(src, tgt, preset=None, tags=["urheber"], clear_empty=True, et=exiftool)
    row = plan.row("urheber")
    assert row.clears and row.selected, row.reason
    res = apply_plan(plan, et=exiftool, recent_seconds=0)
    assert res.exit_code == 0, (res.message, res.errors, [(a.target, a.reason) for a in row.actions])
    # gelöscht wird im Tag-System, in das remmeta schreibt; ID3v1/APE fasst Übertragen nicht an (Plan Abschnitt 5)
    keys = {"flac": ("Vorbis:Artist",), "wav": ("RIFF:Artist",), "mp3": ("ID3v2_3:Artist", "ID3v2_4:Artist")}[ext]
    meta = exiftool.read(tgt)
    assert not any(k in meta for k in keys), {k: v for k, v in meta.items() if "Artist" in k}
    data = tgt.read_bytes()
    assert audio._payload(audio._format(kind, data), data) == sound


def test_mkv_titel_wird_geloescht(tmp_path: Path, exiftool) -> None:
    """Matroska: Info/Title fällt weg, wenn die Quelle keinen Titel hat; Bild und Ton prüft der Schreiber selbst."""
    src = _jpeg(tmp_path / "quelle.jpg")
    tgt = M.mkv(tmp_path / "ziel.mkv")
    assert b"RMCANARY Urlaub bei Mustermann" in tgt.read_bytes()
    plan = build_plan(src, tgt, preset=None, tags=["beschreibung"], clear_empty=True, et=exiftool)
    assert plan.row("beschreibung").clears
    res = apply_plan(plan, et=exiftool, recent_seconds=0)
    assert res.exit_code == 0, (res.message, res.errors)
    assert b"RMCANARY Urlaub bei Mustermann" not in tgt.read_bytes()


def test_hinweis_verlorene_zusatzdaten() -> None:
    res = TransferResult(plan=None)  # type: ignore[arg-type]
    _note_lost_extras({"Zone.Identifier": 26, "com.apple.metadata:_kMDItemUserTags": 40}, {}, res)
    assert len(res.notes) == 1 and "Zone.Identifier" in res.notes[0] and "Finder-Tags" in res.notes[0]
    res = TransferResult(plan=None)  # type: ignore[arg-type]
    _note_lost_extras({"Zone.Identifier": 26}, {"Zone.Identifier": 26}, res)
    assert res.notes == []


@pytest.mark.skipif(sys.platform != "win32", reason="ADS gibt es nur unter Windows (NTFS)")
def test_ads_des_ziels_beim_schreiben(tmp_path: Path, exiftool) -> None:
    """Ging der Datenstrom beim Schreiben verloren, steht es im Ergebnis; blieb er, gibt es keinen Hinweis."""
    src = _jpeg(tmp_path / "quelle.jpg", "-Make=RMCANARY_Make")
    tgt = _jpeg(tmp_path / "ziel.jpg")
    try:
        with open(f"{tgt}:Zone.Identifier", "w", encoding="ascii") as fh:
            fh.write("[ZoneTransfer]\nZoneId=3\n")
    except OSError:
        pytest.skip("Dateisystem ohne ADS")
    assert "Zone.Identifier" in fs_extras(tgt)
    plan = build_plan(src, tgt, preset=None, tags=["geraet"], et=exiftool)
    res = apply_plan(plan, et=exiftool, recent_seconds=0)
    assert res.written
    lost = "Zone.Identifier" not in fs_extras(tgt)
    assert lost == any("Zone.Identifier" in n for n in res.notes), (lost, res.notes)
