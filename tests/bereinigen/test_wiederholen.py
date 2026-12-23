"""Zweiter Durchlauf über denselben Ordner: nur Geändertes und Neues wird bereinigt; Ordnernamen-Hinweis bei
``--rename`` (docs/PLAN.md Abschnitt 35)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from conftest import make_png
from PIL import Image, ImageCms

from remmeta import cli
from remmeta.core.pipeline import CLEAN, SKIPPED, CleanOptions, clean_paths
from remmeta.handlers import Options
from remmeta.ui.api import Api


def _folder(tmp_path: Path) -> Path:
    d = tmp_path / "Urlaub Erika"
    (d / "Tag 1").mkdir(parents=True)
    make_png(d / "a.png", {"Author": "RMCANARY_A"})
    Image.linear_gradient("L").save(d / "Tag 1" / "b.jpg", comment=b"RMCANARY_B")
    shutil.copy(d / "a.png", d / "zwilling.png")  # gleicher Inhalt: trotzdem eine eigene Kopie
    return d


@pytest.mark.skipif(sys.platform == "win32", reason="Zugriffsrechte wie unter macOS und Linux gibt es hier nicht")
@pytest.mark.parametrize("mode", [0o600, 0o644, 0o400])
def test_copy_keeps_access_rights(tmp_path: Path, exiftool, mode: int) -> None:
    """Eine private Datei darf als bereinigte Kopie nicht für andere lesbar werden."""
    src = tmp_path / "a.png"
    make_png(src, {"Author": "RMCANARY_A"})
    src.chmod(mode)
    [r] = clean_paths([src], CleanOptions())
    assert r.status == CLEAN
    assert Path(r.output).stat().st_mode & 0o777 == mode


def _files(d: Path) -> set[str]:
    return {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()}


@pytest.mark.parametrize("opts", [CleanOptions(), CleanOptions(rename=True), CleanOptions(fixed_time=True),
                                  CleanOptions(handler=Options(paranoid=True))], ids=["normal", "neutral", "zeit", "paranoid"])
def test_second_run_writes_nothing(tmp_path: Path, exiftool, opts: CleanOptions) -> None:
    d = _folder(tmp_path)
    assert [r.status for r in clean_paths([d], opts)] == [CLEAN] * 3
    before = _files(d)
    assert len(before) == 6
    assert {r.status for r in clean_paths([d], opts)} == {SKIPPED}
    assert _files(d) == before


@pytest.mark.parametrize("paranoid", [False, True])
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF", "AVIF"])
def test_every_image_type_is_repeatable(tmp_path: Path, exiftool, fmt: str, paranoid: bool) -> None:
    """Mit Farbprofil: ExifTool packt es im PNG beim zweiten Mal anders, die Kopie muss trotzdem gleich bleiben."""
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    img = Image.linear_gradient("L").resize((64, 48)).convert("RGB")
    img.save(tmp_path / f"a.{fmt.lower()}", fmt, icc_profile=icc)
    opts = CleanOptions(handler=Options(paranoid=paranoid))
    first = clean_paths([tmp_path], opts)
    assert [r.ok for r in first] == [True], first[0].error
    assert [r.status for r in clean_paths([tmp_path], opts)] == [SKIPPED] * 2
    assert Image.open(first[0].output).size == (64, 48)


def test_changes_are_cleaned_again(tmp_path: Path, exiftool) -> None:
    d = _folder(tmp_path)
    clean_paths([d])
    make_png(d / "neu.png", {"Author": "RMCANARY_NEU"})
    Image.linear_gradient("L").rotate(90).save(d / "Tag 1" / "b.jpg", comment=b"RMCANARY_B")  # Original geändert
    make_png(d / "zwilling_clean.png", {"Author": "RMCANARY_WIEDER_DRIN"})  # Kopie bearbeitet
    done = {Path(r.source).name: Path(r.output).name for r in clean_paths([d]) if r.status == CLEAN}
    assert done == {"neu.png": "neu_clean.png", "b.jpg": "b_clean (2).jpg", "zwilling_clean.png": "zwilling_clean_clean.png",
                    "zwilling.png": "zwilling_clean (2).png"}
    assert b"RMCANARY" not in b"".join((d / n).read_bytes() for n in ("neu_clean.png", "zwilling_clean_clean.png"))


def test_options_that_change_the_copy(tmp_path: Path, exiftool) -> None:
    """Fester Zeitstempel verlangt, vorhandene Kopie hat ihn nicht: neu schreiben. Zielordner: alles kommt dort an."""
    d = _folder(tmp_path)
    clean_paths([d / "a.png"])
    assert [r.status for r in clean_paths([d / "a.png"], CleanOptions(fixed_time=True))] == [CLEAN]
    only = tmp_path / "nur Kopie"
    only.mkdir()
    shutil.move(d / "a_clean.png", only / "a_clean.png")
    assert [r.status for r in clean_paths([only], CleanOptions(out_dir=tmp_path / "ziel"))] == [CLEAN]
    assert [r.status for r in clean_paths([only])] == [SKIPPED]


def test_out_dir_inside_folder(tmp_path: Path, exiftool) -> None:
    d = _folder(tmp_path)
    opts = CleanOptions(out_dir=d / "sauber")
    clean_paths([d], opts)
    before = _files(d)
    assert {r.status for r in clean_paths([d], opts)} == {SKIPPED} and _files(d) == before


def test_cli_messages(tmp_path: Path, capsys) -> None:
    d = tmp_path / "Musik von Erika"
    d.mkdir()
    make_png(d / "cover.png", {"Author": "RMCANARY"})
    out = tmp_path / "out"
    assert cli.main(["clean", str(d), "--rename", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Ordnernamen bleiben erhalten" in text and "Musik von Erika" in text
    assert cli.main(["clean", str(d), "--rename", "--out", str(out)]) == 0
    assert "Nichts zu tun" in capsys.readouterr().out
    assert cli.main(["clean", str(d)]) == 0
    assert "Ordnernamen" not in capsys.readouterr().out


def test_api_reports_skipped(tmp_path: Path) -> None:
    make_png(tmp_path / "a.png", {"Author": "RMCANARY"})
    api = Api()
    api.clean_one(str(tmp_path / "a.png"), "", 1, {})
    api.clean_reset()
    rep = json.loads(api.clean_one(str(tmp_path / "a.png"), "", 1, {}))
    assert rep["status"] == SKIPPED and rep["output"].endswith("a_clean.png") and "PNG:Author" in rep["before"]
    assert json.loads(api.clean_one(str(tmp_path / "a_clean.png"), "", 2, {}))["output"] is None
