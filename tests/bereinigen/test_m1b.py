"""M1b: Bereinigen von WebP, GIF und HEIF (getestet mit AVIF: gleicher Container wie HEIC, aber Pillow kann es ohne
GPL-Baustein schreiben) sowie die Nachkontrolle ``residual``.

Canary-Methode (PLAN.md Abschnitt 8). Nur ausgedachte Daten, Dateien im Temp-Ordner. Randfälle: TESTLISTE.md.
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest
from make_fixtures import _exiftool_write
from test_m1a import _device_profile, _sha

from remmeta.core import residual
from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, HINTS
from remmeta.handlers import heif, webpchunks

XMP = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>RMCANARY_XMP</dc:creator>'
       b'</rdf:Description></rdf:RDF></x:xmpmeta>')


def _exif(orientation: int = 6) -> bytes:
    from PIL import Image

    ex = Image.Exif()
    ex[0x013B] = "RMCANARY_ARTIST Max Mustermann"
    ex[0x0112] = orientation
    return ex.tobytes()


def _frames(path: Path) -> list[bytes]:
    from PIL import Image, ImageSequence

    with Image.open(path) as im:
        return [f.convert("RGBA").tobytes() for f in ImageSequence.Iterator(im)]


def _check(rep, src: Path, before_sha: str) -> bytes:
    assert rep.status == CLEAN, (rep.error, rep.warnings)
    out = Path(rep.output).read_bytes()
    assert b"RMCANARY" not in out and b"Mustermann" not in out
    assert _sha(src) == before_sha
    return out


def test_webp_canary(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "bild.webp"
    Image.new("RGB", (48, 32), (20, 90, 200)).save(src, lossless=True, exif=_exif(), xmp=XMP,
                                                   icc_profile=_device_profile())
    _exiftool_write(src, "-GPSLatitude=47.1234", "-GPSLatitudeRef=N")
    src.write_bytes(src.read_bytes() + b"RMCANARY_ANGEHAENGT")
    before = _sha(src)

    rep = clean_file(src, et=exiftool)

    out = _check(rep, src, before)
    assert _frames(Path(rep.output)) == _frames(src)
    assert exiftool.read(rep.output, numeric=True).get("IFD0:Orientation") == 6
    chunks, _end = webpchunks.scan(out)
    kinds = [c for c, _, _ in chunks]
    assert b"XMP " not in kinds and b"ICCP" in kinds
    vp8x = next(s for c, s, _ in chunks if c == b"VP8X")
    assert out[vp8x + 8] & 0x04 == 0 and out[vp8x + 8] & 0x20  # XMP-Merker weg, ICC-Merker bleibt
    assert any("Farbprofil" in x for x in rep.removed)


@pytest.mark.parametrize("fmt", ["GIF", "WEBP"])
def test_animation_canary(tmp_path: Path, exiftool, fmt: str) -> None:
    from PIL import Image

    src = tmp_path / f"animation.{fmt.lower()}"
    frames = [Image.new("RGB", (16, 16), (i * 70, 255 - i * 70, 0)) for i in range(4)]
    extra = {"comment": b"RMCANARY_KOMMENTAR"} if fmt == "GIF" else {"exif": _exif(1)}
    frames[0].save(src, fmt, save_all=True, append_images=frames[1:], duration=80, loop=0, **extra)
    if fmt == "GIF":
        _exiftool_write(src, "-XMP-dc:Creator=RMCANARY_XMP")
    src.write_bytes(src.read_bytes() + b"RMCANARY_ANGEHAENGT")
    before = _sha(src)

    rep = clean_file(src, et=exiftool)

    _check(rep, src, before)
    assert _frames(Path(rep.output)) == _frames(src)  # alle Einzelbilder gleich
    meta = exiftool.read(rep.output)
    loop = meta.get("GIF:AnimationIterations", meta.get("RIFF:AnimationLoopCount"))
    assert loop in ("Infinite", "inf", 0)


def test_heif_canary(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "foto.avif"
    Image.new("RGB", (64, 48), (180, 40, 40)).save(src, exif=_exif(), xmp=XMP)
    src.write_bytes(src.read_bytes() + b"RMCANARY_ANGEHAENGT")
    before = _sha(src)

    rep = clean_file(src, et=exiftool)

    out = _check(rep, src, before)
    assert heif.same_image(src.read_bytes(), out)
    assert heif.parse(out).metadata_ids() == []
    assert {"EXIF (Eintrag)", "XMP (Eintrag)"} <= set(rep.removed)
    assert any("nach dem Bildende" in x for x in rep.removed)


def test_heif_detects_changed_image(tmp_path: Path) -> None:
    from PIL import Image

    src = tmp_path / "a.avif"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(src)
    data = src.read_bytes()
    h = heif.parse(data)
    _m, off, length = h.items[h.primary].extents[0]
    changed = bytearray(data)
    changed[off + length - 1] ^= 0xFF
    assert heif.same_image(data, data) and not heif.same_image(data, bytes(changed))


def test_residual_flags_leftovers() -> None:
    meta = {
        "IFD0:Orientation": "Rotate 90 CW", "ICC_Profile:ProfileDescription": "Display",
        "ICC_Profile:ProfileDescriptionML-de-DE": "Display", "ICC-header:DeviceManufacturer": "",
        "ICC-chrm:ChromaticityChannel1": "0.64 0.33", "System:FileName": "x.jpg", "Composite:ImageSize": "1x1",
        # dürfen nicht durchgehen:
        "IFD0:Artist": "RMCANARY", "ICC_Profile:MakeAndModel": "(Binary data 40 bytes)",
        "ICC-header:DeviceModel": "RMCANARY_Modell", "XMP-dc:Creator": "RMCANARY", "File:Comment": "RMCANARY",
    }
    assert set(residual.unexpected(meta)) == {"IFD0:Artist", "ICC_Profile:MakeAndModel", "ICC-header:DeviceModel",
                                               "XMP-dc:Creator", "File:Comment"}


def test_residual_turns_into_hint(tmp_path: Path, exiftool, monkeypatch) -> None:
    """Findet die Nachkontrolle etwas, heißt das Ergebnis „Sauber mit Hinweisen“, nie einfach „Sauber“."""
    from PIL import Image

    src = tmp_path / "x.png"
    Image.new("RGB", (4, 4)).save(src)
    monkeypatch.setattr(residual, "_ALLOWED", {k: set() for k in residual._ALLOWED})
    rep = clean_file(src, et=exiftool)
    assert rep.status == HINTS and rep.residual and "noch vorhanden" in rep.warnings[-1]


def test_gif_icc_profile(tmp_path: Path, exiftool) -> None:
    """GIF mit Monitorprofil im Anwendungsblock ICCRGBG1 (selten, aber möglich)."""
    from PIL import Image

    src = tmp_path / "icc.gif"
    Image.new("P", (8, 8)).save(src)
    data = src.read_bytes()
    profile = _device_profile()
    block = b"\x21\xff\x0bICCRGBG1012" + b"".join(
        bytes((len(profile[i:i + 255]),)) + profile[i:i + 255] for i in range(0, len(profile), 255)) + b"\0"
    packed = data[10]
    gct_end = 13 + (3 * 2 ** ((packed & 7) + 1) if packed & 0x80 else 0)
    src.write_bytes(data[:gct_end] + block + data[gct_end:])
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, (rep.error, rep.warnings)
    out = Path(rep.output).read_bytes()
    assert b"ICCRGBG1012" in out and b"RMCS" not in out and b"RMCANARY" not in out
    assert struct.unpack_from(">4s", out, out.index(b"ICCRGBG1012") + 11 + 1 + 36)[0] == b"acsp"
