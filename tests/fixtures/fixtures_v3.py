"""Testdateien für die Spezial-Analysen (V3). Nur ausgedachte Daten (Canary-Werte), nie echte Dateien oder Namen."""

from __future__ import annotations

import base64
import io
import json
import struct
from pathlib import Path

from conftest import make_png
from make_fixtures import _exiftool_write

from remmeta.core import tools

CANARY_PATH = r"C:\Users\Max Mustermann\Bilder\RMCANARY_entwurf.svg"


def _pil_jpeg(size=(96, 64), quality=75, pattern="gradient", **kw) -> bytes:
    from PIL import Image

    w, h = size
    im = Image.new("RGB", size)
    px = im.load()
    for y in range(h):
        for x in range(w):
            if pattern == "gradient":
                px[x, y] = (int(255 * x / w), int(255 * y / h), 90)
            elif pattern == "stripes":
                px[x, y] = (255, 255, 255) if (x // 6) % 2 else (0, 0, 0)
            else:  # Kreis in der Mitte
                px[x, y] = (230, 30, 30) if (x - w / 2) ** 2 + (y - h / 2) ** 2 < (h / 3) ** 2 else (20, 20, 160)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, **kw)
    return buf.getvalue()


def jpeg_ijg(path: Path, quality: int = 75, make: str | None = None) -> Path:
    path.write_bytes(_pil_jpeg(quality=quality))
    if make:
        _exiftool_write(path, f"-Make={make}", "-Model=RMCANARY_Kamera")
    return path


def jpeg_with_thumbnail(path: Path, matching: bool) -> Path:
    """Bild mit EXIF-Vorschaubild, das passt (verkleinertes Bild) oder etwas ganz anderes zeigt."""
    path.write_bytes(_pil_jpeg(size=(320, 240), quality=90))
    thumb = path.with_name("_t.jpg")
    if matching:
        from PIL import Image

        with Image.open(path) as im:
            im.resize((160, 120)).save(thumb, quality=85)
    else:
        thumb.write_bytes(_pil_jpeg(size=(160, 90), quality=85, pattern="stripes"))
    _exiftool_write(path, f"-ThumbnailImage<={thumb}")
    thumb.unlink()
    return path


def jpeg_with_mpf(path: Path) -> Path:
    """JPEG mit MPF-Verzeichnis und angehängtem zweitem Bild (Disparität), wie bei Mehrbild-Kameras."""
    main = _pil_jpeg(size=(96, 64))
    second = _pil_jpeg(size=(48, 32), pattern="circle")
    entries_off = 8 + 2 + 3 * 12 + 4  # nach Kopf, Anzahl, 3 Einträgen, nächstem IFD
    ifd = struct.pack("<H", 3)
    ifd += struct.pack("<HHI4s", 0xB000, 7, 4, b"0100")
    ifd += struct.pack("<HHII", 0xB001, 4, 1, 2)
    ifd += struct.pack("<HHII", 0xB002, 7, 32, entries_off)
    ifd += struct.pack("<I", 0)
    tiff_len = 8 + len(ifd) + 32
    app2_len = 2 + 4 + tiff_len
    new_main_len = len(main) + 2 + app2_len
    tiff_pos = 2 + 4 + 4  # SOI, Marker+Länge, "MPF\0"
    entries = struct.pack("<IIIHH", 0x20030000, new_main_len, 0, 0, 0)
    entries += struct.pack("<IIIHH", 0x00020002, len(second), new_main_len - tiff_pos, 0, 0)
    tiff = b"II*\x00" + struct.pack("<I", 8) + ifd + entries
    app2 = b"\xff\xe2" + struct.pack(">H", app2_len) + b"MPF\x00" + tiff
    path.write_bytes(main[:2] + app2 + main[2:] + second)
    return path


def _mini_mp4() -> bytes:
    ftyp = b"ftypisom" + struct.pack(">I", 0x200) + b"isomiso2mp41"
    mdat = b"mdat" + b"RMCANARY_motion" * 4
    return struct.pack(">I", 8 + len(ftyp) - 4) + ftyp + struct.pack(">I", 4 + len(mdat)) + mdat


def jpeg_motion_photo(path: Path) -> Path:
    """Bewegungsfoto nach Google-Container-Art: Video am Dateiende, Länge im XMP."""
    video = _mini_mp4()
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           '<rdf:Description xmlns:Container="http://ns.google.com/photos/1.0/container/" '
           'xmlns:Item="http://ns.google.com/photos/1.0/container/item/" xmlns:GCamera="http://ns.google.com/photos/1.0/camera/" '
           'GCamera:MotionPhoto="1"><Container:Directory><rdf:Seq>'
           '<rdf:li rdf:parseType="Resource"><Container:Item Item:Semantic="Primary" Item:Mime="image/jpeg"/></rdf:li>'
           f'<rdf:li rdf:parseType="Resource"><Container:Item Item:Semantic="MotionPhoto" Item:Mime="video/mp4" '
           f'Item:Length="{len(video)}"/></rdf:li>'
           '</rdf:Seq></Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>').encode()
    payload = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
    app1 = b"\xff\xe1" + struct.pack(">H", 2 + len(payload)) + payload
    main = _pil_jpeg()
    path.write_bytes(main[:2] + app1 + main[2:] + video)
    return path


