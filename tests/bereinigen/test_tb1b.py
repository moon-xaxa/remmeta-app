"""TB1b: Randfälle Bereinigen für Bilder (TESTLISTE.md Abschnitt 3: JPEG/PNG, WebP/GIF/HEIF, Paranoid-Modus), mit
selbst gebauten Dateien. Echte Gegenproben (Handy-JPEG, iPhone-HEIC) folgen in TB1d.

Jeder Fall prüft: Canary weg, Original unverändert, Status wie erwartet; bei normalem Bereinigen prüft der Handler
selbst, dass die Pixel (bzw. bei HEIF die kodierten Bilddaten) gleich sind. Nur ausgedachte Daten.
"""

from __future__ import annotations

import io
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
from make_fixtures import _exiftool_write
from test_m1a import _device_profile, _sha

from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN, ERROR, HINTS
from remmeta.handlers import Options, heif, jpegseg, pngchunks, webpchunks

PARANOID = CleanOptions(handler=Options(paranoid=True))


def _clean(src: Path, exiftool, status: str = CLEAN, opts: CleanOptions | None = None):
    before = _sha(src)
    rep = clean_file(src, opts or CleanOptions(), et=exiftool)
    assert rep.status == status, (rep.error, rep.warnings, rep.residual)
    assert _sha(src) == before
    if status == ERROR:
        assert rep.output is None
        return rep, b""
    data = Path(rep.output).read_bytes()
    assert b"RMCANARY" not in data and b"Mustermann" not in data
    return rep, data


def _canary(path: Path, *extra: str) -> Path:
    _exiftool_write(path, "-Artist=RMCANARY_ARTIST Max Mustermann", "-XMP-dc:Creator=RMCANARY_XMP", *extra)
    return path


def _photo(size=(64, 48)):
    from PIL import Image

    return Image.effect_mandelbrot(size, (-2, -1.2, 1, 1.2), 60).convert("RGB")


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _rgba_frames(path: Path) -> list[bytes]:
    from PIL import Image, ImageSequence

    with Image.open(path) as im:
        return [f.convert("RGBA").tobytes() for f in ImageSequence.Iterator(im)]


# --- JPEG ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["cmyk", "grau", "progressiv", "restart_marker"])
def test_jpeg_variants(tmp_path: Path, exiftool, variant: str) -> None:
    from PIL import Image

    src = tmp_path / f"{variant}.jpg"
    if variant == "cmyk":
        _photo().convert("CMYK").save(src, quality=90)
    elif variant == "grau":
        _photo().convert("L").save(src)
    elif variant == "progressiv":
        _photo().save(src, progressive=True)
    else:
        _photo().save(src, restart_marker_blocks=1)
    _canary(src)

    rep, data = _clean(src, exiftool)  # CMYK: Adobe-Felder gelten als harmlos, sonst „mit Hinweisen“

    segs, _ = jpegseg.scan(data)
    markers = {s.marker for s in segs}
    if variant == "cmyk":
        assert any(s.marker == 0xEE for s in segs)  # Adobe-Segment bleibt (Farbumrechnung)
    if variant == "progressiv":
        assert 0xC2 in markers
    if variant == "restart_marker":
        assert 0xDD in markers and b"\xff\xd0" in data
    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.tobytes() == b.tobytes()


def test_jpeg_orientation_only_in_xmp(tmp_path: Path, exiftool) -> None:
    """Steht die Drehung nur im XMP, schreibt ExifTool sie ins EXIF – sie geht nicht verloren."""
    from PIL import Image

    src = tmp_path / "nur_xmp.jpg"
    _photo().save(src)
    _exiftool_write(src, "-XMP-tiff:Orientation#=6", "-XMP-dc:Creator=RMCANARY_XMP")
    rep, _ = _clean(src, exiftool)
    assert exiftool.read(rep.output, numeric=True).get("IFD0:Orientation") == 6
    with Image.open(rep.output) as im:
        assert im.getexif().get(0x0112) == 6


