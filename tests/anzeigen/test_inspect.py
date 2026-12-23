"""Viewer (V1): Ende-zu-Ende-Tests mit Canary-Fixtures."""

import hashlib
import json
import os
import random
import sys
from pathlib import Path

import pytest

import make_fixtures as fx
from conftest import make_png
from remmeta.cli import main as cli_main
from remmeta.inspect import Limits, Options, inspect_path
from remmeta.inspect.model import RISK_WARN

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
EXAMPLE = FIXTURES / "0123456789abcdef0123456789abcdef.png"


def dump(report) -> str:
    return json.dumps(report.to_dict(), ensure_ascii=False, default=str)


def warn_fields(report):
    return [f for fields in report.groups.values() for f in fields if f.risk == RISK_WARN]


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    d = tmp_path_factory.mktemp("fx")
    out = fx.make_all(d)
    out["mkv"] = fx.make_mkv(d / "film.mkv")
    return out


def test_example_png_matches_plan():
    r = inspect_path(EXAMPLE)
    assert r.kind == "png"
    blocks = [f.name.strip() for f in r.groups["Struktur"]]
    assert blocks == ["Signatur", "IHDR", "IDAT", "IEND"]
    assert "1200 × 1202" in r.groups["Struktur"][1].value and "RGBA" in r.groups["Struktur"][1].value
    assert r.warnings == []
    assert warn_fields(r) == []
    herkunft = r.field("Dateiname", "Herkunft")
    assert herkunft and "Pinterest" in herkunft.value
    link = r.field("Dateiname", "Möglicher Link (nur zum selbst Öffnen)")
    assert link.value == "https://i.pinimg.com/originals/01/23/45/0123456789abcdef0123456789abcdef.jpg"
    assert r.children == []


def test_jpeg_all_canaries_found(fixtures):
    r = inspect_path(fixtures["jpeg"])
    text = dump(r)
    for canary in ("RMCANARY_ARTIST", "RMCANARY_SERIAL123", "RMCANARY_XMP", "RMCANARY_COMMENT", "RMCANARY_Make",
                   "47 deg 7' 24.24", fx.CANARY_PATH.replace("\\", "\\\\"), fx.CANARY_MAIL):
        assert canary in text, canary
    w = " | ".join(r.warnings)
    assert "Standort" in w and "Seriennummer" in w and "nach dem regulären Dateiende" in w
    # Vorschaubild: per Signatur und per ExifTool gefunden, aber nur einmal analysiert
    thumbs = [c for c in r.children if c.kind == "jpeg"]
    assert len(thumbs) == 1 and "ExifTool" in thumbs[0].origin
    # angehängtes ZIP → Textdatei mit Benutzerpfad
    zips = [c for c in r.children if c.kind == "zip"]
    assert len(zips) == 1
    note = zips[0].children[0]
    assert note.name == "versteckt/notiz.txt"
    assert any("Benutzername" in w for w in note.warnings)


def test_original_unchanged(fixtures):
    p = fixtures["jpeg"]
    before = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
    inspect_path(p)
    assert (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) == before


@pytest.mark.skipif(sys.platform != "win32", reason="ADS nur unter Windows/NTFS")
def test_zone_identifier(tmp_path):
    p = make_png(tmp_path / "download.png")
    if not fx.add_zone_identifier(p):
        pytest.skip("Dateisystem ohne ADS")
    r = inspect_path(p)
    ads = r.groups["Alternative Datenströme (ADS)"]
    assert any(f.value == fx.CANARY_URL for f in ads)
    assert any("Zone.Identifier" in w for w in r.warnings)


def test_appledouble_next_to_file(fixtures):
    r = inspect_path(fixtures["jpeg"])
    group = r.groups["AppleDouble (._-Datei)"]
    values = " ".join(str(f.value) for f in group)
    assert fx.CANARY_URL in values and "RMCANARY_Safari" in values


def test_appledouble_file_itself(fixtures):
    r = inspect_path(fixtures["appledouble"])
    assert r.kind == "appledouble"
    assert fx.CANARY_URL in dump(r)


def test_wav_riff_info(fixtures):
    r = inspect_path(fixtures["wav"])
    texts = {f.name: f.value for f in r.groups["Texte aus der Struktur"]}
    assert texts["RIFF Künstler"] == "RMCANARY_ARTIST"
    assert texts["RIFF Software"] == "RMCANARY_Recorder"
    assert "MediaInfo: General" in r.groups and "ffprobe: Container" in r.groups


