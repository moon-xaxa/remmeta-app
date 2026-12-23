"""Bilder: Vorschau für die Oberfläche und Vergleich eingebetteter Vorschaubilder mit dem Hauptbild."""

from __future__ import annotations

import base64
import io
import warnings
from pathlib import Path

from .. import fmt
from ..base import Context, FileInput, pil_errors
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem

PREVIEW_BOX = 360
GROUP_COMPARE = "Vorschaubilder"
_FAMILIES = {"image", "raw"}
# Eingebettete Bilder, die dasselbe Motiv zeigen sollten (ExifTool-Tag im Ursprung „ExifTool (…)“)
_SAME_MOTIF = ("ThumbnailImage", "ThumbnailTIFF", "PreviewImage", "PreviewTIFF", "JpgFromRaw", "OtherImage",
               "C2PAThumbnail")  # nicht MPImage*: das kann eine Gain-Map oder Tiefenkarte sein
_EARLIER_STATE = ("C2PAThumbnailIngredient",)  # zeigt bewusst den früheren Stand
_LABELS = {"ThumbnailImage": "EXIF-Vorschaubild", "ThumbnailTIFF": "TIFF-Vorschaubild",
           "PreviewImage": "Großes Vorschaubild", "PreviewTIFF": "Großes Vorschaubild (TIFF)",
           "JpgFromRaw": "JPEG aus der RAW-Datei", "OtherImage": "Weiteres Bild",
           "C2PAThumbnailClaim": "C2PA-Vorschaubild", "C2PAThumbnailIngredient": "C2PA-Vorschaubild der Ausgangsdatei"}


def preview_label(tag: str) -> str:
    return next((v for k, v in _LABELS.items() if tag.startswith(k)), tag)


def _open(path: Path, box: int):
    from PIL import Image

    im = Image.open(path)
    if im.format == "JPEG":
        im.draft("RGB", (box * 2, box * 2))  # schnell verkleinert dekodieren
    return im


