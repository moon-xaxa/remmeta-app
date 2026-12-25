"""Tests für „Übertragen“ (PLAN-UEBERTRAGEN.md Abschnitt 9). Nur ausgedachte Daten, Dateien im Temp-Ordner.

Echte Paare wie mit HandBrake: Quelle mit Metadaten erzeugen, mit ffmpeg neu kodieren (``-map_metadata -1``,
H.265 über libkvazaar), übertragen, Ziel neu einlesen und vergleichen.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import needs_window
from make_fixtures import _exiftool_write

from remmeta.core import filelock, filetimes, tools
from remmeta.core.exiftool import ExifTool, shared
from remmeta.transfer import apply_plan, build_args, build_plan, select

NS = filetimes.NS
T_CREATED = 1_600_000_000 * NS if filetimes.can_set_created() else None  # 13.09.2020; Linux kann es nicht setzen
T_MODIFIED = 1_600_003_600 * NS
T_ACCESSED = 1_600_007_200 * NS
APPLE_DATE = "2024:05:06 07:08:09+02:00"  # = 05:08:09 UTC


# --- Hilfen -------------------------------------------------------------------------------------------


def _ffmpeg(*args: str) -> None:
    proc = tools.run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", *args], timeout=180)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


def _raw(path: Path, *tags: str, extra: tuple[str, ...] = ()) -> dict:
    """Rohwerte (-n) ohne QuickTimeUTC: QuickTime-Zeiten erscheinen so, wie sie in der Datei stehen (UTC).

    Über den stay_open-Kanal (UTF-8), damit auch Pfade mit Umlauten gehen."""
    return shared().read(path, args=("-j", "-a", "-G1", *extra, *(f"-{t}" for t in tags)), numeric=True)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy(src: Path, dst: Path) -> Path:
    dst.write_bytes(src.read_bytes())
    return dst


def _transfer(src: Path, dst: Path, preset="datum", **kw):
    plan = build_plan(src, dst, preset=preset, **kw)
    assert not plan.error, plan.error
    return plan, apply_plan(plan, recent_seconds=0)


def _status(plan) -> dict[str, str]:
    return {r.key: r.status for r in plan.rows if r.selected}


def _streams(path: Path) -> list[str]:
    proc = tools.run("ffprobe", ["-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path])
    return proc.stdout.decode().split()


def _duration(path: Path) -> float:
    proc = tools.run("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(proc.stdout.decode().strip())


# --- Testdateien ------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("uebertragen")
    out: dict[str, Path] = {}

    # iPhone-artiges MOV: QuickTime-/Spur-Zeiten (UTC), Keys mit Zone, GPS in Keys und UserData, Gerät
    mov = d / "IMG_0001.mov"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=2", "-f", "lavfi", "-i",
            "sine=duration=2", "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(mov))
    _exiftool_write(mov, "-api", "QuickTimeUTC", f"-QuickTime:CreateDate={APPLE_DATE}",
                    f"-QuickTime:ModifyDate={APPLE_DATE}", f"-TrackCreateDate={APPLE_DATE}",
                    f"-MediaCreateDate={APPLE_DATE}", f"-Keys:CreationDate={APPLE_DATE}",
                    "-Keys:GPSCoordinates=47.1234, 19.5678, 520", "-UserData:GPSCoordinates=47.1234, 19.5678, 520",
                    "-Keys:Make=Apple", "-Keys:Model=iPhone RMCANARY", "-Keys:Software=17.4",
                    "-Keys:ContentIdentifier=RMCANARY-LIVE-1")
    filetimes.set_times(mov, created=T_CREATED, modified=T_MODIFIED, accessed=T_ACCESSED)
    out["mov"] = mov

    # „HandBrake“: neu kodiert (H.265), ohne Metadaten. macOS: Encoder des Systems; sonst kvazaar ohne AVX2, das in
    # diesem ffmpeg-Bau sonst abstürzt.
    hb = d / "IMG_0001_klein.mp4"
    h265 = (["hevc_videotoolbox", "-allow_sw", "1", "-tag:v", "hvc1"] if sys.platform == "darwin"
            else ["libkvazaar", "-kvazaar-params", "cpuid=0"])
    _ffmpeg("-i", str(mov), "-map_metadata", "-1", "-c:v", *h265, "-c:a", "aac", str(hb))
    out["hb"] = hb

    # Kamera-MP4 ohne Keys: nur QuickTime-UTC + ©day
    cam = d / "kamera.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=1", "-c:v", "mpeg4", str(cam))
    _exiftool_write(cam, "-api", "QuickTimeUTC", f"-QuickTime:CreateDate={APPLE_DATE}",
                    "-UserData:DateTimeOriginal=2024:05:06 07:08:09+02:00", "-UserData:Make=RMCANARY Cam")
    out["cam"] = cam

    # Foto ohne Zone, mit GPS-Zeit (Zone daraus ableitbar), Orientierung 6, Vorschaubild, Kameradaten
    from PIL import Image

    jpg = d / "foto.jpg"
    Image.new("RGB", (96, 64), (180, 40, 40)).save(jpg, quality=90)
    thumb = d / "_t.jpg"
    Image.new("RGB", (16, 16), (0, 0, 255)).save(thumb)
    _exiftool_write(jpg, "-DateTimeOriginal=2024:05:06 07:08:09", "-CreateDate=2024:05:06 07:08:09",
                    "-ModifyDate=2024:05:07 10:00:00", "-GPSLatitude=33.865143", "-GPSLatitudeRef=S",
                    "-GPSLongitude=151.2099", "-GPSLongitudeRef=W", "-GPS:GPSAltitude=12.5", "-GPS:GPSAltitudeRef#=1",
                    "-GPSDateStamp=2024:05:06", "-GPSTimeStamp=05:08:09", "-Make=RMCANARY_Make",
                    "-Model=RMCANARY_Model", "-Artist=Max Mustermann", "-ExposureTime=0.004", "-FNumber=2.8",
                    "-ISO=200", "-Orientation#=6", "-XMP-dc:Subject=Urlaub", "-XMP-dc:Subject=Strand",
                    "-IFD0:Software=RMCANARY_Firmware", f"-ThumbnailImage<={thumb}")
    thumb.unlink()
    out["jpg"] = jpg

    # Foto ohne jede Zone und ohne GPS
    nozone = d / "ohne_zone.jpg"
    Image.new("RGB", (64, 48), (10, 120, 10)).save(nozone)
    _exiftool_write(nozone, "-DateTimeOriginal=2023:12:24 18:30:00")
    out["nozone"] = nozone

    # M4A mit Titel/Interpret
    m4a = d / "ton.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=duration=1", "-c:a", "aac", str(m4a))
    _exiftool_write(m4a, "-api", "QuickTimeUTC", f"-QuickTime:CreateDate={APPLE_DATE}",
                    "-ItemList:Title=RMCANARY Titel", "-ItemList:Artist=Max Mustermann")
    out["m4a"] = m4a
    return out


@pytest.fixture
def pair(base, tmp_path):
    """Kopien in einen eigenen Ordner, damit jeder Test frische Dateien hat."""

    def make(src: str, dst: str, dst_name: str | None = None) -> tuple[Path, Path]:
        s = _copy(base[src], tmp_path / f"Quelle äöü {base[src].name}")
        filetimes.set_times(s, created=T_CREATED, modified=T_MODIFIED, accessed=T_ACCESSED)
        t = _copy(base[dst], tmp_path / (dst_name or f"Ziel 日本 € {base[dst].name}"))
        return s, t

    return make


def _new_jpeg(path: Path, size=(96, 64)) -> Path:
    """„Bearbeitetes“ JPEG: mit Pillow neu gespeichert, ohne Metadaten."""
    from PIL import Image

    Image.new("RGB", size, (20, 20, 200)).save(path, quality=85)
    return path


# --- Hauptfall: MOV → MP4 (HandBrake) ------------------------------------------------------------------


def test_mov_to_handbrake_mp4_datum(pair):
    src, dst = pair("mov", "hb")
    src_sha = _sha(src)
    src_times = filetimes.read(src)
    streams, dur = _streams(dst), _duration(dst)

    plan, res = _transfer(src, dst, "datum")
    t = filetimes.read(dst)  # sofort: jedes spätere Lesen (auch durch ExifTool) kann die Zugriffszeit ändern
    assert res.exit_code == 0, (res.message, res.errors, [(r.key, r.result) for r in plan.rows if r.selected])
    assert res.written and res.times_set

    raw_src = _raw(src, "QuickTime:CreateDate", "Track1:TrackCreateDate", "Track1:MediaCreateDate")
    raw_dst = _raw(dst, "QuickTime:CreateDate", "QuickTime:ModifyDate", "Track1:TrackCreateDate",
                   "Track2:TrackCreateDate", "Track1:MediaCreateDate", "Keys:CreationDate", "Keys:GPSCoordinates")
    # keine Stundenverschiebung: roher UTC-Wert identisch
    assert raw_src["QuickTime:CreateDate"] == raw_dst["QuickTime:CreateDate"] == "2024:05:06 05:08:09"
    assert raw_dst["Track1:TrackCreateDate"] == raw_dst["Track2:TrackCreateDate"] == "2024:05:06 05:08:09"
    assert raw_dst["Track1:MediaCreateDate"] == "2024:05:06 05:08:09"
    assert raw_dst["Keys:CreationDate"] == APPLE_DATE
    assert "Keys:GPSCoordinates" not in raw_dst  # Ort ist nicht in „Nur Datum“

    # Dateidaten wie die Quelle
    assert T_CREATED is None or filetimes.matches(t.created, T_CREATED, "created")
    assert filetimes.matches(t.modified, T_MODIFIED, "modified")
    # Zugriff: genau der Wert, den remmeta vor dem ersten Lesen an der Quelle vorgefunden hat (der Test selbst hat die
    # Quelle für die Prüfsumme schon gelesen, das ändert unter NTFS deren Zugriffszeit)
    want_access = plan.row("datei_zugriff").fs_value
    assert filetimes.matches(t.accessed, want_access, "accessed")

    # Ziel gültig, Quelle unverändert
    assert _streams(dst) == streams and abs(_duration(dst) - dur) < 0.1
    assert _sha(src) == src_sha
    s2 = filetimes.read(src)
    assert s2.modified == src_times.modified and s2.created == src_times.created
    assert not list(dst.parent.glob("*_exiftool_tmp*"))


def test_mov_to_handbrake_mp4_datum_ort_and_alles(pair):
    src, dst = pair("mov", "hb")
    before = _raw(dst, "Track1:CompressorName", "QuickTime:ImageWidth", "QuickTime:Duration", "Track1:HandlerType",
                  "ItemList:Encoder")
    plan, res = _transfer(src, dst, "datum-ort")
    assert res.exit_code == 0, res.message
    raw = _raw(dst, "Keys:GPSCoordinates", "UserData:GPSCoordinates", "Keys:Make")
    assert raw["Keys:GPSCoordinates"].split()[:2] == ["47.1234", "19.5678"]
    assert raw["UserData:GPSCoordinates"].split()[:2] == ["47.1234", "19.5678"]
    assert "Keys:Make" not in raw

    plan, res = _transfer(src, dst, "alles")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.status != "ok" and r.selected])
    raw = _raw(dst, "Keys:Make", "Keys:Model", "Keys:Software", "Keys:ContentIdentifier")
    assert raw["Keys:Model"] == "iPhone RMCANARY" and raw["Keys:ContentIdentifier"] == "RMCANARY-LIVE-1"
    # Technisches des Ziels unverändert (Ausschlussliste)
    after = _raw(dst, "Track1:CompressorName", "QuickTime:ImageWidth", "QuickTime:Duration", "Track1:HandlerType",
                 "ItemList:Encoder")
    assert before == after
    assert not any(r.key.startswith("weitere:") and "Software" in r.key for r in plan.rows)


def test_camera_mp4_without_keys_no_invented_zone(pair):
    """Kamera-MP4 ohne Keys: QuickTime-Zeit exakt übernehmen, aber keine erfundene Zone in Keys:CreationDate."""
    src, dst = pair("cam", "hb")
    plan, res = _transfer(src, dst, "alles")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.status != "ok" and r.selected])
    raw = _raw(dst, "QuickTime:CreateDate", "Keys:CreationDate", "UserData:DateTimeOriginal", "UserData:Make")
    assert raw["QuickTime:CreateDate"] == "2024:05:06 05:08:09"
    assert "Keys:CreationDate" not in raw  # ©day hat zwar eine Zone, Keys kommt aber nur aus echter Ortszeit
    assert raw["UserData:DateTimeOriginal"].startswith("2024:05:06 07:08:09")
    assert raw["UserData:Make"] == "RMCANARY Cam"


def test_timezone_of_computer_does_not_matter(pair, monkeypatch):
    """Ergebnis bleibt gleich, wenn ExifTool mit einer anderen Rechner-Zeitzone läuft."""
    src, dst = pair("mov", "hb")
    monkeypatch.setenv("TZ", "EST5EDT")
    with ExifTool(timeout=60) as et:
        plan = build_plan(src, dst, preset="datum", et=et)
        assert "-04:00" in et.read(src, args=("-j", "-api", "QuickTimeUTC", "-QuickTime:CreateDate"))[
            "CreateDate"]
        res = apply_plan(plan, et=et, recent_seconds=0)
    assert res.exit_code == 0, res.message
    monkeypatch.delenv("TZ")
    raw = _raw(dst, "QuickTime:CreateDate", "Keys:CreationDate")
    assert raw["QuickTime:CreateDate"] == "2024:05:06 05:08:09"
    assert raw["Keys:CreationDate"] == APPLE_DATE


# --- Zeiten ohne Zone ---------------------------------------------------------------------------------


def test_photo_without_zone_derives_zone_from_gps(pair, tmp_path):
    src, _ = pair("jpg", "hb")
    plan = build_plan(src, _new_jpeg(tmp_path / "bearbeitet.jpg"), preset="datum")
    assert plan.create and plan.create.offset is not None and not plan.create.assumed
    assert plan.create.offset_str() == "+02:00"  # 07:08:09 Ortszeit, GPS 05:08:09 UTC


def test_photo_without_zone_to_jpeg_and_mp4(pair, tmp_path):
    src, hb = pair("nozone", "hb")
    jpg = _new_jpeg(tmp_path / "bearbeitet.jpg")
    plan, res = _transfer(src, jpg, "datum")
    assert res.exit_code == 0, res.message
    raw = _raw(jpg, "ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal")
    assert raw["ExifIFD:DateTimeOriginal"] == "2023:12:24 18:30:00"
    assert "ExifIFD:OffsetTimeOriginal" not in raw  # keine erfundene Zone in EXIF

    plan, res = _transfer(src, hb, "datum")
    assert res.exit_code == 0, res.message
    assert "Zone angenommen" in plan.row("aufnahmedatum").source_text
    raw = _raw(hb, "Keys:CreationDate")
    assert "Keys:CreationDate" not in raw
    shown = _raw(hb, "QuickTime:CreateDate", extra=("-api", "QuickTimeUTC"))["QuickTime:CreateDate"]
    assert shown.startswith("2023:12:24 18:30:00")  # Ortszeit dieses Rechners bleibt die angezeigte Uhrzeit


# --- Bilder ---------------------------------------------------------------------------------------------


def test_jpeg_to_edited_jpeg_alles(pair, tmp_path):
    src, _ = pair("jpg", "hb")
    dst = _new_jpeg(tmp_path / "bearbeitet äöü.jpg")
    plan, res = _transfer(src, dst, "alles")
    bad = [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"]
    assert res.exit_code == 0, (res.message, bad, res.warnings)
    raw = _raw(dst, "IFD0:Make", "IFD0:Model", "IFD0:Artist", "ExifIFD:ExposureTime", "ExifIFD:FNumber",
               "ExifIFD:ISO", "GPS:GPSLatitude", "GPS:GPSLatitudeRef", "GPS:GPSLongitudeRef", "GPS:GPSAltitude",
               "GPS:GPSAltitudeRef", "ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal", "XMP-dc:Subject",
               "IFD0:Orientation", "IFD1:ThumbnailImage", "IFD0:Software")
    assert raw["IFD0:Make"] == "RMCANARY_Make" and raw["IFD0:Artist"] == "Max Mustermann"
    assert raw["ExifIFD:ExposureTime"] == 0.004 and raw["ExifIFD:ISO"] == 200
    assert abs(raw["GPS:GPSLatitude"] - 33.865143) < 1e-5 and raw["GPS:GPSLatitudeRef"] == "S"
    assert raw["GPS:GPSLongitudeRef"] == "W" and raw["GPS:GPSAltitudeRef"] == 1
    assert raw["ExifIFD:DateTimeOriginal"] == "2024:05:06 07:08:09"
    assert raw["ExifIFD:OffsetTimeOriginal"] == "+02:00"  # aus der GPS-Zeit abgeleitet
    assert sorted(raw["XMP-dc:Subject"]) == ["Strand", "Urlaub"]
    # nie übertragen: Drehung, Vorschaubild, Software des Ziels
    assert raw.get("IFD0:Orientation", 1) == 1
    assert "IFD1:ThumbnailImage" not in raw and "IFD0:Software" not in raw


def test_avif_to_jpeg(tmp_path, base):
    """HEIF-Familie (AVIF; HEIC lässt sich ohne pillow-heif nicht erzeugen) → JPEG."""
    from PIL import Image

    avif = tmp_path / "bild.avif"
    Image.new("RGB", (64, 48), (180, 40, 40)).save(avif)
    _exiftool_write(avif, "-DateTimeOriginal=2024:05:06 07:08:09", "-OffsetTimeOriginal=+02:00",
                    "-Make=RMCANARY_Make", "-GPSLatitude=47.1234", "-GPSLatitudeRef=N", "-GPSLongitude=19.5678",
                    "-GPSLongitudeRef=E")
    dst = _new_jpeg(tmp_path / "aus_avif.jpg")
    plan, res = _transfer(avif, dst, "alles")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"])
    raw = _raw(dst, "ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal", "IFD0:Make", "GPS:GPSLatitude")
    assert raw["ExifIFD:OffsetTimeOriginal"] == "+02:00" and raw["IFD0:Make"] == "RMCANARY_Make"
    assert abs(raw["GPS:GPSLatitude"] - 47.1234) < 1e-5


def test_png_target_and_photo_to_video(pair, tmp_path):
    src, hb = pair("jpg", "hb")
    from conftest import make_png

    png = make_png(tmp_path / "ziel.png")
    plan, res = _transfer(src, png, "datum-ort")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"])
    assert _raw(png, "ExifIFD:DateTimeOriginal")["ExifIFD:DateTimeOriginal"] == "2024:05:06 07:08:09"

    plan, res = _transfer(src, hb, "datum-ort")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"])
    assert any("verschiedene Medienarten" in h for h in plan.hints)
    raw = _raw(hb, "Keys:GPSCoordinates", "Keys:CreationDate", "QuickTime:CreateDate")
    lat, lon, alt = (float(x) for x in raw["Keys:GPSCoordinates"].split())
    assert abs(lat + 33.865143) < 1e-5 and abs(lon + 151.2099) < 1e-5 and abs(alt + 12.5) < 0.5
    assert raw["Keys:CreationDate"] == "2024:05:06 07:08:09+02:00"
    assert raw["QuickTime:CreateDate"] == "2024:05:06 05:08:09"


# --- Audio, PDF, nicht beschreibbare Ziele -----------------------------------------------------------


def test_m4a_to_m4a(pair, tmp_path):
    src = pair("m4a", "hb")[0]
    dst = tmp_path / "ziel.m4a"
    _ffmpeg("-i", str(src), "-map_metadata", "-1", "-c:a", "aac", "-b:a", "64k", str(dst))
    plan, res = _transfer(src, dst, "alles")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"])
    raw = _raw(dst, "ItemList:Title", "ItemList:Artist", "QuickTime:CreateDate")
    assert raw["ItemList:Title"] == "RMCANARY Titel" and raw["ItemList:Artist"] == "Max Mustermann"
    assert raw["QuickTime:CreateDate"] == "2024:05:06 05:08:09"


@pytest.mark.parametrize("kind", ["avi"])  # MP3/MKV sind seit Ü4a2/Ü4b beschreibbar (tests/uebertragen/test_u4a2.py, test_u4b.py)
def test_unwritable_target_gets_only_file_times(pair, tmp_path, kind):
    src = pair("mov", "hb")[0]
    dst = tmp_path / f"ziel.{kind}"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:duration=1", "-c:v", "mpeg4", str(dst))
    sha = _sha(dst)
    plan, res = _transfer(src, dst, "alles")
    t = filetimes.read(dst)  # vor jedem weiteren Lesen des Ziels
    row = plan.row("aufnahmedatum")
    assert not row.writable and "nur Dateidaten" in row.reason
    assert set(_status(plan)) - {"datei_erstellt"} == {"datei_geaendert", "datei_zugriff"}
    assert ("datei_erstellt" in _status(plan)) == filetimes.can_set_created()
    assert res.exit_code == 0 and not res.written and res.times_set
    assert _sha(dst) == sha
    assert filetimes.matches(t.modified, T_MODIFIED, "modified")
    # Die Quelle wurde vorher nicht gelesen: ihre Zugriffszeit muss erfasst sein, bevor remmeta sie öffnet
    assert filetimes.matches(t.accessed, T_ACCESSED, "accessed")


def _mini_pdf(path: Path) -> Path:
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    path.write_bytes(out.getvalue())
    return path


def test_pdf_target(pair, tmp_path):
    src = pair("jpg", "hb")[0]
    pdf = _mini_pdf(tmp_path / "ziel.pdf")
    plan, res = _transfer(src, pdf, "alles")
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.selected and r.status != "ok"])
    raw = _raw(pdf, "PDF:CreateDate", "PDF:Author", "XMP-dc:Creator")
    assert raw["PDF:CreateDate"].startswith("2024:05:06 07:08:09+02:00") and raw["PDF:Author"] == "Max Mustermann"
    assert any("PDF" in n for n in res.notes)


# --- Sicherheit -------------------------------------------------------------------------------------------


def test_broken_target_stays_unchanged(pair, tmp_path):
    src, dst = pair("mov", "hb")
    data = dst.read_bytes()
    dst.write_bytes(data[: len(data) // 3])  # abgeschnittenes MP4 (moov fehlt oder ist kaputt)
    sha = _sha(dst)
    mtime = filetimes.read(dst).modified
    plan, res = _transfer(src, dst, "datum")
    assert res.exit_code == 2 and res.errors and not res.written
    assert _sha(dst) == sha
    assert filetimes.read(dst).modified == mtime  # Dateidaten nicht gesetzt, weil das Schreiben scheiterte
    assert not list(tmp_path.glob("*_exiftool_tmp*"))


@pytest.mark.skipif(sys.platform != "win32", reason="Sperren gibt es nur unter Windows")
def test_target_open_in_other_program(pair):
    src, dst = pair("mov", "hb")
    sha = _sha(dst)
    plan = build_plan(src, dst, preset="datum")
    with open(dst, "rb"):  # wie HandBrake: Datei noch geöffnet
        assert filelock.check(dst) == filelock.MSG_OPEN
        res = apply_plan(plan, recent_seconds=0)
    assert res.exit_code == 2 and res.errors == [filelock.MSG_OPEN]
    assert _sha(dst) == sha


@pytest.mark.skipif(sys.platform == "win32", reason="Windows sperrt selbst")
def test_target_written_by_other_program(pair):
    """macOS/Linux: gesperrt, solange ein anderes Programm schreibt; danach sofort wieder frei."""
    dst = pair("mov", "hb")[1]
    code = "import sys; f = open(sys.argv[1], sys.argv[2]); print('offen', flush=True); sys.stdin.read()"
    for mode, expected in (("ab", filelock.MSG_OPEN), ("rb", None)):
        with subprocess.Popen([sys.executable, "-c", code, str(dst), mode], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as proc:
            assert proc.stdout.readline().strip() == b"offen"
            assert filelock.check(dst) == expected
            proc.communicate()
    os.utime(dst)
    assert filelock.check(dst) is None


def test_same_file_is_refused(pair):
    src, _ = pair("mov", "hb")
    other = Path(str(src).upper()) if sys.platform == "win32" else src
    plan = build_plan(src, other)
    assert plan.error == "Quelle und Ziel sind dieselbe Datei."
    assert apply_plan(plan).exit_code == 2


def test_readonly_target(pair):
    src, dst = pair("mov", "hb")
    os.chmod(dst, 0o444)
    try:
        assert filelock.check(dst) in (filelock.MSG_READONLY, filelock.MSG_DENIED)
        _, res = _transfer(src, dst, "datum")
        assert res.exit_code == 2
    finally:
        os.chmod(dst, 0o666)


# --- Auswahl, Dateidaten-Vorschlag, CLI ---------------------------------------------------------------


def test_select_by_tags_and_args(pair):
    src, dst = pair("mov", "hb")
    plan = build_plan(src, dst, preset=None, tags=["ort", "Keys:Make"])
    assert {r.key for r in plan.rows if r.selected} == {"ort", "geraet"}
    geraet = plan.row("geraet")
    assert [a.target for a in geraet.actions if a.selected] == ["Keys:Make"]
    args = build_args(plan)
    assert "-Keys:Make#<Keys:Make#" in args and not any(a.startswith("-Keys:Model") for a in args)
    assert "-Keys:GPSCoordinates=47.1234, 19.5678, 520" in args
    select(plan, "datum")
    assert plan.row("aufnahmedatum").selected and not plan.row("ort").selected


def test_choice_values_and_presets_without_other_fields(tmp_path):
    """Auswahlwerte kommen als Rohwert an; „Weitere Felder“ gehen nur bei „Alles“ mit oder wenn sie genannt sind."""
    from PIL import Image

    src, dst = tmp_path / "quelle.jpg", tmp_path / "ziel.jpg"
    Image.new("RGB", (32, 24), "teal").save(src)
    want = {"ExifIFD:LightSource": 0, "ExifIFD:SensingMethod": 2, "ExifIFD:SceneType": 1, "ExifIFD:CustomRendered": 3,
            "ExifIFD:OwnerName": "RMCANARY_BESITZER"}
    _exiftool_write(src, "-ExifIFD:DateTimeOriginal=2024:05:06 07:08:09", "-GPS:GPSLatitude=47.1", "-GPS:GPSLatitudeRef=N",
                    "-GPS:GPSLongitude=19.5", "-GPS:GPSLongitudeRef=E", "-GPS:GPSSpeed=50", "-GPS:GPSSpeedRef#=K",
                    *(f"-{k}#={v}" for k, v in want.items()))

    def run(**kw):
        Image.new("RGB", (32, 24), "teal").save(dst)
        plan, res = _transfer(src, dst, **kw)
        assert res.exit_code == 0, _status(plan)
        return plan, _raw(dst, "ExifIFD:all", "GPS:all")

    for preset in ("datum", "datum-ort", "ort"):
        plan, got = run(preset=preset)
        assert not any(r.group == "weitere" and r.selected for r in plan.rows)
        assert not want.keys() & got.keys()
        assert got.get("GPS:GPSSpeedRef") == (None if preset == "datum" else "K")
    _, got = run(preset=None, tags=["ExifIFD:SceneType"])
    assert want.keys() & got.keys() == {"ExifIFD:SceneType"}
    _, got = run(preset="alles")
    assert {k: got.get(k) for k in want} == want


def test_iptc_time_without_zone():
    """ExifTool ergänzt die Zone dieses Rechners; das ist keine Abweichung, eine andere Uhrzeit oder Zone schon."""
    from remmeta.transfer.apply import _matches
    from remmeta.transfer.plan import Action

    def ok(expect, got):
        return _matches(Action("IPTC:TimeCreated", "copy", "IPTC:TimeCreated", expect=expect), got)

    assert ok("13:32:37", "13:32:37+01:00") and ok("13:32:37+00:00", "13:32:37+00:00")
    assert not ok("13:32:37", "13:32:38+01:00") and not ok("13:32:37+00:00", "13:32:37+01:00")


def test_file_times_suggestion_and_mode_aufnahme(pair):
    src, dst = pair("mov", "hb")
    plan = build_plan(src, dst)
    assert not plan.row("datei_erstellt").fs_suggest  # Erstellt (2020) liegt vor der Aufnahme: kein Vorschlag
    copied = 1_718_000_000 * NS  # 10.06.2024: „vom Handy kopiert“, 35 Tage nach der Aufnahme
    filetimes.set_times(src, created=copied if T_CREATED else None, modified=copied)
    plan = build_plan(src, dst)
    assert T_CREATED is None or "Vorschlag" in plan.row("datei_erstellt").fs_suggest
    assert "Vorschlag" in plan.row("datei_geaendert").fs_suggest and not plan.row("datei_zugriff").fs_suggest
    plan, res = _transfer(src, dst, "datum", fs_mode="aufnahme")
    want = 1714972089 * NS  # 06.05.2024 05:08:09 UTC
    t = filetimes.read(dst)
    assert T_CREATED is None or filetimes.matches(t.created, want, "created")
    assert filetimes.matches(t.modified, want, "modified")


def test_cli_probe_json(pair, capsys):
    from remmeta.cli import main

    src, dst = pair("mov", "hb")
    sha = _sha(dst)
    assert main(["transfer", str(src), str(dst), "--preset", "datum-ort", "--probe", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    sel = {f["key"] for f in data["felder"] if f["selected"]}
    assert {"aufnahmedatum", "ort", "datei_geaendert"} <= sel and "geraet" not in sel
    assert ("datei_erstellt" in sel) == filetimes.can_set_created()
    assert _sha(dst) == sha


def test_filetimes_matches_coarse_filesystems():
    """USB-Sticks und SD-Karten runden: kein Fehler. Auf genauen Dateisystemen bleibt der Vergleich streng."""
    t = 1_600_000_001 * NS + 123_456_700
    assert filetimes.matches(t, t, "modified") and not filetimes.matches(t + 5_000_000, t, "modified")
    for stored in (1_600_000_002 * NS, 1_600_000_000 * NS, 1_600_000_001 * NS + 120_000_000):  # 2 s auf, ab; 10 ms
        assert filetimes.matches(stored, t, "modified")
    assert not filetimes.matches(1_600_000_004 * NS, t, "modified")
    midnight = int(dt.datetime(2020, 9, 13).timestamp()) * NS  # FAT: vom Zugriff nur der Tag
    wanted = int(dt.datetime(2020, 9, 13, 17, 5, 9).timestamp()) * NS
    assert filetimes.matches(midnight, wanted, "accessed") and not filetimes.matches(midnight, wanted, "modified")


def test_filetimes_roundtrip(tmp_path):
    p = tmp_path / "zeiten.bin"
    p.write_bytes(b"x")
    filetimes.set_times(p, created=T_CREATED, modified=T_MODIFIED, accessed=T_ACCESSED)
    t = filetimes.read(p)
    assert filetimes.matches(t.modified, T_MODIFIED, "modified")
    assert filetimes.matches(t.accessed, T_ACCESSED, "accessed")
    if filetimes.can_set_created():
        assert filetimes.matches(t.created, T_CREATED, "created")



@needs_window
def test_window_selftest_transfer(pair):
    """Echtes Fenster: Paar laden, „Datum + Ort“ wählen, übertragen, Ergebnis prüfen."""
    import subprocess

    src, dst = pair("mov", "hb")
    proc = subprocess.run([sys.executable, "-m", "remmeta", "app", "--selbsttest-uebertragen", str(src), str(dst)],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 0 and result["ok"], result
    assert "aufnahmedatum:ok" in result["statuses"] and "ort:ok" in result["statuses"]
    raw = _raw(dst, "Keys:GPSCoordinates", "QuickTime:CreateDate")
    assert raw["QuickTime:CreateDate"] == "2024:05:06 05:08:09" and raw["Keys:GPSCoordinates"].startswith("47.1234")
