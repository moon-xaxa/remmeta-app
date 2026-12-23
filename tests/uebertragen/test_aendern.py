"""Datum und Ort von Hand ändern, Google-Fotos-Export, viele Ziele (PLAN-UEBERTRAGEN.md Abschnitt 18)."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest
from make_fixtures import _exiftool_write, make_mov
from PIL import Image

from remmeta.core import filetimes
from remmeta.core.exiftool import shared
from remmeta.transfer import apply_plan, takeout
from remmeta.transfer.edit import Change, edit_plan, overview, parse_place, parse_shift, parse_when, takeout_plan

H = dt.timedelta(hours=1)


def jpeg(path: Path, *tags: str) -> Path:
    Image.new("RGB", (32, 24), (10, 120, 200)).save(path, "JPEG")
    if tags:
        _exiftool_write(path, *tags)
    return path


def raw(path: Path) -> dict:
    return shared().read(path, args=("-j", "-a", "-G1"), numeric=True)


def run(path: Path, change: Change):
    plan = edit_plan(path, change)
    res = apply_plan(plan, recent_seconds=0)
    assert not res.errors and not res.failed, (res.errors, [(r.key, r.result) for r in plan.rows])
    return plan, res


# --- Eingaben ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, seconds", [("+1:30", 5400), ("-0:45:30", -2730), ("1d 2h", 93600), ("−3 Std", -10800), ("+90min", 5400)])
def test_parse_shift(text, seconds):
    assert parse_shift(text).total_seconds() == seconds


@pytest.mark.parametrize("text", [
    "47.1371, 19.5754", "47,1371 19,5754", "47.1371 19.5754", "47°8'13.56\"N 19°34'31.44\"E", "N/A"[:0] + "47.1371° N, 19.5754° O",
    "https://www.google.com/maps/place/X/@47.0,19.0,17z/data=!3m1!4b1!4m5!3d47.1371!4d19.5754",
    "https://maps.apple.com/?ll=47.1371,19.5754&q=X", "https://www.openstreetmap.org/#map=15/47.1371/19.5754",
    "https://www.google.de/maps?q=47.1371,19.5754"])
def test_parse_place(text):
    lat, lon, _ = parse_place(text)
    assert lat == pytest.approx(47.1371, abs=1e-6) and lon == pytest.approx(19.5754, abs=1e-6)


@pytest.mark.parametrize("text", ["", "Budapest", "91, 10", "48.1", "https://maps.app.goo.gl/abc"])
def test_parse_place_bad(text):
    with pytest.raises(ValueError):
        parse_place(text)


def test_parse_other():
    assert parse_place("-33.85, 151.2, -4") == (-33.85, 151.2, -4.0)
    assert parse_when("06.05.2024 14:30", "+02:00").zoned_str() == "2024:05:06 14:30:00+02:00"
    for bad in ("", "5", "+x"):
        with pytest.raises(ValueError):
            parse_shift(bad)
    with pytest.raises(ValueError):
        parse_when("31.02.2024 10:00")


# --- Von Hand ändern ----------------------------------------------------------------------------------------------


def test_shift_jpeg(tmp_path):
    p = jpeg(tmp_path / "a.jpg", "-EXIF:DateTimeOriginal=2024:12:31 23:30:00", "-EXIF:CreateDate=2024:12:31 23:30:00",
             "-EXIF:ModifyDate=2024:12:31 23:30:00", "-EXIF:OffsetTimeOriginal=+01:00", "-XMP-photoshop:DateCreated=2024:12:31 23:30:00",
             "-IPTC:DateCreated=2024:12:31", "-IPTC:TimeCreated=23:30:00+01:00", "-EXIF:Make=RMCANARY")
    run(p, Change(shift=H))
    r = raw(p)
    for k in ("ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate", "IFD0:ModifyDate", "XMP-photoshop:DateCreated"):
        assert r[k].startswith("2025:01:01 00:30:00"), k
    assert r["ExifIFD:OffsetTimeOriginal"] == "+01:00" and r["IFD0:Make"] == "RMCANARY"
    assert r["IPTC:DateCreated"] == "2025:01:01" and r["IPTC:TimeCreated"].startswith("00:30:00")
    want = int(dt.datetime(2024, 12, 31, 23, 30, tzinfo=dt.timezone.utc).timestamp())
    assert filetimes.read(p).modified == want * filetimes.NS


def test_iptc_time_without_zone(tmp_path):
    p = jpeg(tmp_path / "a.jpg", "-EXIF:DateTimeOriginal=2024:05:06 23:30:00", "-IPTC:DateCreated=2024:05:06")
    _exiftool_write(p, "-IPTC:TimeCreated#=233000")
    run(p, Change(shift=H))
    assert raw(p)["IPTC:DateCreated"] == "2024:05:07" and raw(p)["IPTC:TimeCreated"].startswith("00:30:00")


def test_shift_keeps_edit_date_and_missing(tmp_path):
    p = jpeg(tmp_path / "a.jpg", "-EXIF:DateTimeOriginal=2024:05:06 10:00:00", "-EXIF:ModifyDate=2024:06:01 08:00:00")
    run(p, Change(shift=-H))
    assert raw(p)["IFD0:ModifyDate"] == "2024:06:01 08:00:00" and raw(p)["ExifIFD:DateTimeOriginal"] == "2024:05:06 09:00:00"
    empty = jpeg(tmp_path / "leer.jpg")
    before = empty.read_bytes()
    plan = edit_plan(empty, Change(shift=H))
    assert overview(plan)["date"]["reason"] == "kein Aufnahmedatum in der Datei" and not plan.selected_fs()
    assert not apply_plan(plan, recent_seconds=0).written and empty.read_bytes() == before


def test_set_date_and_place_jpeg(tmp_path):
    p = jpeg(tmp_path / "a.jpg", "-EXIF:DateTimeOriginal=2020:01:01 10:00:00", "-EXIF:SubSecTimeOriginal=55",
             "-XMP-xmp:CreateDate=2020:01:01 10:00:00", "-GPSLatitude=47.5", "-GPSLatitudeRef=N", "-GPSLongitude=19.04",
             "-GPSLongitudeRef=E", "-GPSAltitude=30", "-GPSHPositioningError=5", "-XMP-photoshop:City=Budapest")
    plan, _ = run(p, Change(date=parse_when("2024-05-06 14:30", "+02:00"), place=(-33.85, -70.5, None)))
    r = raw(p)
    assert r["ExifIFD:DateTimeOriginal"] == "2024:05:06 14:30:00" and r["ExifIFD:OffsetTimeOriginal"] == "+02:00"
    assert r["XMP-xmp:CreateDate"] == "2024:05:06 14:30:00+02:00" and "ExifIFD:SubSecTimeOriginal" not in r
    assert r["Composite:GPSLatitude"] == pytest.approx(-33.85) and r["Composite:GPSLongitude"] == pytest.approx(-70.5)
    assert "GPS:GPSAltitude" not in r and "GPS:GPSHPositioningError" not in r
    assert any("Budapest" in h for h in plan.hints)
    assert filetimes.read(p).modified == int(dt.datetime(2024, 5, 6, 12, 30, tzinfo=dt.timezone.utc).timestamp()) * filetimes.NS


def test_mov(tmp_path):
    p = make_mov(tmp_path / "a.mov")
    _exiftool_write(p, "-api", "QuickTimeUTC", "-QuickTime:CreateDate=2024:05:06 07:08:09+02:00",
                    "-TrackCreateDate=2024:05:06 07:08:09+02:00", "-MediaCreateDate=2024:05:06 07:08:09+02:00",
                    "-Keys:CreationDate=2024:05:06 07:08:09+02:00")
    run(p, Change(shift=2 * H, place=(47.1371, 19.5754, 520.0)))
    r = raw(p)  # ohne QuickTimeUTC: wie gespeichert, UTC
    assert r["QuickTime:CreateDate"] == "2024:05:06 07:08:09" and r["Track1:TrackCreateDate"] == "2024:05:06 07:08:09"
    assert r["Keys:CreationDate"] == "2024:05:06 09:08:09+02:00"
    assert r["Keys:GPSCoordinates"].startswith("47.1371 19.5754")
    run(p, Change(date=parse_when("2021-01-02 03:04:05", "+01:00")))
    r = raw(p)
    assert r["QuickTime:CreateDate"] == "2021:01:02 02:04:05" and r["Keys:CreationDate"] == "2021:01:02 03:04:05+01:00"


def test_unwritable_type_gets_file_times_only(tmp_path):
    p = tmp_path / "notiz.txt"
    p.write_text("Hallo", encoding="utf-8")
    plan = edit_plan(p, Change(date=parse_when("2024-05-06 14:30", "+02:00"), place=(1.0, 2.0, None)))
    res = apply_plan(plan, recent_seconds=0)
    assert res.ok == 1 + filetimes.can_set_created() and p.read_text(encoding="utf-8") == "Hallo" and overview(plan)["place"]["reason"]


# --- Google-Fotos-Export ----------------------------------------------------------------------------------------------


def side(folder: Path, name: str, title: str = "", ts: int = 1_714_978_800, **extra) -> Path:
    p = folder / name
    p.write_text(json.dumps({"title": title or name, "photoTakenTime": {"timestamp": str(ts)},
                             "geoData": {"latitude": 47.1371, "longitude": 19.5754, "altitude": 520.0},
                             "people": [{"name": "RMCANARY"}]} | extra), encoding="utf-8")
    return p


def test_matching(tmp_path):
    long = "Bildschirmfoto_2024-05-06_um_14.30.00_mit_langem_Namen.png"
    want = {
        "IMG_1.jpg": "IMG_1.jpg.json", "IMG_2.jpg": "IMG_2.jpg.supplemental-metadata.json",
        "IMG_2(1).jpg": "IMG_2.jpg.supplemental-metadata(1).json", "IMG_1(1).jpg": "IMG_1.jpg(1).json",
        "IMG_1-bearbeitet.jpg": "IMG_1.jpg.json", "IMG_3.HEIC": "IMG_3.HEIC.supplemental-meta.json",
        "IMG_3.MP4": "IMG_3.HEIC.supplemental-meta.json", long: long[:46] + ".json", "IMG_9.jpg": None,
    }
    for media, js in want.items():
        (tmp_path / media).write_bytes(b"x")
        if js:
            side(tmp_path, js, media)
    (tmp_path / "Metadaten.json").write_text('{"title": "Album"}', encoding="utf-8")
    side(tmp_path, "weg.jpg.json")
    s = takeout.scan(tmp_path)
    assert {p.name: q.path.name for p, q in s.pairs} == {k: v for k, v in want.items() if v}
    assert [p.name for p in s.without] == ["IMG_9.jpg"] and s.unused == 1


def apply_takeout(p: Path, **kw):
    pair = dict(takeout.scan(p.parent).pairs)[p]
    plan = takeout_plan(p, pair, **kw)
    res = apply_plan(plan, recent_seconds=0)
    assert not res.errors and not res.failed, (res.errors, [(r.key, r.result) for r in plan.rows])
    return plan


def test_takeout_fills_missing_only(tmp_path):
    p = jpeg(tmp_path / "ohne.jpg")
    side(tmp_path, "ohne.jpg.json", description="Zeile 1\nTom & <b>")
    apply_takeout(p)
    r = raw(p)
    local = dt.datetime.fromtimestamp(1_714_978_800)
    assert r["ExifIFD:DateTimeOriginal"] == local.strftime("%Y:%m:%d %H:%M:%S")
    assert r["Composite:GPSLatitude"] == pytest.approx(47.1371) and r["XMP-dc:Description"] == "Zeile 1\nTom & <b>"
    assert filetimes.read(p).modified == 1_714_978_800 * filetimes.NS and b"RMCANARY" not in p.read_bytes()
    # zweiter Lauf: nichts mehr zu tun
    again = overview(takeout_plan(p, takeout.scan(tmp_path).pairs[0][1]))
    assert again["todo"] == 0 and again["todo_fs"] == 0

    q = jpeg(tmp_path / "mit.jpg", "-EXIF:DateTimeOriginal=2019:01:01 10:00:00", "-GPSLatitude=47.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=19.04", "-GPSLongitudeRef=E")
    side(tmp_path, "mit.jpg.json")
    plan = apply_takeout(q)
    assert raw(q)["ExifIFD:DateTimeOriginal"] == "2019:01:01 10:00:00" and len(plan.hints) == 2
    apply_takeout(q, prefer=True)
    assert raw(q)["ExifIFD:DateTimeOriginal"].startswith("2024:05:06") and raw(q)["Composite:GPSLatitude"] == pytest.approx(47.1371)


def test_wrong_extension(tmp_path):
    """Google liefert manchmal JPEG mit der Endung .HEIC."""
    p = tmp_path / "IMG_1.HEIC"
    shutil.copyfile(jpeg(tmp_path / "x.jpg"), p)
    side(tmp_path, "IMG_1.HEIC.json")
    apply_takeout(p)
    assert "ExifIFD:DateTimeOriginal" in raw(p) and not list(tmp_path.glob("*remmeta-tmp*"))


# --- Viele Ziele und Schnittstelle der Oberfläche -----------------------------------------------------------------------


def test_wrong_extension_keeps_file_date_and_mode(tmp_path):
    """Der Ausweichweg ersetzt die Datei: Änderungsdatum und Zugriffsrechte müssen trotzdem bleiben."""
    p = tmp_path / "IMG_1.HEIC"
    jpeg(tmp_path / "a.jpg").replace(p)
    if os.name != "nt":
        p.chmod(0o600)
    filetimes.set_times(p, modified=1_600_000_000 * filetimes.NS)
    before = filetimes.read(p)
    _, res = run(p, Change(date=parse_when("2024-05-06 14:30", "+02:00"), file_times=False))
    assert res.written
    after = filetimes.read(p)
    assert after.modified == before.modified
    if filetimes.can_set_created():
        assert after.created == before.created
    if os.name != "nt":
        assert p.stat().st_mode & 0o777 == 0o600


def test_cli_without_exiftool(tmp_path, capsys, monkeypatch):
    """ExifTool fehlt oder ist gesperrt (Smart App Control): Meldung statt Absturz, auch bei mehreren Dateien."""
    from remmeta import cli
    from remmeta.core import exiftool, tools

    a, b, c = (jpeg(tmp_path / f"{n}.jpg") for n in "abc")
    blocked = OSError(22, "gesperrt")
    blocked.winerror = 4551
    for error, word in ((tools.ToolNotFoundError("exiftool wurde nicht gefunden."), "exiftool"), (blocked, "Smart App Control")):
        def fail(*_a, _e=error, **_k):
            raise _e
        monkeypatch.setattr(exiftool.ExifTool, "start", fail)
        monkeypatch.setattr(exiftool, "_shared", None)
        for argv in (["edit", str(a), str(b), "--datum", "2024-05-06 14:30"], ["transfer", str(a), str(b)],
                     ["transfer", str(a), str(b), str(c)]):
            assert cli.main(argv) == 2, argv
            assert capsys.readouterr().err.count(word) == 1, argv


def test_one_place_to_many(tmp_path):
    from remmeta.ui.api import Api

    src = jpeg(tmp_path / "q.jpg", "-EXIF:DateTimeOriginal=2024:05:06 10:00:00", "-GPSLatitude=48.1", "-GPSLatitudeRef=N",
               "-GPSLongitude=11.5", "-GPSLongitudeRef=E")
    a = jpeg(tmp_path / "a.jpg", "-EXIF:DateTimeOriginal=2020:01:01 10:00:00")
    b = jpeg(tmp_path / "b.jpg")
    api, params, before = Api(), {"source": str(src), "preset": "ort"}, src.read_bytes()
    paths = [f["path"] for f in api.batch_add([str(a), str(b)])["files"]]
    pre = json.loads(api.batch_preview("viele", paths, params))
    assert pre["ready"] and all(r["place"]["after"] == "48.1, 11.5" and r["date"]["after"] is None and not r["hints"] for r in pre["rows"])
    assert [json.loads(api.batch_apply("viele", p, params))["status"] for p in paths] == ["ok", "ok"]
    assert raw(a)["ExifIFD:DateTimeOriginal"] == "2020:01:01 10:00:00" and raw(a)["Composite:GPSLatitude"] == pytest.approx(48.1)
    assert "ExifIFD:DateTimeOriginal" not in raw(b) and src.read_bytes() == before
    # eine Quelle, die selbst unter den Zielen ist: Meldung statt Schaden
    assert json.loads(api.batch_apply("viele", str(src), params))["status"] == "fail" and src.read_bytes() == before


def test_api_edit_and_takeout(tmp_path):
    from remmeta.ui.api import Api

    api, p = Api(), jpeg(tmp_path / "a.jpg")
    bad = json.loads(api.batch_preview("aendern", [str(p)], {"place": "Rom", "date": "2024-05-06T14:30"}))
    assert not bad["ready"] and "place" in bad["errors"] and bad["rows"][0]["date_now"] == ""
    assert json.loads(api.batch_apply("aendern", str(p), {}))["error"] == "Nichts ausgewählt."
    res = json.loads(api.batch_apply("aendern", str(p), {"date": "2024-05-06T14:30", "zone": "+02:00"}))
    assert res["status"] == "ok" and raw(p)["ExifIFD:DateTimeOriginal"] == "2024:05:06 14:30:00"
    side(tmp_path, "a.jpg.json")
    found = api.batch_scan(str(tmp_path))
    assert [f["name"] for f in found["files"]] == ["a.jpg"] and found["without_count"] == 0
    assert json.loads(api.batch_apply("google", found["files"][0]["path"], {}))["status"] == "ok"
    assert "error" in json.loads(api.batch_apply("google", str(tmp_path / "x.jpg"), {}))


def test_cli(tmp_path, capsys):
    from remmeta.cli import main

    p, q = jpeg(tmp_path / "a.jpg"), jpeg(tmp_path / "b.jpg")
    assert main(["edit", str(p), str(q), "--datum", "2024-05-06 14:30", "--probe"]) == 0
    assert "ExifIFD:DateTimeOriginal" not in raw(p)
    assert main(["edit", str(p), "--datum", "2024-05-06 14:30", "--zone", "+02:00"]) == 0
    assert main(["transfer", str(p), str(q), str(jpeg(tmp_path / "c.jpg"))]) == 0
    assert raw(q)["ExifIFD:DateTimeOriginal"] == "2024:05:06 14:30:00"
    assert main(["edit", str(p), "--ort", "Rom"]) == 2 and main(["takeout", str(tmp_path / "fehlt")]) == 2


def test_batch_reads_makernotes_after_other_mode(tmp_path, monkeypatch):
    """Wurde die Quelle vorher unter „Datum und Ort ändern“ gelesen (ohne Herstellerdaten zu prüfen), muss die Prüfung
    beim Übertragen auf viele Ziele nachgeholt werden."""
    from remmeta.transfer import Batch, Job, plan as plan_module

    monkeypatch.setattr(plan_module, "has_makernotes", lambda path, et: True)
    src, dst = jpeg(tmp_path / "quelle.jpg", "-DateTimeOriginal=2024:05:06 14:30:00"), jpeg(tmp_path / "ziel.jpg")
    batch = Batch()
    batch.preview(src, Job("aendern", change=Change(shift=H)))
    assert batch.plan(dst, Job("viele", source=src, preset="alles")).source.makernotes
