"""TB1d3: Befunde aus dem Gesamttest „Anzeigen und Fenster“ mit echten Dateien (PLAN.md Abschnitt 30), nachgebaut.

- ID3v2.3: ExifTool liest ``TDAT`` als MMTT statt TTMM → „Anzeigen“ zeigte Monat 28.
- Übertragen: Ort einheitlich als Koordinaten; Hinweis, wenn die Quelle zwei Zeitpunkte hat (iPhone-Export).
- Zusammenfassung: ``HostComputer`` (Apple-Modellname) ist keine Seriennummer.
"""

from __future__ import annotations

from pathlib import Path

from make_fixtures import _exiftool_write, make_mov

from remmeta.inspect.engines import _fix_id3v23_date
from remmeta.inspect.special.timeinfo import id3v23_date
from remmeta.transfer import apply_plan, build_plan


def test_id3v23_date() -> None:
    assert id3v23_date("2012", "2801", "1939") == "2012:01:28 19:39:00"  # Norm: TTMM
    assert id3v23_date(2012, "0128", "") == "2012:01:28"  # falsch als MMTT geschrieben, eindeutig
    assert id3v23_date("2012", "3913") == "2012"  # unmöglich → nur das Jahr
    assert id3v23_date("", "2801") is None
    meta = {"Composite:DateTimeOriginal": "2012:28:01 19:39", "ID3v2_3:Year": 2012, "ID3v2_3:Date": "2801",
            "ID3v2_3:Time": "1939"}
    _fix_id3v23_date(meta)
    assert meta["Composite:DateTimeOriginal"] == "2012:01:28 19:39:00"


def test_transfer_two_moments_and_gps_text(tmp_path: Path) -> None:
    src = make_mov(tmp_path / "quelle.mov")
    _exiftool_write(src, "-api", "QuickTimeUTC", "-QuickTime:CreateDate=2024:03:31 16:27:03+02:00",
                    "-Keys:CreationDate=2024:03:28 17:26:17+01:00", "-Keys:GPSCoordinates=47.4928, 19.4932, 520")
    dst = make_mov(tmp_path / "ziel.mp4")
    plan = build_plan(src, dst, preset="datum-ort")
    assert "2 verschiedene Zeitpunkte" in plan.row("aufnahmedatum").note
    ort = plan.row("ort")
    assert ort.source_text == "47.4928, 19.4932, 520 m"
    # ffmpeg hat schon einen anderen Ort ins Ziel geschrieben (3GPP „loci“): wird mit entfernt
    assert [a.target for a in ort.actions if a.conv == "delete"] == ["UserData:LocationInformation"]
    res = apply_plan(plan, recent_seconds=0)
    assert res.failed == 0, res.message
    assert ort.target_text == "47.4928, 19.4932, 520 m"  # nicht ExifTools „47 deg 29' …“


def test_hostcomputer_is_no_serial(tmp_path: Path) -> None:
    from test_transfer import _new_jpeg

    from remmeta.inspect import Options, inspect_path
    from remmeta.inspect.render import render_text

    jpg = _new_jpeg(tmp_path / "foto.jpg")
    _exiftool_write(jpg, "-Make=Apple", "-Model=iPhone RMCANARY", "-IFD0:HostComputer=iPhone RMCANARY")
    text = render_text(inspect_path(jpg, Options()))
    head = text.split("═══")[0]  # nur die Zusammenfassung
    assert "Seriennummer/Kennung" not in head and "iPhone RMCANARY" in head


def test_same_location_in_target_stays(tmp_path: Path) -> None:
    """HandBrake übernimmt den Ort als 3GPP „loci“; ist es derselbe Ort, bleibt der Eintrag."""
    src = make_mov(tmp_path / "quelle.mov")
    _exiftool_write(src, "-Keys:GPSCoordinates=47.1234, 19.5678, 0")
    dst = make_mov(tmp_path / "ziel.mp4")  # ffmpeg schreibt denselben Ort als „loci“
    plan = build_plan(src, dst, preset="datum-ort")
    assert not [a for a in plan.row("ort").actions if a.conv == "delete"]


def test_no_false_embedded_in_jp2_and_ogg_flac() -> None:
    """JPEG 2000 hat seinen ftyp-Kasten an Offset 12, Ogg-FLAC „fLaC“ im ersten Paket: beides gehört zur Datei."""
    import struct

    from remmeta.inspect.universal.signatures import scan_embedded

    jp2 = (b"\x00\x00\x00\x0cjP  \r\n\x87\n" + struct.pack(">I", 20) + b"ftypjp2 \x00\x00\x00\x00jp2 "
           + b"\x00" * 200)
    assert scan_embedded(jp2, len(jp2), "unknown", None, len(jp2))[0] == []
    streaminfo = b"\x00\x00\x00\x22" + struct.pack(">HH", 4096, 4096) + b"\x00" * 30
    ogg = b"OggS\x00\x02" + b"\x00" * 22 + b"\x7fFLAC\x01\x00\x00\x01" + b"fLaC" + streaminfo + b"\x00" * 100
    assert scan_embedded(ogg, len(ogg), "ogg", None, len(ogg))[0] == []
    # Gegenprobe: dasselbe FLAC ohne Ogg-Kopf davor wird gefunden
    plain = b"\x00" * 64 + b"fLaC" + streaminfo + b"\x00" * 100
    assert [k for _, _, k, _ in scan_embedded(plain, len(plain), "unknown", None, len(plain))[0]] == ["flac"]