def test_jpeg_jfif_thumbnail(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "jfif_vorschau.jpg"
    _photo().save(src)
    raw = src.read_bytes()
    assert raw[2:4] == b"\xff\xe0"
    app0 = b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x02\x02" + b"RMCANARY_PX!"  # 2×2-Vorschaubild (12 Bytes)
    src.write_bytes(raw[:2] + b"\xff\xe0" + struct.pack(">H", len(app0) + 2) + app0
                    + raw[4 + struct.unpack(">H", raw[4:6])[0]:])
    rep, data = _clean(src, exiftool)
    app0s = [s for s in jpegseg.scan(data)[0] if s.marker == 0xE0]
    assert all(s.end - s.start == 18 for s in app0s)  # höchstens ein JFIF-Kopf ohne Vorschaubild


def test_jpeg_mpf_gain_map(tmp_path: Path, exiftool) -> None:
    """Handy-JPEG mit MPF: Pillow liest es als „MPO“ mit zwei Einzelbildern; verglichen wird nur das Hauptbild,
    das Zusatzbild (Gain-Map/Tiefenkarte) fällt weg und der Bericht sagt, was das bedeutet."""
    from PIL import Image

    src = tmp_path / "handy.jpg"
    _photo().save(src, "MPO", save_all=True, append_images=[Image.new("RGB", (32, 24), (200, 200, 200))])
    _canary(src, "-Model=RMCANARY_Handy")
    assert b"MPF\x00" in src.read_bytes()
    rep, data = _clean(src, exiftool)
    assert data.count(b"\xff\xd8") == 1 and b"MPF\x00" not in data
    assert any(x.startswith("Weitere Bilder nach dem Hauptbild") and "HDR" in x for x in rep.removed), rep.removed
    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.tobytes() == b.tobytes()


# --- Farbprofile -----------------------------------------------------------------------------------------


def _profile(extra: list[tuple[bytes, bytes]], version: int = 2, base: bytes | None = None) -> bytes:
    """Geräteprofil (wie ``_device_profile``) mit zusätzlichen Tags und gewünschter Hauptversion."""
    base = base or _device_profile()
    n = struct.unpack_from(">I", base, 128)[0]
    entries = [(s, base[o:o + z]) for s, o, z in (struct.unpack_from(">4sII", base, 132 + 12 * i) for i in range(n))]
    entries += extra
    table_end = 132 + 12 * len(entries)
    body, table = bytearray(), bytearray()
    for sig, data in entries:
        while (table_end + len(body)) % 4:
            body += b"\0"
        table += struct.pack(">4sII", sig, table_end + len(body), len(data))
        body += data
    out = bytearray(base[:128]) + struct.pack(">I", len(entries)) + table + body
    out[0:4] = struct.pack(">I", len(out))
    out[8] = version
    return bytes(out)


def _text_tag(text: str) -> bytes:
    a = text.encode() + b"\0"
    return b"desc" + b"\0" * 4 + struct.pack(">I", len(a)) + a + b"\0" * 78


PROFILES = {
    # über 64 KB: verteilt auf mehrere APP2-Segmente
    "gross": lambda: _profile([(b"ndin", b"ndin" + b"\0" * 4 + b"RMCANARY_NDIN" * 6000)]),
    "v4_mluc": lambda: _profile([], version=4),
    # Windows-Monitorprofil (aus EDID): Hersteller/Modell als Text, WCS-Daten
    "windows": lambda: _profile([(b"dmnd", _text_tag("RMCANARY Hersteller")), (b"dmdd", _text_tag("RMCANARY Monitor")),
                                 (b"MS00", b"MS00" + b"\0" * 4 + "RMCANARY_WCS".encode("utf-16-le"))]),
}


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
@pytest.mark.parametrize("name", list(PROFILES))
def test_device_profiles(tmp_path: Path, exiftool, name: str, fmt: str) -> None:
    from PIL import Image, ImageCms

    profile = PROFILES[name]()
    src = tmp_path / f"{name}.{fmt.lower()}"
    _photo().save(src, fmt, icc_profile=profile)
    if name == "gross" and fmt == "JPEG":
        assert src.read_bytes().count(b"ICC_PROFILE\x00") >= 2
    rep, data = _clean(src, exiftool)
    assert any("Gerätedaten im Farbprofil" in x for x in rep.removed)
    with Image.open(rep.output) as im:
        new = im.info["icc_profile"]
    assert new[8] == profile[8] and b"RMCANARY" not in new and new[48:56] == b"\0" * 8
    p = ImageCms.ImageCmsProfile(io.BytesIO(new))
    assert ImageCms.getProfileDescription(p).strip() == "Display"
    # Farbumrechnung unverändert
    srgb = ImageCms.createProfile("sRGB")
    probe = _photo((16, 4))
    old_t = ImageCms.buildTransform(ImageCms.ImageCmsProfile(io.BytesIO(profile)), srgb, "RGB", "RGB")
    new_t = ImageCms.buildTransform(p, srgb, "RGB", "RGB")
    assert ImageCms.applyTransform(probe, old_t).tobytes() == ImageCms.applyTransform(probe, new_t).tobytes()


def test_broken_profile(tmp_path: Path, exiftool) -> None:

    bad = bytearray(_device_profile())
    struct.pack_into(">I", bad, 128, 999)  # Tag-Tabelle zeigt hinter das Profilende
    src = tmp_path / "kaputtes_profil.jpg"
    _photo().save(src, icc_profile=bytes(bad))
    rep, _ = _clean(src, exiftool, ERROR)
    assert rep.error.startswith("Farbprofil beschädigt")


# --- PNG -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["16bit", "palette_trns", "apng", "farbangaben"])
@pytest.mark.parametrize("paranoid", [False, True], ids=["normal", "paranoid"])
def test_png_variants(tmp_path: Path, exiftool, variant: str, paranoid: bool) -> None:
    from PIL import Image

    src = tmp_path / f"{variant}.png"
    if variant == "16bit":
        Image.linear_gradient("L").resize((40, 20)).convert("I").point(lambda v: v * 257).convert("I;16").save(src)
    elif variant == "palette_trns":
        im = _photo((40, 20)).convert("P", palette=Image.Palette.ADAPTIVE, colors=16)
        im.save(src, transparency=3)
    elif variant == "apng":
        frames = [Image.new("RGBA", (16, 16), (i * 60, 0, 255 - i * 60, 128 + i * 40)) for i in range(4)]
        frames[0].save(src, save_all=True, append_images=frames[1:], duration=50, loop=0, blend=1, disposal=1)
    else:
        _photo((16, 8)).save(src)
        raw = src.read_bytes()
        src.write_bytes(raw[:33] + _chunk(b"gAMA", struct.pack(">I", 45455)) + _chunk(b"sBIT", b"\x05\x06\x05")
                        + _chunk(b"cHRM", struct.pack(">8I", 31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000))
                        + _chunk(b"sRGB", b"\x00") + raw[33:])
    _canary(src)

    rep, data = _clean(src, exiftool, opts=PARANOID if paranoid else None)

    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))
    kinds = [c for c, _, _ in pngchunks.scan(data)[0]]
    if variant == "farbangaben":  # ExifTool löscht gAMA/sRGB mit -all=; sie werden wieder eingesetzt
        assert {b"gAMA", b"sBIT", b"cHRM", b"sRGB"} <= set(kinds)
    if variant == "apng":
        assert kinds.count(b"fcTL") == 4


