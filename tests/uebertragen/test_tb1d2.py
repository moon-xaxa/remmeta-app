"""TB1d2: Befunde aus der Gegenprobe „Übertragen“ mit echten Paaren (PLAN.md Abschnitt 29), nachgebaut.

- Gleichnamige Tags werden als Rohwert kopiert (Brennweite 4.15 kam vorher als 4.2 an).
- Stichwörter (``XMP-dc:Subject``) landen nicht mehr als Beschreibung in Zielen ohne Stichwortfeld (MKV, Vorbis).
- ExifTool-Schreibfehler: ohne angehängten Pfad, bekannte Fälle auf Deutsch.
"""

from __future__ import annotations

from pathlib import Path

from make_fixtures import _exiftool_write
from test_transfer import _new_jpeg, _raw, _transfer

from remmeta.transfer import apply


def test_same_name_tag_copied_as_raw_value(tmp_path: Path) -> None:
    src = _new_jpeg(tmp_path / "quelle.jpg")
    _exiftool_write(src, "-ExifIFD:FocalLength=4.15", "-ExifIFD:FNumber=1.78", "-Make=Testkamera",
                    "-DateTimeOriginal=2024:05:06 07:08:09")
    dst = _new_jpeg(tmp_path / "ziel.jpg")
    plan, res = _transfer(src, dst, preset="alles")
    assert res.failed == res.partial == 0, res.message
    got = _raw(dst, "ExifIFD:FocalLength", "ExifIFD:FNumber")
    assert got["ExifIFD:FocalLength"] == 4.15
    assert got["ExifIFD:FNumber"] == 1.78


def test_keywords_are_not_a_description(tmp_path: Path) -> None:
    import fixtures_m3b2 as F  # mkvmerge-artiges MKV aus M3b2

    src = _new_jpeg(tmp_path / "quelle.jpg")
    _exiftool_write(src, "-XMP-dc:Subject=Stichwort", "-DateTimeOriginal=2024:05:06 07:08:09")
    dst = F.mkv(tmp_path / "ziel.mkv")
    plan, _ = _transfer(src, dst, preset="alles")
    row = plan.row("beschreibung")
    assert row is None or not any(a.source_key == "XMP-dc:Subject" for a in row.actions)


def test_exiftool_error_explained() -> None:
    path = Path("F:/ordner/datei.m4a")
    msg = "Chunk offset in stco atom is outside media data - F:/ordner/datei.m4a"
    out = apply._explain(msg, path)
    assert "ungewöhnlich aufgebaut" in out and "ordner" not in out
    assert apply._explain("Something else - F:/ordner/datei.m4a", path) == "ExifTool: Something else"
