"""Paranoid-Modus für Bilder (PLAN.md Abschnitt 5.1): Pixel mit Pillow dekodieren, Drehung anwenden, neu kodieren.

Ausgangspunkt ist die schon normal bereinigte Kopie (deren Pixel sind geprüft gleich dem Original). Neu geschrieben
wird nur, was zum Bild gehört: Pixel, Farbprofil (schon entschärft), bei Animationen Dauer, Schleife und
Einzelbilder. Alles andere – auch Reste, die niemand kennt – fällt dadurch weg.

- Verlustfrei: PNG (auch APNG, 16 Bit, Palette mit Transparenz), GIF, WebP verlustfrei → Pixel müssen danach exakt
  gleich sein.
- Verlustbehaftet: JPEG (Qualität 95, Unterabtastung wie im Original), WebP verlustbehaftet und AVIF (Qualität 95)
  → geprüft werden Größe, Anzahl Einzelbilder und eine kleine mittlere Abweichung (grobe Fehler wie falsche Farben
  fallen auf).
- HEIC: nicht möglich (Kodieren ginge nur mit einem GPL-Baustein) → Aufrufer meldet einen Hinweis.

PNG-Farbangaben (``gAMA``, ``cHRM``, ``sRGB``, ``sBIT``, ``cICP``, HDR-Angaben) schreibt Pillow nicht von selbst;
sie werden aus der bereinigten Datei übernommen, sonst sähen Farben in Browsern anders aus (TB1b).
Bilder über Pillows Grenze gegen „Dekompressionsbomben“ → Fehler mit verständlicher Meldung, keine Kopie.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

from .base import CleanError
from .pngchunks import restore_color

QUALITY = 95
MAX_MEAN_DIFF = 6.0  # mittlere Abweichung je Kanal (0–255) bei verlustbehafteten Formaten
SUPPORTED = frozenset({"jpeg", "png", "webp", "gif", "avif"})


@dataclass
class Result:
    data: bytes
    note: str  # für den Bericht


def _frames(im) -> list:
    from PIL import ImageSequence

    return [f.copy() for f in ImageSequence.Iterator(im)]


_KEEP_INFO = ("transparency",)


def _bare(im):
    """Nur Bildinhalt behalten: ``info`` leeren, damit Pillow beim Speichern nichts aus der Quelle übernimmt."""
    im.info = {k: v for k, v in im.info.items() if k in _KEEP_INFO}
    return im


def _transpose(im):
    """(Bild mit angewendeter Drehung, ob gedreht wurde). Danach ist kein Orientation-Feld mehr nötig."""
    from PIL import ImageOps

    rotated = im.getexif().get(0x0112, 1) not in (1, None)
    return _bare(ImageOps.exif_transpose(im)), rotated


def _webp_lossless(data: bytes) -> bool:
    return b"VP8L" in data[12:4096] and b"VP8 " not in data[12:4096]


def reencode(data: bytes, kind: str) -> Result:
    """Bild neu kodieren. ``data`` ist die normal bereinigte Datei."""
    from PIL import Image

    if kind not in SUPPORTED:
        raise CleanError(f"Paranoid-Modus für {kind.upper()} nicht möglich")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            with Image.open(io.BytesIO(data)) as im:
                try:
                    im.load()
                except OSError as e:
                    raise CleanError("Paranoid-Modus: Das Bild lässt sich nicht vollständig dekodieren (Datei "
                                     "beschädigt?) – keine Kopie erstellt.") from e
                icc = im.info.get("icc_profile")
                animated = getattr(im, "n_frames", 1) > 1
                if animated:
                    return _animated(im, kind, icc, data)
                return _still(im, kind, icc, data)
        except CleanError:
            raise
        except Image.DecompressionBombError as e:
            raise CleanError(f"Paranoid-Modus: Bild zu groß zum Neu-Kodieren (Grenze {2 * Image.MAX_IMAGE_PIXELS / 1e6:.0f} "
                             "Megapixel) – keine Kopie erstellt. Ohne Paranoid-Modus lässt es sich normal "
                             "bereinigen.") from e
        except Exception as e:  # Dekodieren/Kodieren gescheitert
            raise CleanError(f"Paranoid-Modus: Neu-Kodieren gescheitert ({type(e).__name__}: {e})") from e


def _without_jfif(jpeg: bytes) -> bytes:
    """Pillow schreibt vorn einen JFIF-Kopf; normal bereinigte Kopien haben keinen (ExifTool entfernt ihn)."""
    if jpeg[2:4] != b"\xff\xe0":
        return jpeg
    return jpeg[:2] + jpeg[4 + int.from_bytes(jpeg[4:6], "big"):]


def _still(im, kind: str, icc: bytes | None, data: bytes) -> Result:
    from PIL import Image

    fmt = im.format
    sampling = None
    if fmt == "JPEG":
        from PIL import JpegImagePlugin

        sampling = JpegImagePlugin.get_sampling(im)
    src, rotated = _transpose(im)
    kw: dict = {"icc_profile": icc} if icc else {}
    lossless = True
    out = io.BytesIO()
    if kind == "jpeg":
        lossless = False
        if sampling is not None and sampling >= 0:
            kw["subsampling"] = sampling
        src.save(out, "JPEG", quality=QUALITY, **kw)
        out = io.BytesIO(_without_jfif(out.getvalue()))
        note = f"JPEG, Qualität {QUALITY}"
    elif kind == "png":
        if "transparency" in src.info:
            kw["transparency"] = src.info["transparency"]
        src.save(out, "PNG", optimize=False, **kw)
        out = io.BytesIO(restore_color(data, out.getvalue()))
        note = "PNG, verlustfrei"
    elif kind == "webp":
        lossless = _webp_lossless(data)
        if lossless:
            src.save(out, "WEBP", lossless=True, quality=100, exact=True, **kw)
            note = "WebP, verlustfrei"
        else:
            src.save(out, "WEBP", quality=QUALITY, **kw)
            note = f"WebP, Qualität {QUALITY}"
    elif kind == "gif":
        if "transparency" in src.info:
            kw["transparency"] = src.info["transparency"]
        kw.pop("icc_profile", None)  # GIF-Farbprofil: selten, Pillow schreibt es nicht zuverlässig
        src.save(out, "GIF", **kw)
        note = "GIF, verlustfrei"
    else:  # avif
        lossless = False
        src.save(out, "AVIF", quality=QUALITY, **kw)
        note = f"AVIF, Qualität {QUALITY}"
    result = out.getvalue()
    with Image.open(io.BytesIO(result)) as check:
        check.load()
        _compare([src], [check.copy()], lossless)
    return Result(result, note + (" (Drehung angewendet)" if rotated else ""))


def _animated(im, kind: str, icc: bytes | None, data: bytes) -> Result:
    from PIL import Image

    frames = _frames(im)
    durations = [f.info.get("duration", im.info.get("duration", 100)) for f in frames]
    loop = im.info.get("loop")
    kw: dict = {"save_all": True, "append_images": frames[1:], "duration": durations}
    if loop is not None:
        kw["loop"] = loop
    lossless = True
    out = io.BytesIO()
    # Einzelbilder einheitlich als RGBA (bzw. RGB) schreiben; Pillow liefert sie schon fertig zusammengesetzt
    mode = "RGBA" if any(f.mode in ("RGBA", "LA", "PA") or "transparency" in f.info for f in frames) else "RGB"
    frames = [_bare(f.convert(mode)) for f in frames]
    kw["append_images"] = frames[1:]
    if kind == "gif":
        kw["disposal"] = 2 if mode == "RGBA" else 1
        frames[0].save(out, "GIF", **kw)
        note = f"GIF-Animation ({len(frames)} Bilder), verlustfrei"
    elif kind == "png":
        if icc:
            kw["icc_profile"] = icc
        frames[0].save(out, "PNG", default_image=False, **kw)
        out = io.BytesIO(restore_color(data, out.getvalue()))
        note = f"PNG-Animation ({len(frames)} Bilder), verlustfrei"
    elif kind == "webp":
        lossless = _webp_lossless(data)
        if icc:
            kw["icc_profile"] = icc
        if lossless:
            frames[0].save(out, "WEBP", lossless=True, quality=100, exact=True, **kw)
        else:
            frames[0].save(out, "WEBP", quality=QUALITY, **kw)
        note = f"WebP-Animation ({len(frames)} Bilder), " + ("verlustfrei" if lossless else f"Qualität {QUALITY}")
    else:
        raise CleanError(f"Paranoid-Modus: Animation in {kind.upper()} wird nicht unterstützt")
    result = out.getvalue()
    with Image.open(io.BytesIO(result)) as check:
        _compare(frames, [f.convert(mode) for f in _frames(check)], lossless)
    return Result(result, note)


def _common(a, b):
    """Beide Bilder in denselben Modus bringen (16 Bit bleibt 16 Bit, Transparenz bleibt)."""
    if a.mode == b.mode and a.mode not in ("P", "PA"):  # Palette kann beim Speichern umsortiert werden
        return a, b
    ints = ("I", "I;16", "I;16B", "I;16L", "I;16N")
    if a.mode in ints or b.mode in ints:
        return a.convert("I"), b.convert("I")
    alpha = any("A" in m or m == "P" and "transparency" in x.info for m, x in ((a.mode, a), (b.mode, b)))
    mode = "RGBA" if alpha else "RGB"
    return a.convert(mode), b.convert(mode)


def _compare(before: list, after: list, lossless: bool) -> None:
    from PIL import ImageChops, ImageStat

    if len(before) != len(after):
        raise CleanError(f"Paranoid-Modus: {len(after)} statt {len(before)} Einzelbilder – abgebrochen.")
    for a, b in zip(before, after):
        if a.size != b.size:
            raise CleanError("Paranoid-Modus: Bildgröße hat sich geändert – abgebrochen.")
        x, y = _common(a, b)
        if lossless:
            same = x.tobytes() == y.tobytes()
        else:
            if x.mode not in ("RGB", "RGBA"):
                x, y = x.convert("RGB"), y.convert("RGB")
            same = max(ImageStat.Stat(ImageChops.difference(x, y)).mean) <= MAX_MEAN_DIFF
        if not same:
            raise CleanError("Paranoid-Modus: Das neu kodierte Bild weicht zu stark ab – abgebrochen.")