@pytest.mark.parametrize("case", ["cgbi", "falsche_crc", "abgeschnitten_png", "abgeschnitten_jpeg",
                                  "abgeschnitten_webp"])
def test_broken_images(tmp_path: Path, exiftool, case: str) -> None:
    """Fehler statt Kopie, mit verständlicher Meldung (nicht ExifTools englischer Text mit Temp-Pfad)."""

    ext = case.rsplit("_", 1)[-1] if case.startswith("abgeschnitten") else "png"
    src = tmp_path / f"{case}.{ext}"
    _photo().save(src, quality=85) if ext != "png" else _photo().save(src)
    raw = src.read_bytes()
    if case == "cgbi":  # iPhone-optimiertes PNG: unbekannter kritischer Chunk
        src.write_bytes(raw[:8] + _chunk(b"CgBI", b"\x50\x00\x20\x06") + raw[8:])
        want = "CgBI"
    elif case == "falsche_crc":
        b = bytearray(raw)
        b[b.find(b"IDAT") + 6] ^= 0xFF
        src.write_bytes(bytes(b))
        want = "Prüfsumme"
    else:
        src.write_bytes(raw[:len(raw) * 2 // 3])
        want = "Datei beschädigt"
    rep, _ = _clean(src, exiftool, ERROR)
    assert want in rep.error and "Temp" not in rep.error and ":/" not in rep.error, rep.error


def test_very_large_image(tmp_path: Path, exiftool, monkeypatch) -> None:
    """Über Pillows Bomben-Grenze: normal → Kopie mit Hinweis (Pixelvergleich übersprungen); Paranoid → Fehler mit
    verständlicher Meldung. Grenze heruntergesetzt, damit der Test schnell bleibt."""
    from PIL import Image

    src = tmp_path / "riesig.png"
    _photo((80, 60)).save(src)
    _canary(src)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    rep, _ = _clean(src, exiftool, HINTS)
    assert any("Pixelvergleich übersprungen" in w for w in rep.warnings)
    rep, _ = _clean(src, exiftool, ERROR, PARANOID)
    assert "zu groß" in rep.error and "Ohne Paranoid-Modus" in rep.error


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS-Rechte")
def test_output_folder_without_write_permission(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "foto.jpg"
    _photo().save(src)
    target = tmp_path / "gesperrt"
    target.mkdir()
    deny = ["icacls", str(target), "/deny", "*S-1-1-0:(OI)(CI)(W,AD,WD)"]
    if subprocess.run(deny, capture_output=True).returncode:
        pytest.skip("icacls nicht verfügbar")
    try:
        rep = clean_file(src, CleanOptions(out_dir=target), et=exiftool)
    finally:
        subprocess.run(["icacls", str(target), "/remove:d", "*S-1-1-0"], capture_output=True)
    assert rep.status == ERROR and rep.output is None and rep.error
    assert not any(target.iterdir())


# --- WebP / GIF ------------------------------------------------------------------------------------------


def test_webp_lossy_with_alpha(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "alpha.webp"
    im = _photo((40, 30)).convert("RGBA")
    im.putalpha(Image.linear_gradient("L").resize((40, 30)))
    im.save(src, quality=80)
    _canary(src)
    rep, data = _clean(src, exiftool)
    assert b"ALPH" in [c for c, _, _ in webpchunks.scan(data)[0]]
    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))


def test_webp_unknown_chunk(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "unbekannt.webp"
    Image.new("RGB", (40, 30), (10, 20, 30)).save(src, lossless=True, exif=Image.Exif().tobytes())
    raw = src.read_bytes() + b"RMCX" + struct.pack("<I", 20) + b"RMCANARY_UNBEKANNT__"
    src.write_bytes(raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:])
    rep, _ = _clean(src, exiftool)
    assert "RMCX" in rep.removed


def _gif(tmp_path: Path, name: str, **kw) -> tuple[Path, bytes]:
    from PIL import Image

    src = tmp_path / name
    im = Image.new("P", (10, 10), 1)
    im.putpalette([0, 0, 0, 200, 30, 30, 30, 200, 30, 30, 30, 200])
    im.paste(2, (2, 2, 6, 6))
    im.save(src, **kw)
    return src, src.read_bytes()


def test_gif87a_and_missing_trailer(tmp_path: Path, exiftool) -> None:
    src, raw = _gif(tmp_path, "alt.gif")
    src.write_bytes(b"GIF87a" + raw[6:] + b"RMCANARY_ANGEHAENGT")
    _rep, data = _clean(src, exiftool)
    assert data.startswith(b"GIF87a") and data.endswith(b";")

    src, raw = _gif(tmp_path, "ohne_ende.gif", comment=b"RMCANARY_KOMMENTAR")
    assert raw.endswith(b";")
    src.write_bytes(raw[:-1])  # fehlendes Abschluss-Byte: häufig, wird ergänzt
    rep, data = _clean(src, exiftool)
    assert data.endswith(b";") and "Kommentar" in rep.removed


def test_gif_plain_text_block(tmp_path: Path, exiftool) -> None:
    """Klartext-Block: zeigt praktisch kein Programm an (versteckter Text) → fällt weg, samt seinem Steuerblock;
    der Steuerblock des folgenden Bildes (Verzögerung 9) bleibt."""
    src, raw = _gif(tmp_path, "klartext.gif", duration=90)
    gce = raw.find(b"\x21\xf9")
    assert raw[gce + 4:gce + 6] == b"\x09\x00"
    text = b"\x21\xf9\x04\x00\x07\x00\x00\x00" + b"\x21\x01\x0c" + bytes(12) + b"\x10RMCANARY_KLARTXT\x00"
    src.write_bytes(raw[:gce] + text + raw[gce:])
    rep, data = _clean(src, exiftool)
    assert "Klartext-Block (unsichtbarer Text)" in rep.removed
    assert data.count(b"\x21\xf9") == 1 and b"\x21\x01" not in data
    assert data[data.find(b"\x21\xf9") + 4] == 9


def test_gif_foreign_application_block(tmp_path: Path, exiftool) -> None:
    src, raw = _gif(tmp_path, "imagemagick.gif")
    pos = raw.find(b"\x2c")
    src.write_bytes(raw[:pos] + b"\x21\xff\x0bMGK8BIM0000" + b"\x10RMCANARY_8BIM___\x00" + raw[pos:])
    rep, _ = _clean(src, exiftool)
    assert "Anwendungsblock „MGK8BIM0000“" in rep.removed


def test_gif_more_than_2000_frames(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "lang.gif"
    frames = []
    for i in range(2050):
        f = Image.new("P", (4, 4), i % 2)
        f.putpalette([0, 0, 0, 255, 255, 255])
        frames.append(f)
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=20, optimize=False, comment=b"RMCANARY")
    _rep, data = _clean(src, exiftool)
    with Image.open(io.BytesIO(data)) as im:
        assert im.n_frames == 2050


# --- HEIF ------------------------------------------------------------------------------------------------


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + typ + payload


def _fbox(typ: bytes, version: int, payload: bytes, flags: int = 0) -> bytes:
    return _box(typ, bytes([version]) + flags.to_bytes(3, "big") + payload)


def _avif_parts() -> tuple[bytes, bytes, bytes, list[int]]:
    """(ftyp, ipco, kodiertes Bild, Eigenschaften des Bildes) aus einer von Pillow geschriebenen AVIF."""

    buf = io.BytesIO()
    _photo((40, 30)).save(buf, "AVIF", quality=90)
    raw = buf.getvalue()
    h = heif.parse(raw)
    ftyp_end = struct.unpack_from(">I", raw, 0)[0]
    ipco = props = None
    for typ, s, e in heif._boxes(raw, 0, len(raw)):
        if typ != b"meta":
            continue
        for t2, s2, e2 in heif._boxes(raw, s + 4, e):
            if t2 == b"iprp":
                for t3, s3, e3 in heif._boxes(raw, s2, e2):
                    if t3 == b"ipco":
                        ipco = raw[s3 - 8:e3]
                    elif t3 == b"ipma":  # Version 0, Merker 0: 16-Bit-IDs, 1 Byte je Zuordnung
                        n = raw[s3 + 10]
                        props = list(raw[s3 + 11:s3 + 11 + n])
    return raw[:ftyp_end], ipco, h.data(raw, h.primary), props


def _exif_item() -> bytes:
    from PIL import Image

    ex = Image.Exif()
    ex[0x013B] = "RMCANARY_ARTIST Max Mustermann"
    return struct.pack(">I", 6) + ex.tobytes()  # tobytes() beginnt mit „Exif\0\0“, Offset zeigt dahinter


XMP = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>RMCANARY_XMP</dc:creator>'
       b'</rdf:Description></rdf:RDF></x:xmpmeta>')


def _heif(variant: str) -> bytes:
    """HEIF (AVIF) mit Hauptbild, EXIF- und XMP-Eintrag in einer seltenen Bauweise:
    ``idat`` (Daten im meta-Kasten), ``iloc_v2`` (32-Bit-IDs) oder ``mdat64`` (64-Bit-Größe des mdat)."""
    ftyp, ipco, image, props = _avif_parts()
    wide = variant == "iloc_v2"
    ids = (70001, 70002, 70003) if wide else (1, 2, 3)
    blobs = [image, _exif_item(), XMP]
    idw = ">I" if wide else ">H"
    method = 1 if variant == "idat" else 0

    def meta(offsets: list[int]) -> bytes:
        infe = [_fbox(b"infe", 3 if wide else 2, struct.pack(idw, i) + b"\0\0" + t + name + b"\0" + extra)
                for i, t, name, extra in ((ids[0], b"av01", b"Color", b""), (ids[1], b"Exif", b"", b""),
                                          (ids[2], b"mime", b"", b"application/rdf+xml\0"))]
        iinf = _fbox(b"iinf", 1 if wide else 0, struct.pack(">I" if wide else ">H", 3) + b"".join(infe))
        iref = _fbox(b"iref", 1 if wide else 0, b"".join(
            _box(b"cdsc", struct.pack(idw, i) + struct.pack(">H", 1) + struct.pack(idw, ids[0])) for i in ids[1:]))
        ipma = _fbox(b"ipma", 1 if wide else 0, struct.pack(">I", 1) + struct.pack(idw, ids[0])
                     + bytes([len(props)]) + bytes(props))
        version = 2 if wide else 1
        loc = bytearray([0x44, 0x00])  # Offset 4 Bytes, Länge 4 Bytes, ohne Basis und Index
        loc += struct.pack(">I" if wide else ">H", 3)
        for i, off, blob in zip(ids, offsets, blobs):
            loc += struct.pack(idw, i) + struct.pack(">H", method) + b"\0\0" + struct.pack(">H", 1)
            loc += struct.pack(">II", off, len(blob))
        parts = [_fbox(b"hdlr", 0, b"\0" * 4 + b"pict" + b"\0" * 12 + b"\0"),
                 _fbox(b"pitm", 1 if wide else 0, struct.pack(idw, ids[0])), _fbox(b"iloc", version, bytes(loc)),
                 iinf, iref, _box(b"iprp", ipco + ipma)]
        if variant == "idat":
            parts.append(_box(b"idat", b"".join(blobs)))
        return _fbox(b"meta", 0, b"".join(parts))

    rel = [sum(len(b) for b in blobs[:i]) for i in range(3)]
    if variant == "idat":
        return ftyp + meta(rel)
    mdat_head = 16 if variant == "mdat64" else 8
    start = len(ftyp) + len(meta(rel)) + mdat_head
    body = b"".join(blobs)
    mdat = (struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + len(body)) if variant == "mdat64"
            else struct.pack(">I", 8 + len(body)) + b"mdat") + body
    return ftyp + meta([start + r for r in rel]) + mdat


