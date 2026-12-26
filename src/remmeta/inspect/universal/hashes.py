"""Prüfsummen (MD5, SHA-1, SHA-256) und für Bilder ein Ähnlichkeits-Hash (pHash)."""

from __future__ import annotations

import hashlib
import math
import statistics

from ...core import progress
from ..base import Context, FileInput, pil_errors
from ..model import AnalyzerResult

GROUP = "Prüfsummen"
_PHASH_FAMILIES = {"image", "raw"}


def file_hashes(f: FileInput) -> dict[str, str]:
    hs = {"MD5": hashlib.md5(usedforsecurity=False), "SHA-1": hashlib.sha1(usedforsecurity=False),
          "SHA-256": hashlib.sha256()}
    data = f.data
    step = 4 * 1024 * 1024
    for pos in range(0, f.size, step):
        chunk = data[pos:pos + step]
        for h in hs.values():
            h.update(chunk)
        if f.is_top:
            progress.advance(len(chunk))
    return {k: h.hexdigest() for k, h in hs.items()}


_N = 32
_COS = [[math.cos((2 * x + 1) * u * math.pi / (2 * _N)) for x in range(_N)] for u in range(8)]


def phash_of_pixels(pixels: list[int]) -> str:
    """Perzeptueller Hash (64 Bit) aus 32×32 Graustufenwerten: DCT, 8×8 tiefe Frequenzen, Median-Schwelle."""
    rows = [pixels[i * _N:(i + 1) * _N] for i in range(_N)]
    # 1-D-DCT über die Zeilen (nur die ersten 8 Koeffizienten werden gebraucht), dann über die Spalten
    tmp = [[sum(c * v for c, v in zip(_COS[u], row)) for u in range(8)] for row in rows]
    coeffs = [sum(_COS[v][y] * tmp[y][u] for y in range(_N)) for v in range(8) for u in range(8)]
    med = statistics.median(coeffs)
    bits = 0
    for c in coeffs:
        bits = (bits << 1) | (c > med)
    return f"{bits:016x}"


def image_phash(path) -> str | None:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            gray = im.convert("L").resize((_N, _N), Image.Resampling.LANCZOS)
            pixels = gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata()
            return phash_of_pixels(list(pixels))
    except pil_errors():  # Pillow kennt das Format nicht oder das Bild ist defekt: kein Ähnlichkeits-Hash
        return None


class Hashes:
    name = "Prüfsummen"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return True

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        for name, value in file_hashes(f).items():
            r.add(GROUP, name, value)
        if f.kind.family in _PHASH_FAMILIES:
            ph = image_phash(f.path)
            if ph:
                r.add(GROUP, "Ähnlichkeits-Hash (pHash)", ph,
                      note="gleich oder fast gleich bei Kopien desselben Bildes (auch verkleinert/neu gespeichert)")
        return r
