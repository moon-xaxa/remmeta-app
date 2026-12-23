"""TB1d: Befunde aus dem Gesamttest mit echten Dateien (PLAN.md Abschnitt 28), nachgebaut mit ausgedachten Daten.

- iPhone-HEIC mit **zwei** Farbprofilen: beide werden entschärft (vorher nur das erste, ExifTool schreibt eines).
- Sony-HEIF: JPEG-Vorschaubild in festem Platz, dahinter Reste → mit Nullen überschrieben; ein nacktes
  Vorschaubild gilt als geprüft (keine Warnung „eingebettete Dateien“).
- Nachkontrolle: harmlose Technikfelder aus echten Dateien.
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from test_m1a import _device_profile
from test_tb1b import _avif_parts, _box, _clean, _fbox, _photo

from remmeta.core import residual
from remmeta.handlers import heif, jpegseg


def _jpeg(**kw) -> bytes:
    buf = io.BytesIO()
    _photo((16, 12)).save(buf, "JPEG", quality=80, **kw)
    return buf.getvalue()


def test_is_bare() -> None:
    bare = _jpeg()
    assert jpegseg.is_bare(bare)  # JFIF ist erlaubt
    assert jpegseg.is_bare(bare + b"\0" * 40)
    assert not jpegseg.is_bare(bare + b"\xff" * 10 + b"RMCANARY")
    assert not jpegseg.is_bare(_jpeg(comment=b"RMCANARY"))
    from PIL import Image

    ex = Image.Exif()
    ex[0x013B] = "RMCANARY"
    assert not jpegseg.is_bare(_jpeg(exif=ex.tobytes()))
    assert not jpegseg.is_bare(b"kein jpeg")


def test_residual_new_harmless_and_second_icc() -> None:
    left = residual.unexpected({
        "QuickTime:MaxPicAverageLightLevel": "64", "PNG:SuggestedPalette": "(Binary data 30 bytes)",
        "PNG:PaletteHistogram": "(Binary data 30 bytes)", "ICC-header2:ProfileVersion": "4.0.0",
        "ICC_Profile2:ProfileDescription": "Display", "ICC-header2:DeviceManufacturer": "",
        "ICC-header3:DeviceModel": "RMC1",
    })
    assert left == {"ICC-header3:DeviceModel": "RMC1"}  # Gerät im dritten Profil bleibt gemeldet


def _heif_two_profiles_and_thumb() -> bytes:
    """HEIF (AVIF, Daten im idat) mit Geräteprofil zweimal in ``ipco`` und einem JPEG-Vorschaubild (``thmb``), hinter
    dessen Bildende Reste stehen (wie bei Sony)."""
    ftyp, ipco, image, props = _avif_parts()
    colr = _box(b"colr", b"prof" + _device_profile())
    ipco = _box(b"ipco", ipco[8:] + colr + colr)
    thumb = _jpeg() + b"\xff" * 64 + b"RMCANARY Rest eines alten Vorschaubilds"
    blobs = [image, thumb]
    infe = [_fbox(b"infe", 2, struct.pack(">H", 1) + b"\0\0av01Color\0"),
            _fbox(b"infe", 2, struct.pack(">H", 2) + b"\0\0jpegThumb\0")]
    iinf = _fbox(b"iinf", 0, struct.pack(">H", 2) + b"".join(infe))
    iref = _fbox(b"iref", 0, _box(b"thmb", struct.pack(">HHH", 2, 1, 1)))
    ipma = _fbox(b"ipma", 0, struct.pack(">I", 1) + struct.pack(">H", 1) + bytes([len(props)]) + bytes(props))
    loc = bytearray([0x44, 0x00]) + struct.pack(">H", 2)
    off = 0
    for i, blob in zip((1, 2), blobs):
        loc += struct.pack(">HHHH", i, 1, 0, 1) + struct.pack(">II", off, len(blob))
        off += len(blob)
    meta = _fbox(b"meta", 0, b"".join([
        _fbox(b"hdlr", 0, b"\0" * 4 + b"pict" + b"\0" * 12 + b"\0"), _fbox(b"pitm", 0, struct.pack(">H", 1)),
        _fbox(b"iloc", 1, bytes(loc)), iinf, iref, _box(b"iprp", ipco + ipma), _box(b"idat", b"".join(blobs))]))
    return ftyp + meta


def test_heif_two_profiles_and_thumbnail_tail(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "zwei_profile.avif"
    src.write_bytes(_heif_two_profiles_and_thumb())
    old = heif.icc_profiles(src.read_bytes())
    assert len(old) == 2
    rep, data = _clean(src, exiftool)  # Status „Sauber“: kein Canary, kein ungeprüftes Vorschaubild
    new = heif.icc_profiles(data)
    assert len(new) == 2 and [len(p) for p in new] == [len(p) for p in old]  # an Ort und Stelle
    for p in new:
        assert p[48:56] == b"\0" * 8 and b"RMC" not in p
        assert struct.unpack_from(">I", p, 0)[0] == len(p)
    assert any("Reste hinter dem Vorschaubild" in x for x in rep.removed)
    h = heif.parse(data)
    thumb = h.data(data, 2)
    assert jpegseg.is_bare(thumb) and thumb.startswith(_jpeg())
    from PIL import Image

    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.tobytes() == b.tobytes()