@pytest.mark.parametrize("variant", ["idat", "iloc_v2", "mdat64"])
def test_heif_layouts(tmp_path: Path, exiftool, variant: str) -> None:
    from PIL import Image

    src = tmp_path / f"{variant}.avif"
    src.write_bytes(_heif(variant))
    h = heif.parse(src.read_bytes())
    assert len(h.metadata_ids()) == 2  # EXIF und XMP mit Inhalt
    rep, data = _clean(src, exiftool)
    assert not heif.parse(data).metadata_ids()
    assert heif.same_image(src.read_bytes(), data)
    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.tobytes() == b.tobytes()


def test_heif_device_profile(tmp_path: Path, exiftool) -> None:
    """Geräteprofil in HEIF: wird jetzt entschärft zurückgeschrieben (vorher nur gemeldet)."""
    from PIL import Image

    src = tmp_path / "geraet.avif"
    _photo((40, 30)).save(src, quality=90, icc_profile=_device_profile())
    _canary(src)
    rep, data = _clean(src, exiftool)
    assert any("Gerätedaten im Farbprofil" in x for x in rep.removed)
    (new,) = heif.icc_profiles(data)
    assert new[48:56] == b"\0" * 8 and b"RMC" not in new
    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.tobytes() == b.tobytes()


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _append_to_moov(raw: bytes, extra: bytes) -> bytes:
    """``extra`` hinten an ``moov`` anhängen; liegt ``mdat`` dahinter, alle Offsets darauf verschieben
    (``stco`` der Spur, ``iloc`` mit 4-Byte-Offsets wie bei Pillow)."""
    pos = raw.find(b"moov") - 4
    size = struct.unpack_from(">I", raw, pos)[0]
    end, shift = pos + size, len(extra)
    out = bytearray(raw[:end] + extra + raw[end:])
    struct.pack_into(">I", out, pos, size + shift)
    stco = raw.find(b"stco", pos, end)
    for i in range(struct.unpack_from(">I", raw, stco + 8)[0]):
        off = stco + 12 + 4 * i
        struct.pack_into(">I", out, off, struct.unpack_from(">I", raw, off)[0] + shift)
    for item in heif.parse(raw).items.values():
        for (lp, width), (_m, off, _l) in zip(item.length_fields, item.extents):
            assert width == 4 and raw[lp - 4:lp] == struct.pack(">I", off)
            if off >= end:
                struct.pack_into(">I", out, lp - 4, off + shift)
    return bytes(out)


