import pytest

from conftest import CANARY, make_png
from remmeta.core.exiftool import ExifTool, ExifToolError


def test_version(exiftool):
    assert exiftool.version().count(".") == 1


def test_reads_canary_from_unicode_path(exiftool, canary_png):
    meta = exiftool.read(canary_png)
    assert meta["PNG:Author"] == CANARY
    assert meta["PNG:Comment"] == "RMCANARY_COMMENT"
    assert meta["System:FileName"] == canary_png.name  # Unicode-Name korrekt übergeben
    assert meta["File:FileType"] == "PNG"


def test_numeric_mode(exiftool, canary_png):
    meta = exiftool.read(canary_png, numeric=True)
    assert meta["PNG:ImageWidth"] == 1


def test_one_process_for_many_files(exiftool, tmp_path):
    pid = None
    for i in range(20):
        p = make_png(tmp_path / f"datei_{i}.png", {"Title": f"RMCANARY_{i}"})
        assert exiftool.read(p)["PNG:Title"] == f"RMCANARY_{i}"
        pid = pid or exiftool.pid
        assert exiftool.pid == pid


def test_missing_file(exiftool, tmp_path):
    with pytest.raises(ExifToolError, match="nicht gefunden"):
        exiftool.read(tmp_path / "fehlt.jpg")


def test_unknown_file_type_still_returns_file_group(exiftool, tmp_path):
    p = tmp_path / "zufall.bin"
    p.write_bytes(bytes(range(256)) * 4)
    meta = exiftool.read(p)
    assert meta["System:FileSize"]
    assert "ExifTool:Error" in meta


def test_newline_in_argument_rejected(exiftool):
    with pytest.raises(ExifToolError, match="Zeilenumbruch"):
        exiftool.execute("-ver\n-foo")


def test_dash_filename_is_not_an_option(exiftool, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make_png(tmp_path / "-ver.png")
    assert exiftool.read("-ver.png")["File:FileType"] == "PNG"


def test_restart_after_kill(canary_png):
    et = ExifTool(timeout=30)
    try:
        et.start()
        first = et.pid
        et._proc.kill()
        et._proc.wait()
        assert et.read(canary_png)["PNG:Author"] == CANARY  # startet von selbst neu
        assert et.pid != first
    finally:
        et.close()
    assert et.pid is None


def test_timeout_kills_process(canary_png):
    et = ExifTool()
    try:
        et.start()
        with pytest.raises(ExifToolError, match="Zeitüberschreitung"):
            et.read(canary_png, timeout=0.000001)
        assert et.pid is None
        assert et.read(canary_png)["PNG:Author"] == CANARY
    finally:
        et.close()
