"""M1a: Bereinigen-Kern (pipeline, fsclean, report, CLI ``clean``) mit JPEG und PNG.

Canary-Methode (PLAN.md Abschnitt 8, Prüfungen 1, 4, 5, 6). Nur ausgedachte Daten, Dateien im Temp-Ordner.
Randfälle stehen in TESTLISTE.md Abschnitt 3 (TB1).
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import zlib
from pathlib import Path

import pytest
from conftest import CANARY, UNICODE_NAME, make_png
from make_fixtures import _exiftool_write, add_zone_identifier, make_jpeg

from remmeta.cli import main
from remmeta.core import fsclean
from remmeta.core.pipeline import CleanOptions, clean_file, clean_paths, exit_code
from remmeta.core.report import CLEAN, ERROR, SKIPPED, UNSUPPORTED


def _sha(path: Path) -> str:
    h = hashlib.sha256(path.read_bytes())
    if os.name == "nt":
        try:
            h.update(Path(f"{path}:Zone.Identifier").read_bytes())
        except OSError:
            pass
    return h.hexdigest()


def _pixels(path: Path) -> bytes:
    from PIL import Image

    with Image.open(path) as im:
        return im.tobytes()


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def test_jpeg_canary(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "foto.jpg"
    make_jpeg(src)  # EXIF/GPS/XMP/Kommentar/Vorschaubild + angehängtes ZIP
    _exiftool_write(src, "-Orientation#=6", "-IPTC:By-line=RMCANARY_IPTC")
    has_ads = add_zone_identifier(src)
    before = _sha(src)

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings)
    out = Path(rep.output)
    assert out == tmp_path / "foto_clean.jpg"
    data = out.read_bytes()
    assert b"RMCANARY" not in data and b"Mustermann" not in data  # Prüfung 1
    assert _pixels(out) == _pixels(src)  # Prüfung 4
    assert _sha(src) == before  # Prüfung 5 (inkl. ADS)
    assert fsclean.alternate_streams(out) == []  # Prüfung 6
    if has_ads:
        assert fsclean.alternate_streams(src) == [":Zone.Identifier:$DATA"]
    after = exiftool.read(out, numeric=True)
    assert after.get("IFD0:Orientation") == 6  # bleibt, sonst steht das Bild quer
    assert not any(k.startswith(("GPS:", "XMP", "IPTC", "IFD1:")) for k in after)
    assert "IFD0:Artist" in rep.removed_entries and "GPS:GPSLatitude" in rep.removed_entries
    assert any("nach dem Bildende" in x for x in rep.removed)


def test_jpeg_keeps_icc(tmp_path: Path, exiftool) -> None:
    from PIL import Image, ImageCms

    src = tmp_path / "icc.jpg"
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.new("RGB", (32, 32), (10, 200, 30)).save(src, quality=90, icc_profile=icc, comment=b"RMCANARY_COM")
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, rep.error
    with Image.open(rep.output) as im:
        assert im.info.get("icc_profile") == icc
    assert b"RMCANARY" not in Path(rep.output).read_bytes()


def test_png_canary(tmp_path: Path, exiftool) -> None:
    src = make_png(tmp_path / UNICODE_NAME, {"Author": CANARY, "Comment": "RMCANARY_COMMENT"})
    raw = src.read_bytes()
    iend = raw.rindex(b"IEND") - 4
    t_ime = _png_chunk(b"tIME", struct.pack(">HBBBBB", 2024, 5, 6, 7, 8, 9))
    itxt = _png_chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00RMCANARY_XMP")
    src.write_bytes(raw[:iend] + t_ime + itxt + raw[iend:] + b"RMCANARY_ANGEHAENGT")
    before = _sha(src)

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings)
    out = Path(rep.output)
    assert out.name == "Bild äöü ß 日本語 €_clean.png"
    assert b"RMCANARY" not in out.read_bytes() and b"tIME" not in out.read_bytes()
    assert out.read_bytes().endswith(b"IEND\xaeB`\x82")
    assert _pixels(out) == _pixels(src)
    assert _sha(src) == before
    assert rep.after == {}


def test_names_folders_and_times(tmp_path: Path, exiftool) -> None:
    ordner = tmp_path / "urlaub" / "tag1"
    ordner.mkdir(parents=True)
    make_png(ordner / "a.png", {"Author": CANARY})
    make_png(tmp_path / "urlaub" / "b.png")
    # zweimal neben dem Original: unverändert → übersprungen; Kopie verändert → nie überschreiben, Zähler anhängen
    first = clean_file(ordner / "a.png", et=exiftool)
    assert clean_file(ordner / "a.png", et=exiftool).status == SKIPPED
    changed = make_png(Path(first.output), {"Comment": "vom Nutzer"}).read_bytes()
    second = clean_file(ordner / "a.png", et=exiftool)
    assert Path(second.output).name == "a_clean (2).png" and Path(first.output).read_bytes() == changed
    # Ordner mit Zielordner, neutralen Namen und festen Zeiten
    ziel = tmp_path / "ziel"
    reps = clean_paths([tmp_path / "urlaub"], CleanOptions(out_dir=ziel, rename=True, fixed_time=True))
    assert {Path(r.source).name for r in reps if r.status == SKIPPED} == {"a_clean (2).png"}  # unveränderte eigene Kopie
    reps = [r for r in reps if r.status != SKIPPED]
    assert len(reps) == 3 and all(r.status == CLEAN for r in reps), [r.error for r in reps]
    outs = sorted(Path(r.output).relative_to(ziel).as_posix() for r in reps)
    assert "urlaub/b.png" not in outs and any(o.startswith("urlaub/tag1/datei_") for o in outs)
    for r in reps:
        assert Path(r.output).stat().st_mtime_ns == fsclean.FIXED_TIME_NS
    assert not list(tmp_path.rglob("*.remmeta-tmp"))


def test_unsupported_broken_and_cli(tmp_path: Path, exiftool, capsys) -> None:
    txt = tmp_path / "notiz.rtf"
    txt.write_text("{\\rtf1 RMCANARY}", encoding="utf-8")
    broken = tmp_path / "kaputt.jpg"
    good = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (64, 64), (1, 2, 3)).save(good, "JPEG")
    broken.write_bytes(good.getvalue()[:300])  # mitten in den Bilddaten abgeschnitten

    assert clean_file(txt, et=exiftool).status == UNSUPPORTED
    rep = clean_file(broken, et=exiftool)
    assert rep.status == ERROR and rep.output is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["kaputt.jpg", "notiz.rtf"]  # keine Reste

    png = make_png(tmp_path / "ok.png", {"Author": CANARY})
    report = tmp_path / "bericht.json"
    assert main(["clean", str(png), "--report", str(report)]) == 0
    assert '"status": "sauber"' in report.read_text(encoding="utf-8")
    assert main(["clean", str(png), str(txt)]) == 1
    assert "Nicht unterstützt" in capsys.readouterr().out
    assert exit_code([rep]) == 2


@pytest.mark.parametrize("payload", [b"", b"\xff\xd8\xff\xe0\x00"])
def test_jpegseg_rejects_garbage(payload: bytes) -> None:
    from remmeta.handlers import jpegseg

    with pytest.raises(jpegseg.JpegError):
        jpegseg.rebuild(payload)


def _device_profile() -> bytes:
    """sRGB-Profil von Pillow, erweitert um Gerätedaten wie in Mac-Bildschirmfotos (ausgedachte Werte)."""
    from PIL import ImageCms

    base = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    n = struct.unpack_from(">I", base, 128)[0]
    tags = [struct.unpack_from(">4sII", base, 132 + 12 * i) for i in range(n)]
    entries = [(s, base[o:o + z]) for s, o, z in tags]
    entries += [(b"mmod", b"mmod" + b"\0" * 4 + b"RMCN" + b"RMCM" + b"RMCS" + b"\0" * 4 + b"\0" * 16),
                (b"vcgt", b"vcgt" + b"\0" * 4 + b"RMCANARY_KALIBRIERUNG")]
    table_end = 132 + 12 * len(entries)
    body, table = bytearray(), bytearray()
    for sig, data in entries:
        while (table_end + len(body)) % 4:
            body += b"\0"
        table += struct.pack(">4sII", sig, table_end + len(body), len(data))
        body += data
    head = bytearray(base[:128])
    head[48:56] = b"RMCARMCB"  # Gerätehersteller/-modell
    out = head + struct.pack(">I", len(entries)) + table + body
    out[0:4] = struct.pack(">I", len(out))
    return bytes(out)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_device_icc_profile(tmp_path: Path, exiftool, fmt: str) -> None:
    from PIL import Image, ImageCms

    profile = _device_profile()
    src = tmp_path / f"bildschirmfoto.{fmt.lower()}"
    Image.new("RGB", (16, 16), (200, 120, 30)).save(src, fmt, icc_profile=profile)
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, rep.error
    assert any("Farbprofil" in x for x in rep.removed)
    with Image.open(rep.output) as im:
        new = im.info["icc_profile"]
    for canary in (b"RMCN", b"RMCS", b"RMCA", b"RMCANARY"):
        assert canary not in Path(rep.output).read_bytes() and canary not in new
    # Farbumrechnung unverändert
    srgb = ImageCms.createProfile("sRGB")
    probe = Image.new("RGB", (4, 1))
    probe.putdata([(10, 20, 30), (200, 120, 30), (255, 255, 255), (0, 128, 255)])
    conv = [ImageCms.profileToProfile(probe, ImageCms.ImageCmsProfile(io.BytesIO(p)), srgb).tobytes()
            for p in (profile, new)]
    assert conv[0] == conv[1]