def test_heif_image_sequence(tmp_path: Path, exiftool) -> None:
    """Bildfolge (``avis``/``msf1``): Zeiten im moov werden 0, udta wird zu leerem ``free`` (ohne Verschieben)."""

    src = tmp_path / "folge.avif"
    frames = [_photo((32, 32)).rotate(i * 30) for i in range(3)]
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=50)
    raw = src.read_bytes()
    assert b"msf1" in raw[:64] and b"moov" in raw
    udta = _box(b"udta", _box(b"\xa9xyz", b"\0\x0c\x15\xc7+47.1234+019.5678/") + _box(b"\xa9cmt", b"RMCANARY_UDTA"))
    patched = _append_to_moov(raw, udta)
    assert _rgba_frames(src) == _rgba_frames(_write(tmp_path / "kontrolle.avif", patched))
    src.write_bytes(patched)
    _canary(src)

    rep, data = _clean(src, exiftool)

    assert "Erstell- und Änderungszeiten der Bildfolge" in rep.removed
    assert b"+47.1234" not in data  # udta mit Ort: entfernt schon ExifTool, sonst ``heif.scrub_moov``
    meta = exiftool.read(rep.output)
    times = {k: v for k, v in meta.items() if k.endswith(("CreateDate", "ModifyDate")) and not k.startswith("System:")}
    assert times and all(str(v).startswith("0000") for v in times.values()), times
    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))


