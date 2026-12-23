"""Beispieldaten für die Oberflächen-Vorschau (scripts/vorschau/ui_preview.py) erzeugen. Nur für die Entwicklung.

Legt in einem Temp-Ordner Dateien mit **erfundenen** Personen-, Orts- und Gerätedaten an, untersucht sie mit der
echten Analyse (gleiches Format wie in der App) und speichert das Ergebnis als JSON. Danach werden Ordner und
Windows-Besitzer durch erfundene Werte ersetzt und geprüft, dass nichts vom eigenen Rechner übrig bleibt.

    python scripts/vorschau/ui_preview_data.py          # schreibt scripts/vorschau/ui_preview_data.json

Braucht die externen Programme (ExifTool, ffmpeg …) wie die Tests.
"""

from __future__ import annotations

import datetime as dt
import getpass
import io
import json
import os
import random
import re
import socket
import sys
import tempfile
import zipfile
from pathlib import Path

from remmeta import __version__
from remmeta.core import filetimes, tools
from remmeta.inspect import inspect_path
from remmeta.inspect.universal.entropy import hexdump
from remmeta.ui.api import _plan_payload, report_payload

OUT = Path(__file__).with_name("ui_preview_data.json")

# Erfundene Werte (keine echten Personen, Geräte-Seriennummern oder Adressen)
HOME = r"C:\Users\Beispiel"
OWNER = r"LAPTOP-BEISPIEL\Beispiel"
PERSON = "Lena Hofmann"
GPS = ("47.6779", "N", "19.1732", "E", "402")  # Ungarn, frei gewählt
SHOT = "2024:08:17 16:42:11"


def _ff(*a: str) -> None:
    proc = tools.run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", *a], timeout=180)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


def _et(path: Path, *args: str) -> None:
    """ExifTool schreiben; Argumente über eine UTF-8-Datei (die Windows-Kommandozeile verliert ü, ©, ®)."""
    argfile = path.with_name("_args.txt")
    argfile.write_text("\n".join(["-q", "-overwrite_original", *args, str(path)]) + "\n", encoding="utf-8")
    try:
        proc = tools.run("exiftool", ["-charset", "filename=utf8", "-@", str(argfile)])
    finally:
        argfile.unlink()
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


def _landscape(size=(640, 427), figure: bool = False) -> bytes:
    """Gezeichnetes „Foto“ (Himmel, Sonne, Hügel, See). figure=True: zusätzlich eine Person am Rand."""
    from PIL import Image, ImageDraw

    w, h = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(120 + 100 * t), int(170 + 60 * t), int(230 - 30 * t)))
    d.ellipse([w * .68, h * .12, w * .8, h * .3], fill=(255, 226, 140))
    d.polygon([(0, h * .62), (w * .3, h * .38), (w * .55, h * .6), (w, h * .45), (w, h), (0, h)], fill=(74, 120, 82))
    d.rectangle([0, h * .74, w, h], fill=(70, 120, 160))
    if figure:
        d.ellipse([w * .08, h * .42, w * .14, h * .5], fill=(230, 190, 160))
        d.rectangle([w * .07, h * .5, w * .15, h * .74], fill=(200, 60, 60))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def make_photo(path: Path) -> Path:
    """Viele Funde: Name, Seriennummern, Ort, Kommentar, Download-Herkunft, abweichendes Vorschaubild, Anhang."""
    path.write_bytes(_landscape())
    thumb = path.with_name("_thumb.jpg")
    from PIL import Image

    Image.open(io.BytesIO(_landscape(figure=True))).resize((160, 107)).save(thumb, quality=80)
    lat, lat_ref, lon, lon_ref, alt = GPS
    _et(
        path, "-Make=Canon", "-Model=Canon EOS R6", "-SerialNumber=032021004512",
        "-LensModel=RF24-105mm F4 L IS USM", "-LensSerialNumber=7412003318", f"-Artist={PERSON}",
        f"-Copyright=© {PERSON}", f"-OwnerName={PERSON}", f"-XMP-dc:Creator={PERSON}",
        "-ImageDescription=Für Jonas – Geburtstag bei Oma", "-Comment=Für Jonas – Geburtstag bei Oma",
        "-Software=Adobe Lightroom Classic 13.2 (Windows)", f"-DateTimeOriginal={SHOT}", "-OffsetTimeOriginal=+02:00",
        f"-GPSLatitude={lat}", f"-GPSLatitudeRef={lat_ref}", f"-GPSLongitude={lon}", f"-GPSLongitudeRef={lon_ref}",
        f"-GPSAltitude={alt}", "-GPSAltitudeRef=0", f"-ThumbnailImage<={thumb}")
    thumb.unlink()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Export/notizen.txt", f"Ablage: {HOME}\\Bilder\\Export\\Oma 80\nAn: jonas.berger@example.org\n")
    with open(path, "ab") as fh:
        fh.write(buf.getvalue())
    if sys.platform == "win32":
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8") as fh:
            fh.write("[ZoneTransfer]\nZoneId=3\nReferrerUrl=https://cloud.example.org/s/k7Qp2\n"
                     "HostUrl=https://cloud.example.org/s/k7Qp2/download\n")
    return path


