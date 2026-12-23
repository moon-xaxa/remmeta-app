"""Erzeugt Testdateien mit Canary-Werten (nur ausgedachte Daten, nie echte Dateien oder Namen).

Auch direkt aufrufbar: ``python tests/fixtures/make_fixtures.py ZIELORDNER`` legt alle Fixtures dort an.
"""

from __future__ import annotations

import io
import plistlib
import struct
import sys
import zipfile
from pathlib import Path

from remmeta.core import tools

CANARY_PATH = r"C:\Users\Max Mustermann\Dokumente\RMCANARY_geheim.docx"
CANARY_MAIL = "max.mustermann@example.com"
CANARY_URL = "https://example.com/RMCANARY_download/bild.jpg"


def _exiftool_write(path: Path, *args: str) -> None:
    proc = tools.run("exiftool", ["-q", "-overwrite_original", "-charset", "filename=utf8", *args, path])
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


def make_jpeg(path: Path, *, thumbnail: bool = True, appended_zip: bool = True) -> Path:
    from PIL import Image

    Image.new("RGB", (96, 64), (180, 40, 40)).save(path, quality=90)
    args = ["-Artist=RMCANARY_ARTIST Max Mustermann", "-SerialNumber=RMCANARY_SERIAL123",
            "-XMP-dc:Creator=RMCANARY_XMP", "-Comment=RMCANARY_COMMENT", "-Software=RMCANARY_Software 1.0",
            "-GPSLatitude=47.1234", "-GPSLatitudeRef=N", "-GPSLongitude=19.5678", "-GPSLongitudeRef=E",
            "-DateTimeOriginal=2024:05:06 07:08:09", "-Make=RMCANARY_Make", "-Model=RMCANARY_Model"]
    if thumbnail:
        thumb = path.with_name("_thumb.jpg")
        Image.new("RGB", (24, 16), (40, 180, 40)).save(thumb, quality=80)
        args.append(f"-ThumbnailImage<={thumb}")
    _exiftool_write(path, *args)
    if thumbnail:
        thumb.unlink()
    if appended_zip:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("versteckt/notiz.txt", f"Pfad: {CANARY_PATH}\nKontakt: {CANARY_MAIL}\n")
        with open(path, "ab") as fh:
            fh.write(buf.getvalue())
    return path


def make_wav(path: Path) -> Path:
    """WAV mit LIST/INFO-Chunks (Künstler, Kommentar, Software)."""
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    data = b"\x00\x00" * 800
    info = b""
    for cid, text in ((b"IART", "RMCANARY_ARTIST"), (b"ICMT", "RMCANARY_KOMMENTAR"), (b"ISFT", "RMCANARY_Recorder")):
        raw = text.encode() + b"\x00"
        if len(raw) % 2:
            raw += b"\x00"
        info += cid + struct.pack("<I", len(raw)) + raw
    lst = b"LIST" + struct.pack("<I", 4 + len(info)) + b"INFO" + info
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + lst + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


def make_mov(path: Path) -> Path:
    """Kurzes Video (nur native Encoder des LGPL-ffmpeg) mit Künstler und Standort."""
    proc = tools.run("ffmpeg", [
        "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "mpeg4", "-c:a", "aac",
        "-metadata", "artist=RMCANARY_ARTIST", "-metadata", "location=+47.1234+019.5678/",
        "-metadata", "comment=RMCANARY_COMMENT", "-y", path])
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return path


def make_mkv(path: Path) -> Path:
    """Matroska mit Titel und einem Anhang (wie eingebettete Schriften)."""
    att = path.with_name("_anhang.txt")
    att.write_text("RMCANARY_ANHANG", encoding="utf-8")
    proc = tools.run("ffmpeg", [
        "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5:duration=1",
        "-c:v", "mpeg4", "-metadata", "title=RMCANARY_TITEL", "-attach", att,
        "-metadata:s:t", "mimetype=text/plain", "-y", path])
    att.unlink()
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return path


def make_zip(path: Path, jpeg: Path | None = None) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("dokumente/brief.txt", f"Gespeichert unter {CANARY_PATH}")
        zf.writestr("__MACOSX/dokumente/._brief.txt", b"\x00\x05\x16\x07")
        if jpeg is not None:
            zf.write(jpeg, "fotos/IMG_20240506_070809.jpg")
    return path


def appledouble_bytes(xattrs: dict[str, bytes]) -> bytes:
    """Baut eine AppleDouble-Datei (._name) mit erweiterten Attributen, wie macOS sie auf exFAT/ZIP anlegt."""
    names = [n.encode() + b"\x00" for n in xattrs]
    entries_size = 0
    for n in names:
        entries_size = (entries_size + 11 + len(n) + 3) & ~3
    finfo_off = 26 + 12 * 2
    attr_hdr = finfo_off + 32 + 2
    data_start = attr_hdr + 36 + entries_size
    values = list(xattrs.values())
    entries = b""
    offs = []
    pos = data_start
    for v in values:
        offs.append(pos)
        pos += len(v)
    for n, v, off in zip(names, values, offs):
        e = struct.pack(">IIHB", off, len(v), 0, len(n)) + n
        e += b"\x00" * (((len(e) + 3) & ~3) - len(e))
        entries += e
    total = pos
    attr = b"ATTR" + struct.pack(">IIII", 0, total, data_start, total - data_start) + b"\x00" * 12 + \
        struct.pack(">HH", 0, len(values))
    finfo_len = total - finfo_off
    header = struct.pack(">II", 0x00051607, 0x00020000) + b"\x00" * 16 + struct.pack(">H", 2)
    header += struct.pack(">III", 9, finfo_off, finfo_len) + struct.pack(">III", 2, total, 0)
    return header + b"\x00" * 32 + b"\x00\x00" + attr + entries + b"".join(values)


def make_appledouble(path: Path) -> Path:
    where = plistlib.dumps([CANARY_URL, "https://example.com/RMCANARY_seite"], fmt=plistlib.FMT_BINARY)
    quarantine = b"0083;66389a00;RMCANARY_Safari;12345678-1234-1234-1234-123456789ABC"
    path.write_bytes(appledouble_bytes({"com.apple.metadata:kMDItemWhereFroms": where,
                                        "com.apple.quarantine": quarantine}))
    return path


def add_zone_identifier(path: Path) -> bool:
    """Download-Markierung wie von Edge/Chrome (nur Windows/NTFS). False, wenn nicht möglich."""
    if sys.platform != "win32":
        return False
    try:
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8") as fh:
            fh.write(f"[ZoneTransfer]\nZoneId=3\nReferrerUrl=https://example.com/RMCANARY_seite\nHostUrl={CANARY_URL}\n")
        return True
    except OSError:
        return False


def make_all(d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)
    jpg = make_jpeg(d / "foto.jpg")
    out = {"jpeg": jpg, "wav": make_wav(d / "ton.wav"), "mov": make_mov(d / "video.mov"),
           "zip": make_zip(d / "archiv.zip", make_jpeg(d / "_inner.jpg", appended_zip=False)),
           "appledouble": make_appledouble(d / "._foto.jpg")}
    (d / "_inner.jpg").unlink()
    return out


if __name__ == "__main__":
    for k, v in make_all(Path(sys.argv[1])).items():
        print(k, v)