# --- Paranoid-Modus --------------------------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["cmyk", "grau", "444", "422", "progressiv"])
def test_paranoid_jpeg_variants(tmp_path: Path, exiftool, variant: str) -> None:
    from PIL import Image, ImageChops, ImageStat, JpegImagePlugin

    src = tmp_path / f"{variant}.jpg"
    im = _photo()
    if variant == "cmyk":
        im.convert("CMYK").save(src, quality=92)
    elif variant == "grau":
        im.convert("L").save(src, quality=92)
    elif variant in ("444", "422"):
        im.save(src, quality=92, subsampling={"444": 0, "422": 1}[variant])
    else:
        im.save(src, quality=92, progressive=True)
    _canary(src)
    rep, _ = _clean(src, exiftool, opts=PARANOID)
    assert any("neu kodiert (Paranoid-Modus)" in x for x in rep.removed)
    with Image.open(src) as a, Image.open(rep.output) as b:
        assert a.mode == b.mode and a.size == b.size
        if variant in ("444", "422"):
            assert JpegImagePlugin.get_sampling(a) == JpegImagePlugin.get_sampling(b)
        diff = ImageStat.Stat(ImageChops.difference(a.convert("RGB"), b.convert("RGB"))).mean
        assert max(diff) < 4, diff  # CMYK: keine vertauschten/invertierten Farben


