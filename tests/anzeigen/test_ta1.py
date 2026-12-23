"""TA1: Randfälle Archive (ZIP, TAR, zstd, RAR). Nur ausgedachte Testdaten."""

from __future__ import annotations

import datetime as dt
import io
import shutil
import struct
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options

RAR = shutil.which("rar") or next((p for p in (r"C:\Program Files\WinRAR\Rar.exe",) if Path(p).exists()), None)
needs_rar = pytest.mark.skipif(RAR is None, reason="RAR/WinRAR fehlt")


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def _notes(report, group: str, name: str) -> list[str]:
    return [f.note for f in report.groups.get(group, []) if f.name == name]


def test_zip_python_zip64_dups_and_tz(tmp_path, monkeypatch):
    p = tmp_path / "py.zip"
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 5)  # ZIP64-Endsatz schon ab wenigen Einträgen
    with zipfile.ZipFile(p, "w") as zf:
        for i in range(12):
            zf.writestr(f"gleich{i}.txt", b"RMCANARY gleicher Inhalt")
    r = inspect_path(p, Options(engines=False))
    assert "Python (zipfile)" in _vals(r, "ZIP-Archiv", "Packprogramm (Vermutung)")[0]
    assert _vals(r, "ZIP-Archiv", "ZIP64") == ["ja"]
    assert len(r.children) == 1  # gleicher Inhalt nur einmal analysiert, Herkunft bleibt kurz
    assert r.children[0].origin.endswith("und 6 weitere mit gleichem Inhalt")

    tz = tmp_path / "tz.zip"
    with zipfile.ZipFile(tz, "w") as zf:
        for name, local, off in (("w.txt", (2024, 1, 10, 12, 0, 0), 1), ("s1.txt", (2024, 7, 10, 12, 0, 0), 2),
                                 ("s2.txt", (2024, 8, 10, 12, 0, 0), 2)):
            zi = zipfile.ZipInfo(name, local)
            utc = dt.datetime(*local, tzinfo=dt.UTC) - dt.timedelta(hours=off)
            zi.extra = struct.pack("<HHBI", 0x5455, 5, 1, int(utc.timestamp()))
            zf.writestr(zi, name.encode())
    r = inspect_path(tz, Options(engines=False))
    assert _vals(r, "ZIP-Archiv", "Zeitzone beim Packen") == ["UTC+02:00"]
    assert "abweichend: UTC+01:00" in _notes(r, "ZIP-Archiv", "Zeitzone beim Packen")[0]


def test_zip_utf8_without_flag_child_name(tmp_path):
    p = tmp_path / "mac.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zi = zipfile.ZipInfo("Übersicht.txt", (2024, 1, 2, 3, 4, 6))
        zi.create_system = 3
        zf.writestr(zi, b"x")
    raw = bytearray(p.read_bytes())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # UTF-8-Kennzeichen löschen wie macOS ditto
        i = raw.find(sig)
        struct.pack_into("<H", raw, i + off, struct.unpack_from("<H", raw, i + off)[0] & ~0x800)
    p.write_bytes(raw)
    r = inspect_path(p, Options(engines=False))
    assert "UTF-8 ohne Kennzeichen" in _vals(r, "ZIP-Archiv", "Kodierung der Namen")[0]
    assert [c.name for c in r.children] == ["Übersicht.txt"]


def test_tar_windows_and_truncated(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for i in range(3):
            ti = tarfile.TarInfo(f"datei{i}.txt")
            ti.size, ti.mode, ti.mtime = 600, 0o666, 1700000000
            tf.addfile(ti, io.BytesIO(b"x" * 600))
    full = buf.getvalue()
    p = tmp_path / "win.tar"
    p.write_bytes(full)
    r = inspect_path(p, Options(engines=False))
    assert "Windows tar.exe" in _vals(r, "TAR-Archiv", "Packprogramm (Vermutung)")[0]
    assert not _vals(r, "TAR-Archiv", "Hinweis")

    cut = tmp_path / "cut.tar"
    cut.write_bytes(full[:3 * 512 + 1024])  # Kopf + Daten des ersten Eintrags, dann endet es
    r = inspect_path(cut, Options(engines=False))
    assert any("abgeschnitten" in v for v in _vals(r, "TAR-Archiv", "Hinweis"))


def test_no_mp3_for_filler_bytes(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"\xff" * 4096)
    assert detect(p).kind != "mp3"


def test_zstd_leading_skippable_and_dictionary(tmp_path):
    from remmeta.inspect.special.archive import _zstd

    zstd = _zstd()

    skip = struct.pack("<II", 0x184D2A50, 8) + b"RMSKIP!!"
    p = tmp_path / "teile.txt.zst"
    p.write_bytes(skip + zstd.compress(b"eins\n") + zstd.compress(b"zwei\n"))
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "zstd"
    assert [(c.name, c.size) for c in r.children] == [("teile.txt", 10)]
    assert _vals(r, "Komprimierte Datei", "Zusatzblöcke") == ["1 „skippable frames“"]

    d = zstd.train_dict([f"eintrag {i} RMCANARY wert {i * 7}\n".encode() * 3 for i in range(2000)], 2048)
    p = tmp_path / "dict.zst"
    p.write_bytes(zstd.compress(b"eintrag 5 RMCANARY wert 35\n" * 5, zstd_dict=d))
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, "Komprimierte Datei", "Wörterbuch-ID") == [str(d.dict_id)]
    assert _vals(r, "Komprimierte Datei", "Hinweis") == ["nicht entpackbar ohne das passende Wörterbuch"]


@needs_rar
def test_rar_encrypted_names_and_volumes(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.bin").write_bytes(bytes(range(256)) * 12)
    hp = tmp_path / "hp.rar"
    subprocess.run([RAR, "a", "-ep1", "-hpgeheim", str(hp), str(src / "a.bin")], check=True, capture_output=True)
    r = inspect_path(hp, Options(engines=False))
    assert _vals(r, "RAR-Archiv", "Verschlüsselt") == ["auch die Dateinamen (Kopf mit Passwort geschützt)"]
    assert not _vals(r, "RAR-Archiv", "Einträge")

    subprocess.run([RAR, "a", "-ep1", "-m0", "-v2k", str(tmp_path / "teile.rar"), str(src / "a.bin")], check=True,
                   capture_output=True)
    r = inspect_path(tmp_path / "teile.part2.rar", Options(engines=False))
    assert _vals(r, "RAR-Archiv", "Hinweis") == ["Folgeteil eines mehrteiligen Archivs (Teil 2)"]
