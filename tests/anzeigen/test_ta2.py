"""TA2: Robustheit – kaputte, abgeschnittene, leere Dateien und falsche Endungen. Nur ausgedachte Testdaten.

Der große Lauf über alle Testdateien steckt in ``scripts/pruefung/robustheit.py``; hier nur wenige Kerntests.
"""

from __future__ import annotations

import random
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest

from remmeta.core.exiftool import ExifTool
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.runner import error_text
from remmeta.inspect.summary import summarize

import fixtures_v4 as f4
import fixtures_v6i as f6i
from conftest import make_png


def _variants(data: bytes) -> dict[str, bytes]:
    rnd = random.Random(7)
    noisy = bytearray(data)
    for _ in range(max(4, len(data) // 100)):
        noisy[rnd.randrange(4, len(data))] = rnd.randrange(256)
    return {"leer": b"", "kopf16": data[:16], "haelfte": data[:len(data) // 2], "verrauscht": bytes(noisy)}


def _sqlite(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE notiz (text TEXT)")
    con.executemany("INSERT INTO notiz VALUES (?)", [("RMCANARY " * 40,)] * 30)
    con.commit()
    con.close()
    return path


def test_broken_variants_never_raise_module_errors(tmp_path):
    """Jede Variante: kein Modulfehler, Zusammenfassung klappt (Engines aus, damit der Test schnell bleibt)."""
    sources = {
        "a.pdf": f4.pdf_full(tmp_path / "a.pdf").read_bytes(),
        "d.docx": f4.docx_full(tmp_path / "d.docx").read_bytes(),
        "o.odt": f4.odt_full(tmp_path / "o.odt").read_bytes(),
        "b.png": make_png(tmp_path / "b.png", {"Author": "RMCANARY"}).read_bytes(),
        "db.sqlite": _sqlite(tmp_path / "db.sqlite").read_bytes(),
        "m.glb": f6i.glb(),
        "m.3mf": f6i.threemf(),
        "s.blend": f6i.blend(),
    }
    for name, data in sources.items():
        for variant, content in _variants(data).items():
            p = tmp_path / variant / name
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(content)
            r = inspect_path(p, Options(engines=False))
            errors = [e for x in r.walk() for e in x.errors]
            assert not errors, (name, variant, errors)
            summarize(r)


def test_truncated_files_are_reported_as_damaged(tmp_path):
    cases = {
        "db.sqlite": _sqlite(tmp_path / "x.sqlite").read_bytes()[:3000],  # mitten in einer Seite
        "m.glb": f6i.glb()[:40],  # Kopf nennt mehr Bytes
        "s.blend": f6i.blend()[:-20],  # ENDB fehlt
        "k.msg": f4.ole_package(tmp_path / "x.bin").read_bytes()[:16],  # kürzer als der OLE-Kopf
    }
    for name, data in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        s = summarize(inspect_path(p, Options(engines=False)))
        assert s.level in ("unsure", "warn"), (name, s.verdict)
        assert any("beschädigt oder abgeschnitten" in f.text for f in s.findings), (name, s.findings)
    healthy = make_png(tmp_path / "ok.png")
    s = summarize(inspect_path(healthy, Options(engines=False)))
    assert s.level == "ok" and not any("beschädigt" in f.text for f in s.findings)


def test_empty_zip_inside_odt_and_bad_zip_dates(tmp_path):
    p = tmp_path / "leer.zip"
    zipfile.ZipFile(p, "w").close()  # Archiv ohne Einträge (wie „Versions/Version1“ in manchen ODT)
    r = inspect_path(p, Options(engines=False))
    assert not r.errors
    z = tmp_path / "datum.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a.txt", b"RMCANARY")
    raw = bytearray(z.read_bytes())
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):  # Monat 15 in lokaler und zentraler DOS-Zeit
        pos = raw.find(sig) + (10 if sig == b"PK\x03\x04" else 12) + 2
        raw[pos:pos + 2] = ((2024 - 1980) << 9 | 15 << 5 | 1).to_bytes(2, "little")
    z.write_bytes(bytes(raw))
    r = inspect_path(z, Options(engines=False))
    assert not [e for x in r.walk() for e in x.errors]


def test_error_text_is_readable_and_without_path(tmp_path):
    p = tmp_path / "ordner" / "film.mov"
    e = RuntimeError(f"[mov,mp4,m4a @ 000001fdc3cd2400] moov atom not found\n{p}: Invalid data found")
    text = error_text("ffprobe", e, p)
    assert text.startswith("ffprobe: konnte die Datei nicht lesen")
    assert "moov atom not found; Invalid data found" in text and str(tmp_path) not in text and "@" not in text
    text = error_text("ZIP-Archiv", IndexError("list index out of range"), p)
    assert "beschädigt" in text and "IndexError" in text


def test_exiftool_does_not_hang_on_7z(tmp_path):
    """ExifTool 13.x hängt bei 7z, deren gepackter Kopf sich nicht ganz entpacken lässt (z. B. aus py7zr)."""
    pytest.importorskip("py7zr")
    from fixtures_v6b import make_7z

    p = tmp_path / "a"  # ohne Endung: die Erkennung muss über den Inhalt laufen
    make_7z(p)
    with ExifTool(timeout=20) as et:
        t0 = time.perf_counter()
        r = inspect_path(p, exiftool=et)
    assert time.perf_counter() - t0 < 15
    assert not [e for e in r.errors if e.startswith("ExifTool")]
    assert r.kind == "7z"