def test_paranoid_gif_local_palettes(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "lokal.gif"
    frames = []
    for i in range(3):
        f = Image.new("P", (12, 12), 0)
        f.putpalette([0, 0, 0, (i * 90) % 256, 255 - i * 60, i * 30, 0, 0, 255])
        f.paste(1, (i, i, i + 5, i + 5))
        f.paste(2, (8, 8, 11, 11))
        frames.append(f)
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=50, loop=0, transparency=0, disposal=3,
                   optimize=False)
    _canary(src)
    rep, _ = _clean(src, exiftool, opts=PARANOID)
    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))


def test_paranoid_webp_animation_alpha(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "anim.webp"
    frames = [Image.new("RGBA", (30, 20), (0, 0, 0, 0)) for _ in range(3)]
    for i, f in enumerate(frames):  # wandernde, halbtransparente Fläche → Einzelbilder unterschiedlich groß
        f.paste((255, i * 80, 0, 200), (i * 5, i * 3, i * 5 + 8, i * 3 + 6))
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=[40, 60, 80], loop=2, lossless=True)
    _canary(src)
    rep, _ = _clean(src, exiftool, opts=PARANOID)
    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))
    with Image.open(rep.output) as im:
        assert im.info.get("loop") == 2 and im.n_frames == 3