def test_mov_location(fixtures):
    r = inspect_path(fixtures["mov"])
    assert r.kind == "mov"
    assert any("Standort" in w for w in r.warnings)
    assert "+47.1234+019.5678" in dump(r)
    assert not r.errors


def test_mkv_attachment(fixtures):
    r = inspect_path(fixtures["mkv"])
    assert r.kind == "mkv"
    text = dump(r)
    assert "RMCANARY_TITEL" in text
    assert any("Anhang" in w or "Anhänge" in w for w in r.warnings)


def test_zip_children_and_mac_traces(fixtures):
    r = inspect_path(fixtures["zip"])
    assert any("macOS-Spuren" in w for w in r.warnings)
    names = [c.name for c in r.children]
    assert "dokumente/brief.txt" in names and "fotos/IMG_20240506_070809.jpg" in names
    img = next(c for c in r.children if c.name.endswith(".jpg"))
    assert img.field("Dateiname", "Datum im Namen").value == "2024-05-06 07:08:09"
    assert "RMCANARY_SERIAL123" in dump(img)


def test_depth_limit(fixtures):
    r = inspect_path(fixtures["zip"], Options(limits=Limits(max_depth=0)))
    assert r.children == []
    assert r.skipped_children


def test_extension_mismatch(tmp_path):
    p = make_png(tmp_path / "eigentlich_png.jpg")
    r = inspect_path(p)
    assert r.kind == "png"
    assert any("Endung .jpg passt nicht" in w for w in r.warnings)


def test_random_unknown_file(tmp_path):
    p = tmp_path / "zufall.dat"
    p.write_bytes(random.Random(1).randbytes(200_000))
    r = inspect_path(p)
    assert r.kind == "unknown"
    assert any("verschlüsselt" in w for w in r.warnings)
    assert not r.groups.get("Lesbare Texte") or all(f.risk != RISK_WARN for f in r.groups["Lesbare Texte"])
    assert not r.errors


def test_empty_file(tmp_path):
    p = tmp_path / "leer.txt"
    p.write_bytes(b"")
    r = inspect_path(p)
    assert r.kind == "empty"
    assert not r.errors


def test_truncated_png(tmp_path):
    p = make_png(tmp_path / "kaputt.png", {"Author": "RMCANARY"})
    p.write_bytes(p.read_bytes()[:-20])
    r = inspect_path(p)
    assert any("IEND fehlt" in str(f.value) for f in r.groups["Struktur"])
    assert not r.errors


def test_without_engines(fixtures):
    r = inspect_path(fixtures["jpeg"], Options(engines=False))
    assert not any(g.startswith(("ExifTool", "MediaInfo", "ffprobe")) for g in r.groups)
    assert "RMCANARY_COMMENT" in dump(r)  # aus der eigenen Strukturanalyse


def test_cli_json(fixtures, tmp_path, capsys):
    out = tmp_path / "bericht.json"
    assert cli_main(["inspect", str(fixtures["wav"]), "--json", "--out", str(out)]) == 0
    data = json.loads(out.read_text("utf-8"))
    assert data["kind"] == "wav"
    assert cli_main(["inspect", str(fixtures["wav"]), "--hex", "32"]) == 0
    text = capsys.readouterr().out
    assert "RIFF" in text and "00000000  52 49 46 46" in text


def test_cli_missing_file(tmp_path, capsys):
    assert cli_main(["inspect", str(tmp_path / "fehlt.png")]) == 1


def test_large_file_finishes(tmp_path):
    """200 MB Zufallsdaten mit einem PNG in der Mitte: Limits greifen, Fund wird gemeldet."""
    p = tmp_path / "gross.bin"
    rnd = random.Random(2)
    inner = make_png(tmp_path / "x.png", {"Comment": "RMCANARY_INNEN"}).read_bytes()
    with open(p, "wb") as fh:
        for _ in range(100):
            fh.write(rnd.randbytes(1024 * 1024))
        fh.write(inner)
        for _ in range(100):
            fh.write(rnd.randbytes(1024 * 1024))
    r = inspect_path(p, Options(engines=False))
    pngs = [c for c in r.children if c.kind == "png"]
    assert pngs and "RMCANARY_INNEN" in dump(pngs[0])
    os.remove(p)
