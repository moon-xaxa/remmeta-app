"""Entropie (Zufälligkeit) der Daten: Hinweis auf komprimierte oder verschlüsselte Bereiche. Dazu Hex-Ansicht."""

from __future__ import annotations

import math
from collections import Counter

from .. import fmt
from ..base import Context, FileInput
from ..model import AnalyzerResult

GROUP = "Entropie"
BLOCKS = 32
SAMPLE = 64 * 1024
_HIGH_ENTROPY_KINDS = {"torrent", "pkcs12", "jks", "pgp", "der", "ppk"}
_HIGH_ENTROPY_OK = {"image", "raw", "video", "audio", "archive", "office", "odf", "ebook", "pdf", "apple"}


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in Counter(data).values())


def describe(e: float) -> str:
    if e < 1.0:
        return "sehr gleichförmig (leer/Füllbytes)"
    if e < 5.0:
        return "Text oder einfache Daten"
    if e < 7.2:
        return "gemischte Binärdaten"
    if e < 7.9:
        return "komprimiert"
    return "komprimiert oder verschlüsselt"


def profile(f: FileInput) -> list[float]:
    """Entropie für BLOCKS gleich große Abschnitte (je höchstens SAMPLE Bytes gemessen)."""
    if f.size == 0:
        return []
    n = min(BLOCKS, max(1, f.size // 256))
    step = f.size / n
    out = []
    for i in range(n):
        start = int(i * step)
        out.append(round(entropy(f.data[start:start + min(SAMPLE, max(1, int(step)))]), 2))
    return out


def hexdump(data: bytes, offset: int = 0, width: int = 16) -> str:
    lines = []
    for i in range(0, len(data), width):
        row = data[i:i + width]
        hx = " ".join(f"{b:02x}" for b in row).ljust(width * 3 - 1)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        lines.append(f"{offset + i:08x}  {hx}  {asc}")
    return "\n".join(lines)


class Entropy:
    name = "Entropie"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        prof = profile(f)
        sampled = f.size > BLOCKS * SAMPLE
        overall = entropy(bytes(f.data[:f.size])) if not sampled else sum(prof) / len(prof)
        r.add(GROUP, "Gesamt" + (" (geschätzt)" if sampled else ""), f"{fmt.num(overall, 2)} Bit/Byte – {describe(overall)}",
              key=f"{overall:.4f}")
        r.add(GROUP, "Verlauf", "  ".join(fmt.num(e, 1) for e in prof), note=f"{len(prof)} Abschnitte, je 0–8 Bit/Byte")
        # Torrent (Prüfsummen), Schlüssel und Zertifikate (verschlüsselte Teile, Signaturen) sind naturgemäß zufällig
        if overall > 7.9 and f.kind.family not in _HIGH_ENTROPY_OK and f.kind.kind not in _HIGH_ENTROPY_KINDS:
            r.warnings.append("Sehr zufällige Daten bei unbekanntem Typ – möglicherweise verschlüsselt")
        return r