@pytest.mark.parametrize("orientation", [5, 7])
def test_paranoid_mirrored_orientation(tmp_path: Path, exiftool, orientation: int) -> None:
    from PIL import Image, ImageChops, ImageOps, ImageStat

    src = tmp_path / f"o{orientation}.jpg"
    _photo().save(src, quality=95)
    _exiftool_write(src, f"-Orientation#={orientation}", "-Artist=RMCANARY")
    rep, _ = _clean(src, exiftool, opts=PARANOID)
    with Image.open(src) as a, Image.open(rep.output) as b:
        want = ImageOps.exif_transpose(a)
        assert b.size == want.size == (48, 64) and b.getexif().get(0x0112) in (None, 1)
        assert max(ImageStat.Stat(ImageChops.difference(want.convert("RGB"), b.convert("RGB"))).mean) < 3


def test_paranoid_avif_alpha(tmp_path: Path, exiftool) -> None:
    from PIL import Image

    src = tmp_path / "alpha.avif"
    im = _photo((40, 30)).convert("RGBA")
    im.putalpha(Image.linear_gradient("L").resize((40, 30)))
    im.save(src, quality=90)
    _canary(src)
    rep, _ = _clean(src, exiftool, opts=PARANOID)
    with Image.open(rep.output) as b:
        assert b.mode == "RGBA" and b.getextrema()[3][0] < 30  # Transparenz bleibt


def test_paranoid_undecodable_original(tmp_path: Path, exiftool) -> None:
    """Pixeldaten kaputt, Aufbau und Prüfsummen intakt: normal → Kopie mit Hinweis (Pixel nicht prüfbar);
    Paranoid → Fehler mit verständlicher Meldung."""
    src = tmp_path / "kaputte_pixel.png"
    _photo().save(src)
    raw = src.read_bytes()
    chunks, _ = pngchunks.scan(raw)
    _t, s, e = next(c for c in chunks if c[0] == b"IDAT")
    body = bytearray(raw[s + 8:e - 4])
    body[len(body) // 2:len(body) // 2 + 40] = b"\xff" * 40
    src.write_bytes(raw[:s] + _chunk(b"IDAT", bytes(body)) + raw[e:])
    _canary(src)
    rep, _ = _clean(src, exiftool, HINTS)
    assert any("nicht vollständig dekodieren" in w for w in rep.warnings), rep.warnings
    rep, _ = _clean(src, exiftool, ERROR, PARANOID)
    assert "nicht vollständig dekodieren" in rep.error, rep.error


def test_scrub_moov_in_place() -> None:
    """Netz unter ExifTool: ``udta``/``meta`` im moov werden zu leerem ``free``, Zeiten 0 – Länge bleibt gleich."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "AVIF", save_all=True, append_images=[Image.new("RGB", (16, 16), "red")])
    raw = _append_to_moov(buf.getvalue(), _box(b"udta", _box(b"\xa9cmt", b"RMCANARY_UDTA")))
    out, notes = heif.scrub_moov(raw)
    assert len(out) == len(raw) and b"RMCANARY" not in out and b"udta" not in out
    assert notes == ["Erstell- und Änderungszeiten der Bildfolge", "Benutzerdaten der Bildfolge (udta)"]
    assert heif.scrub_moov(out) == (out, [])
