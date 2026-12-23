"""Fehlertest 22.12.2026: falsche Endungen und Markierungen an ungewöhnlichen Stellen (docs/PLAN.md, Abschnitt 34)."""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import fixtures_m3a
import pytest
from PIL import Image, ImageCms

from remmeta import cli
from remmeta.core.pipeline import CLEAN, ERROR, HINTS, UNSUPPORTED, CleanOptions, clean_file

MARK = b"KANARIE_Erika_Mustermann"


def _save(fmt: str, **kw) -> bytes:
    out = io.BytesIO()
    Image.linear_gradient("L").resize((64, 48)).convert("RGB").save(out, fmt, **kw)
    return out.getvalue()


def _seg(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _srgb(tag: bytes = b"", value: bytes = b"") -> bytes:
    """sRGB-Profil von LittleCMS, auf Wunsch mit ersetztem Tag."""
    data = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    if not tag:
        return data
    count = struct.unpack_from(">I", data, 128)[0]
    entries = [struct.unpack_from(">4sII", data, 132 + 12 * i) for i in range(count)]
    parts = [(t, value if t == tag else data[o:o + n]) for t, o, n in entries]
    table, body, base = b"", b"", 132 + 12 * count
    for t, d in parts:
        d += b"\0" * (-len(d) % 4)
        table += struct.pack(">4sII", t, base + len(body), len(d))
        body += d
    out = bytearray(data[:128] + struct.pack(">I", count) + table + body)
    out[0:4] = struct.pack(">I", len(out))
    return bytes(out)


def _mluc(text: str) -> bytes:
    raw = text.encode("utf-16-be")
    return b"mluc\0\0\0\0" + struct.pack(">II", 1, 12) + b"enUS" + struct.pack(">II", len(raw), 28) + raw


def _clean(path: Path, data: bytes) -> bytes:
    path.write_bytes(data)
    rep = clean_file(path)
    assert rep.ok, (rep.status, rep.error)
    assert path.read_bytes() == data
    return Path(rep.output).read_bytes()


@pytest.mark.parametrize("fmt, name", [("JPEG", "a.jfif"), ("JPEG", "a.png"), ("WEBP", "a.jpg"), ("PNG", "a"),
                                       ("GIF", "a.dat")])
def test_wrong_extension_is_cleaned(tmp_path, fmt, name):
    path = tmp_path / name
    path.write_bytes(_save(fmt))
    rep = clean_file(path)
    assert rep.status == CLEAN, rep.error
    assert Image.open(rep.output).format == fmt


def test_raw_with_jpeg_header_stays_unsupported(tmp_path):
    path = tmp_path / "a.cr2"
    path.write_bytes(_save("JPEG"))
    assert clean_file(path).status == UNSUPPORTED


@pytest.mark.parametrize("marker, payload", [(0x02, MARK), (0xF7, MARK), (0xDE, MARK),
                                             (0xEE, b"Adobe\0\x64\0\0\0\0\1" + MARK)])
def test_jpeg_odd_segments(tmp_path, marker, payload):
    data = _save("JPEG")
    assert MARK not in _clean(tmp_path / "a.jpg", data[:2] + _seg(marker, payload) + data[2:])


def test_icc_text_is_neutralised_and_common_profile_kept(tmp_path):
    text = MARK.decode()
    for tag in (b"desc", b"cprt"):
        out = _clean(tmp_path / f"{tag.decode()}.jpg", _save("JPEG", icc_profile=_srgb(tag, _mluc(text))))
        assert text.encode("utf-16-be") not in out
        kept = Image.open(io.BytesIO(out)).info["icc_profile"]
        ImageCms.ImageCmsProfile(io.BytesIO(kept))  # bleibt ein lesbares Profil
    gap = bytearray(_srgb()) + MARK
    gap[0:4] = struct.pack(">I", len(gap))
    assert MARK not in _clean(tmp_path / "luecke.jpg", _save("JPEG", icc_profile=bytes(gap)))


def test_png_profile_name_and_data_after_image(tmp_path):
    data = _save("PNG")
    named = data[:33] + _chunk(b"iCCP", MARK + b"\0\0" + zlib.compress(_srgb())) + data[33:]
    assert MARK not in _clean(tmp_path / "name.png", named)
    at = data.find(b"IDAT") - 4
    size = struct.unpack_from(">I", data, at)[0]
    rest = data[:at] + _chunk(b"IDAT", data[at + 8:at + 8 + size] + MARK) + data[at + 12 + size:]
    assert MARK not in _clean(tmp_path / "rest.png", rest)


def test_png_profile_is_unpacked_with_a_limit(tmp_path, monkeypatch):
    data, path = _save("PNG"), tmp_path / "a.png"
    path.write_bytes(data[:33] + _chunk(b"iCCP", b"p\0\0" + zlib.compress(_srgb())) + data[33:])
    monkeypatch.setattr("remmeta.handlers.icc.MAX_PROFILE", 100)
    rep = clean_file(path)
    assert rep.status == ERROR and "zu groß" in rep.error and rep.output is None


def test_gif_control_blocks(tmp_path):
    data = _save("GIF")
    at = 13 + 3 * 2 ** ((data[10] & 7) + 1)
    sub = bytes([len(MARK)]) + MARK + b"\0"
    for i, block in enumerate((b"\x21\xff\x0bNETSCAPE2.0\x03\x01\0\0" + sub, b"\x21\xf9\x04\0\0\0\0" + sub)):
        assert MARK not in _clean(tmp_path / f"{i}.gif", b"GIF89a" + data[6:at] + block + data[at:])


def test_wav_fmt_with_extra_bytes(tmp_path):
    src = tmp_path / "basis.wav"
    fixtures_m3a.wav(src)
    d = src.read_bytes()
    at = d.find(b"fmt ")
    size = struct.unpack_from("<I", d, at + 4)[0]
    riff = struct.unpack_from("<I", d, 4)[0]
    data = (d[:4] + struct.pack("<I", riff + len(MARK)) + d[8:at + 4] + struct.pack("<I", size + len(MARK))
            + d[at + 8:at + 8 + size] + MARK + d[at + 8 + size:])
    assert MARK not in _clean(tmp_path / "a.wav", data)


def test_rename_drops_telling_extension(tmp_path):
    path = tmp_path / "Foto.Erika Muster"
    path.write_bytes(_save("JPEG"))
    rep = clean_file(path, CleanOptions(rename=True))
    assert rep.ok and "Erika" not in Path(rep.output).name


def test_unwritable_report_is_an_error_not_a_traceback(tmp_path, capsys):
    path = tmp_path / "a.jpg"
    path.write_bytes(_save("JPEG"))
    assert cli.main(["clean", str(path), "--report", str(tmp_path / "fehlt" / "r.json")]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_unreadable_copy_is_never_clean(tmp_path: Path, exiftool, monkeypatch) -> None:
    """ExifTool konnte schon das Original nicht lesen: Früher hieß die Kopie trotzdem „sauber“."""
    from remmeta.core import pipeline

    src = tmp_path / "a.png"
    Image.new("RGB", (4, 4)).save(src)
    monkeypatch.setattr(pipeline, "_read", lambda et, path, kind: {"ExifTool:Error": "File format error"})
    rep = pipeline.clean_file(src, et=exiftool)
    assert rep.status == HINTS and "Nachkontrolle" in rep.warnings[0]


def test_png_with_broken_pixels_says_so(tmp_path: Path, exiftool) -> None:
    """Falsche Prüfsumme der Bilddaten: Das Bild öffnet sich, ihr Ende (und was dahinter steht) ist aber unklar."""
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    pixels = zlib.compress(b"\0" * (1 + 8 * 3) * 8)[:-4] + b"\1\2\3\4" + b"RMCANARY"
    src = tmp_path / "a.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)) +
                    chunk(b"IDAT", pixels) + chunk(b"IEND", b""))
    rep = clean_file(src, et=exiftool)
    assert rep.status == HINTS and any("Bilddaten sind beschädigt" in w for w in rep.warnings), rep.warnings