def make_preview(path: Path, box: int = PREVIEW_BOX) -> str:
    """Kleines JPEG als data:-URL (oder "" wenn Pillow das Format nicht kann)."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with _open(path, box) as im:
                im.seek(0)
                if max(im.size) < 8:
                    return ""  # winzige Bilder (z. B. Zählpixel): Vorschau wäre nur ein Punkt
                im = ImageOps.exif_transpose(im)
                im.thumbnail((box, box), Image.Resampling.LANCZOS)
                if im.mode in ("RGBA", "LA", "P", "PA"):
                    im = im.convert("RGBA")
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    bg.paste(im, mask=im.getchannel("A"))
                    im = bg
                elif im.mode != "RGB":
                    im = im.convert("RGB")
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=82)
    except pil_errors():  # Format unbekannt, defekt oder zu groß: dann eben ohne Vorschaubild
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class Preview:
    name = "Vorschau"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.family in _FAMILIES and f.kind.kind != "svg" and 0 < f.size <= 512 * 1024 * 1024

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        r.preview = make_preview(f.path)
        return r


# ---------------------------------------------------------------------------------------------------------------

_FP = 24  # Seitenlänge des Graustufen-Rasters für den Vergleich


def _fingerprint(path: Path, trim: bool) -> tuple[int, int, list[int]] | None:
    """(Breite, Höhe, 24×24 Graustufen) ohne EXIF-Drehung (Vorschaubilder sind wie das Hauptbild gespeichert).

    ``trim`` entfernt schwarze Ränder (Kameras setzen 16:9-Bilder in 4:3-Vorschaubilder mit Balken).
    """
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with _open(path, 256) as im:
                im.seek(0)
                gray = im.convert("L")
                if trim:
                    bbox = gray.point(lambda v: 255 if v > 24 else 0).getbbox()
                    if bbox and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) >= 0.4 * gray.width * gray.height:
                        gray = gray.crop(bbox)
                w, h = gray.size
                small = gray.resize((_FP, _FP), Image.Resampling.BOX)
                pixels = small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata()
                return w, h, list(pixels)
    except pil_errors():  # ohne Fingerabdruck entfällt nur der Vergleich von Vorschau- und Hauptbild
        return None


def _ratio_text(w: int, h: int) -> str:
    r = w / h if h else 0
    for name, v in (("1:1", 1), ("4:3", 4 / 3), ("3:2", 3 / 2), ("16:9", 16 / 9), ("3:4", 3 / 4), ("2:3", 2 / 3),
                    ("9:16", 9 / 16), ("5:4", 5 / 4), ("4:5", 4 / 5)):
        if abs(r - v) / v < 0.02:
            return name
    return f"{fmt.num(r, 2)}:1"


def similarity(a: list[int], b: list[int]) -> float:
    """Korrelation der Graustufen (−1 … 1): unempfindlich gegen Helligkeit/Kontrast, anders als ein pHash auch
    bei glatten Verläufen (Himmel, Wände) verlässlich. Einfarbige Bilder: über den mittleren Unterschied."""
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va < n * 4 or vb < n * 4:  # (fast) einfarbig
        mad = sum(abs(x - y) for x, y in zip(a, b)) / n
        return max(0.0, 1 - mad / 64)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** 0.5


def compare(main: tuple[int, int, list[int]], other: tuple[int, int, list[int]]) -> tuple[str, int, bool]:
    """(Urteil, Ähnlichkeit in %, Seitenverhältnis weicht ab)."""
    corr = similarity(main[2], other[2])
    sim = round(max(0.0, corr) * 100)
    r1, r2 = main[0] / main[1], other[0] / other[1]
    ratio_off = abs(r1 - r2) / r1 > 0.05
    if corr >= 0.9 and not ratio_off:
        return "stimmt überein", sim, False
    if corr >= 0.7 and not ratio_off:
        return "weicht leicht ab", sim, False
    return "weicht deutlich ab", sim, ratio_off


class PreviewCompare:
    """Vergleicht eingebettete Vorschaubilder mit dem Hauptbild (alter Bildausschnitt, frühere Bearbeitung)."""

    name = "Vorschaubild-Vergleich"

    def analyze_children(self, f: FileInput, ctx: Context, children: list[EmbeddedItem]) -> AnalyzerResult:
        r = AnalyzerResult()
        if f.kind.family not in _FAMILIES or f.kind.kind == "svg":
            return r
        cands = [c for c in children if c.path is not None and c.origin.startswith("ExifTool (")
                 and c.origin[10:-1].startswith(_SAME_MOTIF + _EARLIER_STATE)]
        if not cands:
            return r
        main = _fingerprint(f.path, trim=False)
        if main is None or not main[1]:
            return r
        for c in cands:
            fp = _fingerprint(c.path, trim=True)
            if fp is None or not fp[1]:
                continue
            tag = c.origin[10:-1]
            verdict, sim, ratio_off = compare(main, fp)
            text = f"{verdict} (Ähnlichkeit {sim} %"
            if ratio_off:
                text += f", Seitenverhältnis {_ratio_text(fp[0], fp[1])} statt {_ratio_text(main[0], main[1])}"
            text += f"; {fp[0]} × {fp[1]} Pixel)"
            if tag.startswith(_EARLIER_STATE):
                r.add(GROUP_COMPARE, preview_label(tag), text, key=c.name,
                      risk=RISK_INFO if verdict == "stimmt überein" else RISK_WARN,
                      note="C2PA-Vorschaubild der Ausgangsdatei: zeigt den Stand vor der Bearbeitung")
                if verdict != "stimmt überein":
                    r.warnings.append("C2PA-Daten enthalten ein Vorschaubild der Ausgangsdatei, das vom Bild "
                                      "abweicht (früherer Stand)")
                continue
            if verdict == "weicht deutlich ab":
                r.add(GROUP_COMPARE, preview_label(tag), text, key=c.name, risk=RISK_WARN, note="Abweichendes Vorschaubild")
                r.warnings.append("Eingebettetes Vorschaubild zeigt etwas anderes als das Bild (z. B. alter "
                                  "Bildausschnitt oder Stand vor der Bearbeitung)")
            else:
                r.add(GROUP_COMPARE, preview_label(tag), text, key=c.name,
                      note="Vorschaubild passt zum Bild" if verdict == "stimmt überein"
                      else "kleine Unterschiede, z. B. andere Farben oder Helligkeit")
        return r