A1111 = ("RMCANARY Katze auf dem Sofa, Max Mustermann\nNegative prompt: unscharf, RMCANARY_NEG\n"
         'Steps: 28, Sampler: DPM++ 2M, CFG scale: 7, Seed: 123456789, Size: 512x512, Model hash: abcd1234, '
         'Model: RMCANARY_modell_v1, Lora hashes: "a: 1, b: 2", Version: v1.10.1')
COMFY = {"3": {"class_type": "KSampler", "inputs": {"seed": 4242, "steps": 20, "sampler_name": "euler",
                                                    "model": ["4", 0]}},
         "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "RMCANARY_sdxl.safetensors"}},
         "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "RMCANARY_COMFY Hund im Park", "clip": ["4", 1]}},
         "9": {"class_type": "LoadImage", "inputs": {"image": "RMCANARY_urlaub_2024.jpg"}}}


def png_a1111(path: Path) -> Path:
    return make_png(path, {"parameters": A1111})


def png_comfy(path: Path) -> Path:
    return make_png(path, {"prompt": json.dumps(COMFY), "workflow": json.dumps({"nodes": []})})


def jpeg_ai_xmp(path: Path) -> Path:
    path.write_bytes(_pil_jpeg())
    _exiftool_write(path, "-XMP-iptcExt:DigitalSourceType=http://cv.iptc.org/newscodes/digitalsourcetype/"
                          "trainedAlgorithmicMedia", "-Software=Adobe Firefly")
    return path


def jpeg_gps(path: Path) -> Path:
    path.write_bytes(_pil_jpeg())
    _exiftool_write(path, "-GPSLatitude=47.1234", "-GPSLatitudeRef=N", "-GPSLongitude=19.5678", "-GPSLongitudeRef=E",
                    "-GPSAltitude=520", "-GPSAltitudeRef=0", "-GPSImgDirection=135", "-GPSImgDirectionRef=T",
                    "-GPSSpeed=50", "-GPSSpeedRef=K", "-GPSDateStamp=2024:05:06", "-GPSTimeStamp=05:08:09",
                    "-GPSHPositioningError=4.5", "-DateTimeOriginal=2024:05:06 07:08:09",
                    "-ModifyDate=2024:05:20 10:00:00")
    return path


def _ffmpeg(*args: str) -> None:
    proc = tools.run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", *args], timeout=120)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


def mov_apple(path: Path) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "testsrc=d=0.3:s=64x48", "-c:v", "mpeg4", str(path))
    _exiftool_write(path, "-Keys:ContentIdentifier=RMCANARY-LIVE-1234", "-Keys:CreationDate=2024:05:06 09:08:09+02:00",
                    "-Keys:Make=Apple", "-Keys:Model=iPhone 15")
    return path


def mkv_attachment(path: Path) -> Path:
    note = path.with_name("notiz.txt")
    note.write_text("Kontakt: RMCANARY_ANHANG max.mustermann@example.com\n", encoding="utf-8")
    _ffmpeg("-f", "lavfi", "-i", "testsrc=d=0.3:s=64x48", "-c:v", "mpeg4", "-attach", str(note),
            "-metadata:s:t", "mimetype=text/plain", "-metadata:s:t", f"filename={note}", str(path))  # wie unter Windows
    note.unlink()
    return path


def svg_traces(path: Path) -> Path:
    png = base64.b64encode(make_png(path.with_name("_e.png"), {"Author": "RMCANARY_SVG_EMBED"}).read_bytes()).decode()
    path.with_name("_e.png").unlink()
    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- RMCANARY Kommentar: Entwurf fuer Max -->
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"
     xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:cc="http://creativecommons.org/ns#"
     xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
     width="100" height="100" inkscape:version="1.3.2 (091e20e, 2023-11-25)" sodipodi:docname="RMCANARY_entwurf.svg"
     inkscape:export-filename="{CANARY_PATH}" onload="alert(1)">
  <metadata><rdf:RDF><cc:Work><dc:creator><cc:Agent><dc:title>RMCANARY_CREATOR</dc:title></cc:Agent></dc:creator>
  </cc:Work></rdf:RDF></metadata>
  <title>RMCANARY Titel</title>
  <image xlink:href="https://example.com/RMCANARY_track.png" width="1" height="1"/>
  <image href="data:image/png;base64,{png}" width="10" height="10"/>
  <script>console.log("x")</script>
