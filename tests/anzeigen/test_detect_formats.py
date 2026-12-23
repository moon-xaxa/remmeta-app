"""Typerkennung, Struktur-Parser, Dateinamen-Deutung, AppleDouble-Parser, pHash."""

import plistlib
import struct
import zipfile

import pytest

import make_fixtures as fx
from conftest import make_png
from remmeta.core.detect import detect, detect_bytes
from remmeta.inspect import formats
from remmeta.inspect.universal.appledouble import describe_xattr, parse_appledouble
from remmeta.inspect.universal.filename import interpret
from remmeta.inspect.universal.hashes import image_phash
from remmeta.inspect.universal.signatures import scan_embedded


@pytest.mark.parametrize("head,kind", [
    (b"\xff\xd8\xff\xe0\x00\x10JFIF", "jpeg"),
    (b"GIF89a" + b"\x00" * 10, "gif"),
    (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"),
    (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
    (b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic", "heic"),
    (b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf", "avif"),
    (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ", "mov"),
    (b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41", "mp4"),
    (b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A mp42", "m4a"),
    (b"\x00\x00\x00\x18ftypcrx \x00\x00\x00\x01crx isom", "cr3"),
    (b"%PDF-1.7\n", "pdf"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 8, "ole"),
    (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm", "webm"),
    (b"ID3\x04\x00\x00", "mp3"),
    (b"fLaC\x00", "flac"),
    (b"OggS\x00\x02", "ogg"),
    (b"7z\xbc\xaf\x27\x1c\x00\x04", "7z"),
    (b"Rar!\x1a\x07\x01\x00", "rar"),
    (b"\x7fELF\x02\x01", "elf"),
    (b"\xcf\xfa\xed\xfe\x07\x00", "macho"),
    (b"\xca\xfe\xba\xbe\x00\x00\x00\x34", "java_class"),
    (b"bplist00\xd1", "plist"),
    (b"SQLite format 3\x00", "sqlite"),
    (b"\x00\x00\x00\x01Bud1\x00", "ds_store"),
    (b"\x00\x05\x16\x07\x00\x02\x00\x00", "appledouble"),
    (bytes.fromhex("4c0000000114020000000000c000000000000046"), "lnk"),
    (b"wOF2\x00\x01", "woff2"),
    (b"8BPS\x00\x01", "psd"),
])
def test_detect_bytes(head, kind):
    assert detect_bytes(head).kind == kind


def test_detect_tiff_vs_raw():
    assert detect_bytes(b"II*\x00\x08\x00\x00\x00").kind == "tiff"
    assert detect_bytes(b"II*\x00\x08\x00\x00\x00", ext="nef").kind == "raw"
    assert detect_bytes(b"II*\x00\x10\x00\x00\x00CR\x02\x00").kind == "raw"


def _zip(path, files: dict[str, bytes], first: str | None = None):
    with zipfile.ZipFile(path, "w") as zf:
        if first:
            zf.writestr(zipfile.ZipInfo(first), files.pop(first))
        for n, d in files.items():
            zf.writestr(n, d)
    return path


@pytest.mark.parametrize("files,first,kind", [
    ({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w/>"}, None, "docx"),
    ({"[Content_Types].xml": b"<Types>macroEnabled</Types>", "word/document.xml": b"<w/>"}, None, "docm"),
    ({"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<x/>"}, None, "xlsx"),
    ({"[Content_Types].xml": b"<Types/>", "ppt/presentation.xml": b"<p/>"}, None, "pptx"),
    ({"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<c/>"}, "mimetype", "odt"),
    ({"mimetype": b"application/epub+zip", "META-INF/container.xml": b"<c/>"}, "mimetype", "epub"),
    ({"AndroidManifest.xml": b"\x03\x00", "classes.dex": b"dex"}, None, "apk"),
    ({"Index/Document.iwa": b"", "Metadata/Properties.plist": b""}, None, "iwork"),
    ({"readme.txt": b"hallo"}, None, "zip"),
])
def test_detect_zip_subtypes(tmp_path, files, first, kind):
    assert detect(_zip(tmp_path / "x.bin", dict(files), first)).kind == kind


@pytest.mark.parametrize("text,ext,kind", [
    (b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', "svg", "svg"),
    (b'<?xml version="1.0"?><!DOCTYPE plist><plist/>', "plist", "plist"),
    (b"<!DOCTYPE html><html></html>", "html", "html"),
    (b'{"a": 1}', "json", "json"),
    (b"Return-Path: <a@example.com>\nFrom: a\n", "eml", "email"),
    (b"Hallo \xc3\xa4\xc3\xb6\xc3\xbc Welt\n", "txt", "text"),
    (b"Gr\xfc\xdfe aus cp1252\n", "txt", "text"),
    (b"-----BEGIN CERTIFICATE-----\nMII", "pem", "pem"),
])
def test_detect_text(tmp_path, text, ext, kind):
    p = tmp_path / f"x.{ext}"
    p.write_bytes(text)
    assert detect(p).kind == kind


def test_jpeg_end_and_appended(tmp_path):
    p = fx.make_jpeg(tmp_path / "a.jpg", appended_zip=True)
    data = p.read_bytes()
    parsed = formats.parse_jpeg(data, 0, len(data))
    assert parsed.end is not None and parsed.end < len(data)
    assert data[parsed.end:parsed.end + 4] == b"PK\x03\x04"
    found, _ = scan_embedded(data, len(data), "jpeg", parsed.end, len(data))
    assert [k for _, _, k, _ in found] == ["jpeg", "zip"]


def test_png_texts(tmp_path):
    p = make_png(tmp_path / "t.png", {"Author": "RMCANARY_A"})
    data = p.read_bytes()
    parsed = formats.parse_png(data, 0, len(data))
    assert parsed.end == len(data)
    assert ("PNG-Text „Author“", "RMCANARY_A") in parsed.texts


def test_gif_comment():
    gif = (b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0) + b"\x21\xfe\x0bRMCANARY_GC\x00" +
           b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00" + b"\x3b")
    parsed = formats.parse_gif(gif, 0, len(gif))
    assert parsed.end == len(gif)
    assert ("GIF-Kommentar", "RMCANARY_GC") in parsed.texts


@pytest.mark.parametrize("name,source,date", [
    ("PXL_20240506_070809123.jpg", "Google-Pixel-Kamera", "2024-05-06 07:08:09 UTC"),
    ("IMG_20240506_070809.jpg", "Android-Kamera", "2024-05-06 07:08:09"),
    ("IMG-20240506-WA0003.jpg", "WhatsApp (Android)", "2024-05-06"),
    ("WhatsApp Image 2024-05-06 at 07.08.09.jpeg", "WhatsApp (iPhone/Desktop)", "2024-05-06 07:08:09"),
    ("signal-2024-05-06-070809.jpg", "Signal", "2024-05-06 07:08:09"),
    ("photo_2024-05-06_07-08-09.jpg", "Telegram (Desktop)", "2024-05-06 07:08:09"),
    ("Screenshot_20240506-070809_Chrome.jpg", "Android-Bildschirmfoto", "2024-05-06 07:08:09"),
    ("Screenshot 2024-05-06 at 07.08.09.png", "macOS-Bildschirmfoto", "2024-05-06 07:08:09"),
    ("Bildschirmfoto 2024-05-06 um 07.08.09.png", "macOS-Bildschirmfoto (deutsch)", "2024-05-06 07:08:09"),
    ("FB_IMG_1715000000000.jpg", "Facebook", "2024-05-06 12:53:20 UTC"),
    ("DJI_20240506070809_0001.JPG", "DJI-Drohne/Kamera", "2024-05-06 07:08:09"),
    ("GOPR1234.MP4", "GoPro-Kamera", None),
    ("IMG_1234.HEIC", "iPhone/iPad oder Canon-Kamera", None),
    ("image.png", "Möglicherweise Discord/Zwischenablage", None),
])
def test_filename_hints(name, source, date):
    hints = interpret(name)
    assert hints and hints[-1].source == source
    assert hints[-1].date == date


def test_filename_copy_and_unknown():
    hints = interpret("IMG_20240506_070809 (2).jpg")
    assert hints[0].source == "Kopie" and hints[1].source == "Android-Kamera"
    assert interpret("urlaub-bild.jpg") == []


def test_appledouble_roundtrip():
    where = plistlib.dumps(["https://example.com/a"], fmt=plistlib.FMT_BINARY)
    data = fx.appledouble_bytes({"com.apple.metadata:kMDItemWhereFroms": where, "com.apple.quarantine": b"0081;0;X;"})
    info = parse_appledouble(data)
    assert set(info["xattrs"]) == {"com.apple.metadata:kMDItemWhereFroms", "com.apple.quarantine"}
    value, _, sensitive = describe_xattr("com.apple.metadata:kMDItemWhereFroms",
                                         info["xattrs"]["com.apple.metadata:kMDItemWhereFroms"])
    assert value == "https://example.com/a" and sensitive


def test_phash_similar_and_different(tmp_path):
    from PIL import Image, ImageDraw

    def picture(path, size, invert=False):
        im = Image.new("L", (200, 200), 255 if invert else 0)
        d = ImageDraw.Draw(im)
        d.rectangle((20, 20, 120, 90), fill=0 if invert else 255)
        d.ellipse((100, 100, 180, 190), fill=128)
        im.resize(size).save(path)
        return path

    a = image_phash(picture(tmp_path / "a.png", (200, 200)))
    b = image_phash(picture(tmp_path / "b.jpg", (90, 90)))
    c = image_phash(picture(tmp_path / "c.png", (200, 200), invert=True))
    dist = lambda x, y: bin(int(x, 16) ^ int(y, 16)).count("1")  # noqa: E731
    assert dist(a, b) <= 6
    assert dist(a, c) >= 20
