"""V6a: ZIP, TAR, gzip/bzip2/xz. Nur ausgedachte Testdaten (Canary-Werte)."""

from __future__ import annotations

import bz2
import datetime as dt
import gzip
import io
import lzma
import struct
import tarfile
import zipfile

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Limits, Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.summary import summarize

QUARANTINE = b"0083;6757a2c0;Safari;RMCANARY-EVENT"
SHA = "0123456789abcdef0123456789abcdef01234567"


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def _mac_zip(path):
    utc = int(dt.datetime(2024, 5, 6, 7, 8, 10, tzinfo=dt.UTC).timestamp())
    ut = struct.pack("<HHBI", 0x5455, 5, 1, utc)
    ux = struct.pack("<HHBB", 0x7875, 11, 1, 4) + struct.pack("<I", 501) + bytes([4]) + struct.pack("<I", 20)
    with zipfile.ZipFile(path, "w") as zf:
        zf.comment = b"RMCANARY_ZIPKOMMENTAR"
        for name, data in (("ordner/IMG_20240506_090810.txt", b"hallo"), ("__MACOSX/ordner/._x", b"\x00" * 10)):
            zi = zipfile.ZipInfo(name, date_time=(2024, 5, 6, 9, 8, 10))
            zi.create_system = 3
            zi.external_attr = 0o100644 << 16
            zi.extra = ut + ux
            zf.writestr(zi, data)
    return path


def test_zip_details(tmp_path):
    r = inspect_path(_mac_zip(tmp_path / "a.zip"), Options(engines=False))
    assert _vals(r, "ZIP-Archiv", "Zeitzone beim Packen") == ["UTC+02:00"]
    assert _vals(r, "ZIP-Archiv", "Archiv-Kommentar") == ["RMCANARY_ZIPKOMMENTAR"]
    assert "UID 501, GID 20" in _vals(r, "ZIP-Archiv", "Besitzer (Unix-Nummern)")[0]
    assert "__MACOSX" in _vals(r, "ZIP-Archiv", "Packprogramm (Vermutung)")[0]
    assert "UTC 2024-05-06 07:08:10" in _vals(r, "ZIP-Inhalt", "ordner/IMG_20240506_090810.txt")[0]
    assert any(fa.label == "Gepackt mit" for fa in summarize(r).facts)
    child = next(c for c in r.children if c.name.endswith(".txt"))
    assert child.field("Dateiname", "Datum im Namen") is not None  # echter Name aus dem Archiv wird gedeutet


def test_zip_codepage_names(tmp_path):
    p = tmp_path / "w.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("x.txt", b"x")
    raw = p.read_bytes().replace(b"x.txt", b"\x84.txt")  # „ä“ in CP850, gleiche Länge
    p.write_bytes(raw)
    r = inspect_path(p, Options(engines=False))
    assert "DOS-Codepage" in _vals(r, "ZIP-Archiv", "Kodierung der Namen")[0]


def _tar_gz(path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT, pax_headers={"comment": SHA}) as tf:
        ti = tarfile.TarInfo("projekt/notiz.txt")
        data = b"RMCANARY_TARINHALT"
        ti.size, ti.mtime, ti.uname, ti.gname, ti.uid, ti.gid = len(data), 1714979290, "rmcanaryuser", "staff", 501, 20
        ti.pax_headers = {"LIBARCHIVE.xattr.com.apple.quarantine": __import__("base64").b64encode(QUARANTINE).decode()}
        tf.addfile(ti, io.BytesIO(data))
    path.write_bytes(gzip.compress(buf.getvalue(), mtime=0))
    return path


def test_tar_gz(tmp_path):
    r = inspect_path(_tar_gz(tmp_path / "p.tar.gz"), Options(engines=False))
    assert _vals(r, "Komprimierte Datei", "Originalzeit") == ["nicht gespeichert"]
    tar = r.children[0]
    assert tar.name == "p.tar" and tar.kind == "tar"
    user = tar.field("TAR-Archiv", "Benutzer")
    assert "rmcanaryuser" in user.value and user.risk == RISK_WARN
    assert _vals(tar, "TAR-Archiv", "Git-Commit") == [SHA]
    assert "Safari" in _vals(tar, "TAR-Archiv", "Attribut com.apple.quarantine")[0]
    assert any("Download-Herkunft" in w for w in tar.warnings)
    assert tar.children[0].name == "projekt/notiz.txt"


def test_gzip_bz2_xz(tmp_path):
    raw = io.BytesIO()
    with gzip.GzipFile(filename="RMCANARY_original.txt", mode="wb", fileobj=raw, mtime=1714979290) as g:
        g.write(b"inhalt")
    (tmp_path / "a.gz").write_bytes(raw.getvalue())
    (tmp_path / "b.txt.bz2").write_bytes(bz2.compress(b"inhalt") * 2)  # zwei Datenströme
    (tmp_path / "c.txt.xz").write_bytes(lzma.compress(b"inhalt"))
    g = inspect_path(tmp_path / "a.gz", Options(engines=False))
    assert _vals(g, "Komprimierte Datei", "Originalname") == ["RMCANARY_original.txt"]
    assert _vals(g, "Komprimierte Datei", "Originalzeit") == ["2024-05-06 07:08:10 UTC"]
    assert g.children[0].name == "RMCANARY_original.txt"
    b = inspect_path(tmp_path / "b.txt.bz2", Options(engines=False))
    assert b.children[0].name == "b.txt" and b.children[0].size == 12
    assert "2 aneinandergehängte" in _vals(b, "Komprimierte Datei", "Teile")[0]
    x = inspect_path(tmp_path / "c.txt.xz", Options(engines=False))
    assert "CRC64" in _vals(x, "Komprimierte Datei", "Format")[0] and x.children[0].name == "c.txt"


def test_gzip_broken_and_limit(tmp_path):
    data = gzip.compress(b"A" * 200000)
    (tmp_path / "kaputt.gz").write_bytes(data[:40])
    r = inspect_path(tmp_path / "kaputt.gz", Options(engines=False))
    assert not r.errors and any("vorzeitig" in v for v in _vals(r, "Komprimierte Datei", "Hinweis"))
    (tmp_path / "gross.gz").write_bytes(data)
    r = inspect_path(tmp_path / "gross.gz", Options(engines=False, limits=Limits(max_child_size=1000)))
    assert _vals(r, "Komprimierte Datei", "Nicht entpackt (Limit)") and not r.children