</svg>"""
    path.write_text(svg, encoding="utf-8")
    return path


# --- Audio -----------------------------------------------------------------------------------------------------

def _frame(fid: str, data: bytes) -> bytes:
    return fid.encode() + struct.pack(">IH", len(data), 0) + data


def id3v23(frames: list[bytes]) -> bytes:
    body = b"".join(frames)
    n = len(body)
    size = bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])
    return b"ID3\x03\x00\x00" + size + body


GEOB_TEXT = b"Geheim: RMCANARY_GEOB max.mustermann@example.com\n"


def mp3_id3(path: Path, *, v1: bool = True, junk: bytes = b"") -> Path:
    # Stille (128 kbit/s, 44,1 kHz, mono), von Hand gebaut: Das ffmpeg für macOS hat keinen MP3-Encoder.
    head, count = b"\xff\xfb\x90\xc4", 20
    info = b"Info" + struct.pack(">III", 3, count, 417 * (count + 1)) + b"LAME3.100"
    audio = (head + bytes(17) + info).ljust(417, b"\0") + head.ljust(417, b"\0") * count
    frames = [
        _frame("TIT2", b"\x00RMCANARY Titel"),
        _frame("COMM", b"\x00deu\x00RMCANARY_KOMMENTAR"),
        _frame("TOWN", b"\x00RMCANARY_BESITZER Max Mustermann"),
        _frame("POPM", b"max.mustermann@example.com\x00\xc4\x00\x00\x00\x05"),
        _frame("PRIV", b"www.amazon.com\x00RMCANARY_KUNDE_42"),
        _frame("TXXX", b"\x00Quelle\x00RMCANARY_TXXX"),
        _frame("GEOB", b"\x00text/plain\x00geheim.txt\x00Notiz\x00" + GEOB_TEXT),
    ]
    tag_v1 = b""
    if v1:
        tag_v1 = (b"TAG" + b"RMCANARY v1 Titel".ljust(30, b"\0") + b"RM Interpret".ljust(30, b"\0") +
                  b"RM Album".ljust(30, b"\0") + b"2024" + b"RMCANARY_V1KOMM".ljust(28, b"\0") + b"\x00\x03" + b"\x0c")
    path.write_bytes(id3v23(frames) + audio + junk + tag_v1)
    return path


def flac(path: Path) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "sine=d=0.3", "-c:a", "flac", str(path))
    return path


def _vlq(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def midi(path: Path) -> Path:
    ev = b""
    for mtype, text in ((0x02, "RMCANARY_COPYRIGHT Max Mustermann"), (0x03, "Klavier links"),
                        (0x01, "RMCANARY_TEXT erstellt mit Sequenzer"), (0x05, "La la RMCANARY")):
        raw = text.encode()
        ev += b"\x00\xff" + bytes([mtype]) + _vlq(len(raw)) + raw
    ev += b"\x00\xf0" + _vlq(5) + b"\x41\x10\x42\x12\xf7"  # SysEx von Roland
    ev += b"\x00\x90\x3c\x40" + b"\x60\x3e\x40" + b"\x60\x80\x3c\x00"  # Noten (mit Laufstatus)
    ev += b"\x00\xff\x2f\x00"
    data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(ev)) + ev
    path.write_bytes(data)
    return path


def m4a_itunes(path: Path) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "sine=d=0.3", "-c:a", "aac", str(path))
    _exiftool_write(path, "-AppleStoreAccount=max.mustermann@example.com", "-ItemList:Owner=RMCANARY Max Mustermann",
                    "-PurchaseDate=2024:01:02 03:04:05")
    return path


def bwf(path: Path) -> Path:
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    data = b"\0\0" * 800
    bext = (b"RMCANARY Beschreibung".ljust(256, b"\0") + b"RMCANARY Recorder".ljust(32, b"\0") +
            b"DEZOOM1234567890RMSERIAL".ljust(32, b"\0") + b"2024-05-06" + b"07:08:09" + struct.pack("<Q", 0) +
            struct.pack("<H", 1) + b"\0" * 64 + b"\0" * 190 + b"A=PCM,F=8000,W=16,M=mono,T=RMCANARY_Zoom\r\n")
    if len(bext) % 2:
        bext += b"\0"
    chunks = (b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"bext" + struct.pack("<I", len(bext)) + bext +
              b"data" + struct.pack("<I", len(data)) + data)
    path.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)
    return path


__all__ = [n for n in dir() if not n.startswith("_") and n not in ("io", "json", "struct", "subprocess", "base64",
                                                                    "Path", "tools", "make_png")]