def make_clean_png(path: Path) -> Path:
    """Ohne Funde: Bild ohne jede Zusatzangabe."""
    from PIL import Image

    Image.open(io.BytesIO(_landscape((480, 320)))).save(path, "PNG")
    return path


def make_video(path: Path) -> Path:
    _ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
        "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(path))
    d = "2024:08:17 16:45:30+02:00"
    lat, _, lon, _, alt = GPS
    _et(path, "-api", "QuickTimeUTC", f"-QuickTime:CreateDate={d}", f"-Keys:CreationDate={d}",
                       f"-Keys:GPSCoordinates={lat}, {lon}, {alt}", "-Keys:Make=Apple", "-Keys:Model=iPhone 15 Pro",
                       "-Keys:Software=17.6.1", "-Keys:ContentIdentifier=8C1E4F2A-3B7D-4E61-9A0C-5D2F7B9E1A44")
    return path


def make_pdf(path: Path) -> Path:
    """Kleines PDF (von Hand), danach Autor und Programm wie aus Word."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>"]
    stream = b"BT /F1 12 Tf 72 770 Td (Bewerbung) Tj ET"
    objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offs = bytearray(b"%PDF-1.7\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))
    _et(path, f"-PDF:Author={PERSON}", "-PDF:Title=Bewerbung Lena Hofmann",
                       "-PDF:Creator=Microsoft® Word für Microsoft 365", "-PDF:Producer=Microsoft® Word für Microsoft 365",
                       "-PDF:CreateDate=2024:09:02 21:14:05+02:00", "-PDF:ModifyDate=2024:09:02 21:14:05+02:00")
    return path


def make_zip(path: Path, photo: Path) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(photo, "Urlaub 2024/IMG_2051.JPG")
        zf.writestr("Urlaub 2024/Packliste.txt", "Sonnencreme\nLadekabel\nWanderschuhe\n")
    return path


def make_unknown(path: Path) -> Path:
    """Nicht unterstützter Typ: zufällige Bytes ohne bekannte Signatur (fester Startwert)."""
    path.write_bytes(random.Random(2047).randbytes(6000))
    return path


def make_transfer(tmp: Path) -> dict:
    """Paar wie mit HandBrake: Original vom Telefon und verkleinerte Fassung ohne Metadaten."""
    from remmeta.transfer import apply_plan, build_plan
    from remmeta.transfer.fields import PRESET_LABELS, PRESETS

    folder = tmp / "Videos"
    folder.mkdir()
    src, dst = folder / "VID_20240817_164530.MOV", folder / "VID_20240817_164530 klein.mp4"
    make_video(src)
    t = 1_723_905_930 * filetimes.NS
    filetimes.set_times(src, created=t, modified=t, accessed=t)
    _ff("-i", str(src), "-map_metadata", "-1", "-c:v", "libkvazaar", "-kvazaar-params", "cpuid=0", "-c:a", "aac",
        str(dst))
    info = {str(p): {"path": str(p), "name": p.name, "folder": str(p.parent), "label": label,
                     "size": p.stat().st_size}
            for p, label in ((src, "QuickTime-Video (MOV)"), (dst, "MP4-Video"))}
    extra = {"presets": PRESETS, "preset_labels": PRESET_LABELS}
    plan = build_plan(src, dst, preset="datum")
    plan_json = _plan_payload(plan) | extra
    res = apply_plan(plan, recent_seconds=0)
    result = _plan_payload(plan) | extra | {"result": {
        "message": res.message, "errors": res.errors, "warnings": res.warnings, "notes": res.notes, "ok": res.ok,
        "partial": res.partial, "failed": res.failed, "exit": res.exit_code}}
    return {"info": info, "plan": plan_json, "result": result}


# ---------- Bereinigen und prüfen ----------

def _scrub(obj, repl: list[tuple[re.Pattern, str]]):
    if isinstance(obj, str):
        for pat, new in repl:
            obj = pat.sub(new.replace("\\", "\\\\"), obj)
        return obj
    if isinstance(obj, list):
        return [_scrub(x, repl) for x in obj]
    if isinstance(obj, dict):
        return {_scrub(k, repl): _scrub(v, repl) for k, v in obj.items()}
    return obj


def _check(data) -> None:
    """Bricht ab, wenn Benutzer, Rechnername oder Temp-Pfad noch irgendwo stehen (Bilddaten ausgenommen)."""
    text = re.sub(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]+", "", json.dumps(data, ensure_ascii=False))
    user, host = re.escape(getpass.getuser()), re.escape(socket.gethostname())
    bad = [rf"(?i)[\\/]{user}\b", rf"(?i)\b{user}[\\/]", rf"(?i){host}", r"(?i)appdata", r"(?i)\\temp\\",
           r"(?i)scratchpad", r"(?i)tmp[a-z0-9_]{6,}"]
    hits = [p for p in bad if re.search(p, text)]
    if hits:
        raise SystemExit(f"Persönliche Angaben übrig (Muster {hits}); JSON nicht geschrieben.")


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        for sub in ("Bilder", "Dokumente", "Downloads"):
            (tmp / sub).mkdir()
        inner = make_photo(tmp / "_inner.jpg")
        files = [
            make_photo(tmp / "Downloads" / "IMG_2047.JPG"),
            make_video(tmp / "Bilder" / "IMG_2049.MOV"),
            make_pdf(tmp / "Dokumente" / "Bewerbung_final.pdf"),
            make_zip(tmp / "Downloads" / "Urlaub 2024.zip", inner),
            make_clean_png(tmp / "Bilder" / "Scan_0012.png"),
            make_unknown(tmp / "Downloads" / "export.dat"),
        ]
        inner.unlink()
        reports = {}
        for i, p in enumerate(files, 1):
            reports[str(p)] = {"id": str(i), "report": report_payload(inspect_path(p))}
        head = files[0].read_bytes()[:512]
        hexd = {"text": hexdump(head), "offset": 0, "length": len(head), "size": files[0].stat().st_size}
        transfer = make_transfer(tmp)

        error_path = str(tmp / "Dokumente" / "Steuer 2023.xlsx")
        busy_path = str(tmp / "Bilder" / "Familienfeier.mp4")
        wait_path = str(tmp / "Dokumente" / "Notizen.docx")
        reports[error_path] = {"error": f"PermissionError: [Errno 13] Permission denied: '{error_path}'"}
        data = {
            "hinweis": "Erfundene Beispieldaten für scripts/vorschau/ui_preview.py, erzeugt von scripts/vorschau/ui_preview_data.py",
            "remmeta": __version__, "erzeugt": dt.date.today().isoformat(),
            "anzeigen": {"files": reports, "hex": hexd,
                         "liste": [str(p) for p in files] + [error_path, busy_path, wait_path],
                         "laden": [busy_path, wait_path]},
            "uebertragen": transfer,
        }
        variants = {str(tmp), str(tmp).replace("\\", "/"), os.path.normcase(str(tmp)), Path(t).as_posix(), t}
        repl = [(re.compile(re.escape(v), re.I), HOME) for v in sorted(variants, key=len, reverse=True)]
        repl.append((re.compile(re.escape(socket.gethostname()) + r"\\" + re.escape(getpass.getuser()), re.I),
                     OWNER))
        data = _scrub(json.loads(json.dumps(data, ensure_ascii=False, default=str)), repl)
    _check(data)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{OUT} ({OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
