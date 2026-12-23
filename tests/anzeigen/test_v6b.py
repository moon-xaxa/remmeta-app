"""V6b: 7z, RAR, CAB, ISO und zstd. Nur ausgedachte Testdaten (Canary-Werte)."""

from __future__ import annotations

import pytest

from fixtures_v6b import CANARY_COMMENT, CANARY_PREPARER, CANARY_USER, make_7z, make_cab, make_iso, make_rar5
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special.archive2 import bsdtar

needs_bsdtar = pytest.mark.skipif(bsdtar() is None, reason="bsdtar fehlt")


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def test_7z(tmp_path):
    p = tmp_path / "a.7z"
    make_7z(p)
    r = inspect_path(p, Options(engines=False))
    assert "LZMA2" in _vals(r, "7z-Archiv", "Kompression")[0]
    assert "Linux/macOS" in _vals(r, "7z-Archiv", "Gepackt unter")[0]
    assert "-rw-------" in _vals(r, "7z-Inhalt", "ordner/IMG_20240506_090810.txt")[0]
    child = next(c for c in r.children if c.name.endswith(".txt"))
    assert child.field("Dateiname", "Datum im Namen") is not None  # Name aus dem Archiv wird gedeutet


@needs_bsdtar
def test_rar5(tmp_path):
    p = tmp_path / "a.rar"
    make_rar5(p)
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, "RAR-Archiv", "Archiv-Kommentar") == [CANARY_COMMENT]
    assert _vals(r, "RAR-Archiv", "Ursprünglicher Archivname") == ["RMCANARY_ARCHIVNAME.rar"]
    user = r.field("RAR-Archiv", "Benutzer")
    assert user.value.startswith(CANARY_USER) and user.risk == RISK_WARN
    assert _vals(r, "RAR-Archiv", "Erstellt (frühester)") == ["2024-05-06 06:08:10 UTC"]
    # bsdtar kennt den Metadaten-Block von RAR 7 nicht; ohne ihn wird entpackt
    p2 = tmp_path / "b.rar"
    make_rar5(p2, meta=False)
    r2 = inspect_path(p2, Options(engines=False))
    assert [c.name for c in r2.children] == ["projekt/IMG_20240506_090810.txt"]


@needs_bsdtar
def test_cab(tmp_path):
    p = tmp_path / "a.cab"
    make_cab(p, [("a.txt", b"hallo"), ("ordner/\u00fc.txt", b"welt")])
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, "CAB-Archiv", "Set-ID") == ["4242"]
    assert "Ortszeit" in _vals(r, "CAB-Archiv", "Zeitraum der Einträge")[0]
    assert sorted(c.name for c in r.children) == ["a.txt", "ordner/\u00fc.txt"]
    p2 = tmp_path / "teil1.cab"
    make_cab(p2, [("a.txt", b"hallo")], next_cab="RMCANARY_NEXT.cab")
    r2 = inspect_path(p2, Options(engines=False))
    assert "RMCANARY_NEXT.cab" in _vals(r2, "CAB-Archiv", "Nächstes Archiv")[0]


def test_iso(tmp_path):
    p = tmp_path / "a.iso"
    make_iso(p)
    r = inspect_path(p, Options(engines=False))
    assert "Rock Ridge" in _vals(r, "ISO-Abbild", "Dateisysteme")[0]
    prep = r.field("ISO-Abbild", "Ersteller (Data Preparer)")
    assert prep.value == CANARY_PREPARER and prep.risk == RISK_WARN
    assert _vals(r, "ISO-Abbild", "Zeitzone beim Erstellen")[0].startswith("UTC")
    assert [c.name for c in r.children] == ["ordner/notiz.txt"]


def test_zstd(tmp_path):
    from remmeta.inspect.special.archive import _zstd

    zstd = _zstd()

    p = tmp_path / "notiz.txt.zst"
    p.write_bytes(zstd.compress(b"RMCANARY_ZSTD " * 20))
    r = inspect_path(p, Options(engines=False))
    assert "Zstandard" in _vals(r, "Komprimierte Datei", "Format")[0]
    assert [(c.name, c.size) for c in r.children] == [("notiz.txt", 280)]
