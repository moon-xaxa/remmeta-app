"""M1c: Paranoid-Modus für Bilder (aus den Pixeln neu kodieren).

Nur ausgedachte Daten (Canary-Werte), Dateien im Temp-Ordner.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from make_fixtures import _exiftool_write, make_jpeg
from test_m1a import _device_profile, _sha
from test_m1b import XMP, _exif, _frames

from remmeta.cli import main
from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN
from remmeta.handlers import HandlerResult, Options
from remmeta.handlers.image import ImageHandler

PARANOID = CleanOptions(handler=Options(paranoid=True))


def _clean(src: Path, exiftool):
    before = _sha(src)
    rep = clean_file(src, PARANOID, et=exiftool)
    assert rep.status == CLEAN, (rep.error, rep.warnings)
    assert _sha(src) == before
    out = Path(rep.output)
    data = out.read_bytes()
    assert b"RMCANARY" not in data and b"Mustermann" not in data
    assert any("neu kodiert (Paranoid-Modus)" in x for x in rep.removed)
    return rep, out


def test_jpeg_rotated_and_reencoded(tmp_path: Path, exiftool) -> None:
    from PIL import Image, ImageChops, ImageOps, ImageStat

    src = make_jpeg(tmp_path / "foto.jpg")  # 96×64, EXIF/GPS/XMP/Vorschaubild + angehängtes ZIP
    _exiftool_write(src, "-Orientation#=6", f"-ICC_Profile<={_icc(tmp_path)}")

    rep, out = _clean(src, exiftool)

    with Image.open(src) as a, Image.open(out) as b:
        assert b.size == (64, 96)  # Drehung angewendet
        want = ImageOps.exif_transpose(a).convert("RGB")
        assert max(ImageStat.Stat(ImageChops.difference(want, b.convert("RGB"))).mean) < 3
        assert b.info.get("icc_profile")  # Farbprofil (entschärft) bleibt
    meta = exiftool.read(out, numeric=True)
    assert "IFD0:Orientation" not in meta and not any(k.startswith(("GPS:", "XMP", "IFD1:")) for k in meta)
    assert any("Drehung angewendet" in x for x in rep.removed)


def _icc(tmp_path: Path) -> Path:
    p = tmp_path / "geraet.icc"
    p.write_bytes(_device_profile())
    return p


@pytest.mark.parametrize("variant", ["rgb16", "palette"])
def test_png_lossless(tmp_path: Path, exiftool, variant: str) -> None:
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Author", "RMCANARY_AUTOR")
    src = tmp_path / f"{variant}.png"
    if variant == "rgb16":
        im = Image.new("I;16", (40, 30))
        im.putdata([i * 53 % 65536 for i in range(40 * 30)])
        im.save(src, pnginfo=info)
    else:
        im = Image.new("P", (40, 30))
        im.putpalette([v for i in range(256) for v in (i, 255 - i, i // 2)])
        im.putdata([i % 7 for i in range(40 * 30)])
        im.save(src, pnginfo=info, transparency=3)

    _rep, out = _clean(src, exiftool)

    assert _frames(out) == _frames(src)
    if variant == "rgb16":
        with Image.open(src) as a, Image.open(out) as b:
            assert b.mode == a.mode and b.tobytes() == a.tobytes()  # 16 Bit bleibt exakt


@pytest.mark.parametrize("fmt", ["GIF", "WEBP", "PNG"])
def test_animation_lossless(tmp_path: Path, exiftool, fmt: str) -> None:
    from PIL import Image

    src = tmp_path / f"animation.{fmt.lower()}"
    frames = [Image.new("RGB", (16, 16), (i * 70, 255 - i * 70, 0)) for i in range(4)]
    extra = {"comment": b"RMCANARY_KOMMENTAR"} if fmt == "GIF" else {"lossless": True} if fmt == "WEBP" else {}
    frames[0].save(src, fmt, save_all=True, append_images=frames[1:], duration=80, loop=0, **extra)

    rep, out = _clean(src, exiftool)

    assert _frames(out) == _frames(src)
    with Image.open(out) as im:
        assert im.n_frames == 4 and im.info.get("loop") == 0
    assert any("Animation (4 Bilder)" in x for x in rep.removed)


@pytest.mark.parametrize("fmt", ["WEBP", "AVIF"])
def test_lossy_webp_and_avif(tmp_path: Path, exiftool, fmt: str) -> None:
    from PIL import Image

    src = tmp_path / f"foto.{fmt.lower()}"
    Image.new("RGB", (64, 48), (180, 40, 40)).save(src, quality=80, exif=_exif(), xmp=XMP)

    rep, out = _clean(src, exiftool)

    with Image.open(out) as b:
        assert b.size == (48, 64)  # Orientation 6 angewendet
    assert any("Qualität 95" in x for x in rep.removed)


def test_heic_gets_hint(tmp_path: Path) -> None:
    dst = tmp_path / "x.heic"
    dst.write_bytes(b"unveraendert")
    res = HandlerResult()
    ImageHandler._paranoid(dst, "heic", None, Exception, res)
    assert dst.read_bytes() == b"unveraendert" and res.removed == []
    assert any("nicht möglich" in w for w in res.warnings)


def test_cli_and_default_off(tmp_path: Path, exiftool) -> None:
    import json

    src = make_jpeg(tmp_path / "a.jpg", thumbnail=False, appended_zip=False)
    normal = clean_file(src, et=exiftool)
    assert normal.status == CLEAN and not any("Paranoid" in x for x in normal.removed)
    Path(normal.output).unlink()
    report = tmp_path / "bericht.json"
    assert main(["clean", "--paranoid", "--report", str(report), str(src)]) == 0
    [rep] = json.loads(report.read_text(encoding="utf-8"))
    assert rep["status"] == CLEAN and any("Paranoid" in x for x in rep["removed"])
