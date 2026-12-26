"""Fortschritt innerhalb einer Datei (``core/progress.py``): zählt mit, läuft nie zurück und endet mit dem Vorgang."""

from __future__ import annotations

import json
from pathlib import Path

import fixtures_m3b1
import fixtures_m3b2
import pytest
from conftest import make_png
from fixtures_m3a import mp3

from remmeta.core import progress
from remmeta.ui.api import Api


@pytest.fixture
def seen(monkeypatch):
    """Anteil nach jeder Meldung, so wie ihn die Oberfläche beim Nachfragen bekäme."""
    out: list[float | None] = []
    advance = progress.advance

    def spy(units: int) -> None:
        advance(units)
        out.append(next((p for a in ("anzeigen", "bereinigen", "uebertragen") if (p := progress.fraction(a)) is not None), None))

    monkeypatch.setattr(progress, "advance", spy)
    return out


def _grows(seen: list) -> None:
    assert len(seen) >= 3 and None not in seen and seen == sorted(seen), seen
    assert seen[0] < 0.5 and seen[-1] > 0.5, seen  # Winzige Testdateien: die Köpfe zählen nicht mit, daher keine 0,99


@pytest.mark.parametrize("name, make", [("a.mov", fixtures_m3b1.mov), ("a.mkv", fixtures_m3b2.mkv), ("a.mp3", mp3)])
def test_clean(tmp_path: Path, seen, name, make) -> None:
    src = make(tmp_path / name)
    api = Api()
    rep = json.loads(api.clean_one(str(src), "", 1, {}))
    assert rep["output"], rep
    _grows(seen)
    assert api.progress("bereinigen") is None  # vorbei: keine Zahl aus dem letzten Vorgang


def test_inspect(tmp_path: Path, seen) -> None:
    p = tmp_path / "a.bin"
    p.write_bytes(bytes(range(256)) * 400)
    assert "error" not in json.loads(Api().inspect(str(p)))
    _grows(seen)


def test_transfer_with_backup(tmp_path: Path, seen) -> None:
    p = fixtures_m3b2.mkv(tmp_path / "a.mkv")
    res = json.loads(Api().batch_apply("aendern", str(p), {"date": "2024-05-06 07:08:09", "backup": True}))
    assert res["status"] == "ok" and Path(res["backup"]).is_file(), res
    _grows(seen)


def test_watched_file(tmp_path: Path) -> None:
    """Ein anderes Programm (ExifTool) schreibt eine Temp-Datei und benennt sie am Ende um."""
    f = tmp_path / "x_exiftool_tmp"
    with progress.track("uebertragen"):
        assert progress.fraction("uebertragen") is None  # Umfang noch nicht bekannt
        progress.expect(200)
        progress.advance(100)
        with progress.watching(f, 100):
            assert progress.fraction("uebertragen") == 0.5  # noch nicht angelegt
            f.write_bytes(b"x" * 40)
            assert progress.fraction("uebertragen") == 0.7
            f.unlink()
            assert progress.fraction("uebertragen") == 0.7  # umbenannt: kein Sprung zurück
        assert progress.fraction("uebertragen") == 0.99  # fertig erst mit dem Ende des Vorgangs
        assert progress.fraction("bereinigen") is None  # anderer Bereich
    assert progress.fraction("uebertragen") is None


def test_small_file_without_number(tmp_path: Path) -> None:
    """Bilder zählen nicht mit: dann gibt es keine Zahl statt einer erfundenen."""
    shares = []
    original = progress.advance
    try:
        progress.advance = lambda n: (original(n), shares.append(progress.fraction("bereinigen")))[0]
        assert json.loads(Api().clean_one(str(make_png(tmp_path / "a.png", {"Author": "x"})), "", 1, {}))["output"]
    finally:
        progress.advance = original
    assert set(shares) <= {None}
