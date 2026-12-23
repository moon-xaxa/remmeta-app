"""JPEG: Quantisierungstabellen und Farbunterabtastung → womit das Bild zuletzt gespeichert wurde."""

from __future__ import annotations

import struct

from ...core.exiftool import ExifToolError
from ..base import Context, FileInput
from ..model import RISK_INFO, AnalyzerResult
from . import Tags

GROUP = "JPEG-Speicherung"

# Standardtabellen aus dem JPEG-Standard (Anhang K), Zickzack-Reihenfolge wie in der Datei
_STD_LUMA = [16, 11, 12, 14, 12, 10, 16, 14, 13, 14, 18, 17, 16, 19, 24, 40, 26, 24, 22, 22, 24, 49, 35, 37, 29, 40,
             58, 51, 61, 60, 57, 51, 56, 55, 64, 72, 92, 78, 64, 68, 87, 69, 55, 56, 80, 109, 81, 87, 95, 98, 103,
             104, 103, 62, 77, 113, 121, 112, 100, 120, 92, 101, 103, 99]
_STD_CHROMA = [17, 18, 18, 24, 21, 24, 47, 26, 26, 47, 99, 66, 56, 66, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
               99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
               99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99]


def _ijg_table(std: list[int], q: int) -> list[int]:
    scale = 5000 // q if q < 50 else 200 - 2 * q
    return [min(max((v * scale + 50) // 100, 1), 255) for v in std]


_IJG_LUMA = {q: _ijg_table(_STD_LUMA, q) for q in range(1, 101)}
_IJG_CHROMA = {q: _ijg_table(_STD_CHROMA, q) for q in range(1, 101)}


def read_tables(b, size: int) -> tuple[dict[int, tuple[int, list[int]]], list[tuple[int, int, int]]]:
    """Quantisierungstabellen {ID: (Bits, 64 Werte)} und Komponenten [(ID, H, V)] bis zum ersten Scan."""
    tables: dict[int, tuple[int, list[int]]] = {}
    comps: list[tuple[int, int, int]] = []
    pos = 2
    while pos + 4 <= size:
        if b[pos] != 0xFF:
            break
        marker = b[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        seglen = struct.unpack_from(">H", b, pos + 2)[0]
        d, end = pos + 4, pos + 2 + seglen
        if end > size or seglen < 2:
            break
        if marker == 0xDB:
            while d < end:
                pq, tq = b[d] >> 4, b[d] & 15
                n = 128 if pq else 64
                vals = list(struct.unpack_from(">64H", b, d + 1)) if pq else list(bytes(b[d + 1:d + 65]))
                if len(vals) == 64:
                    tables[tq] = (16 if pq else 8, vals)
                d += 1 + n
        elif marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB) and not comps:
            ncomp = b[d + 5]
            for i in range(ncomp):
                c = d + 6 + 3 * i
                comps.append((b[c], b[c + 1] >> 4, b[c + 1] & 15))
        elif marker in (0xDA, 0xD9):
            break
        pos = end
    return tables, comps


def ijg_quality(tables: dict[int, tuple[int, list[int]]]) -> tuple[int, bool] | None:
    """(Qualität, exakt?) nach der IJG-Formel. Exakt = Tabellen genau wie libjpeg mit dieser Qualität."""
    if 0 not in tables:
        return None
    luma = tables[0][1]
    chroma = tables.get(1, (0, None))[1]
    for q in range(100, 0, -1):
        if luma == _IJG_LUMA[q] and (chroma is None or chroma == _IJG_CHROMA[q]):
            return q, True
    # Näherung über das Verhältnis zur Standardtabelle
    ratio = sum(luma) * 100 / sum(_STD_LUMA)
    q = round((200 - ratio) / 2) if ratio <= 100 else round(5000 / ratio)
    return max(1, min(100, q)), False


def subsampling(comps: list[tuple[int, int, int]]) -> str:
    if len(comps) == 1:
        return "keine (Graustufen)"
    if len(comps) < 3:
        return ""
    (_, h0, v0), (_, h1, v1) = comps[0], comps[1]
    if h1 == 0 or v1 == 0:
        return ""
    key = (h0 // h1, v0 // v1)
    name = {(1, 1): "4:4:4", (2, 1): "4:2:2", (2, 2): "4:2:0", (1, 2): "4:4:0", (4, 1): "4:1:1"}.get(key)
    return name or f"{h0}×{v0} / {h1}×{v1}"


class JpegSave:
    name = "JPEG-Speicherung"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "jpeg" and f.size > 4

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        tables, comps = read_tables(f.data, f.size)
        if not tables:
            return r
        bits = {t[0] for t in tables.values()}
        r.add(GROUP, "Quantisierungstabellen", f"{len(tables)} ({'/'.join(f'{b} Bit' for b in sorted(bits))})",
              note="legen fest, wie stark das Bild komprimiert wurde; jede Kamera/Software nutzt typische Tabellen")
        digest = quality = None
        if ctx.exiftool is not None and ctx.options.engines:
            try:
                meta = ctx.exiftool.read(f.path, args=("-j", "-JPEGDigest", "-JPEGQualityEstimate"))
                digest, quality = meta.get("JPEGDigest"), meta.get("JPEGQualityEstimate")
            except ExifToolError:  # die eigene Schätzung unten reicht
                pass
        own = ijg_quality(tables)
        if digest and not str(digest).lower().startswith("unknown"):  # „Unknown (md5:…)“ = nicht in der Datenbank
            r.add(GROUP, "Erkannt an den Tabellen", str(digest), key="Composite:JPEGDigest", risk=RISK_INFO,
                  note="Vergleich mit der ExifTool-Datenbank: verrät, womit das Bild zuletzt gespeichert wurde")
        elif own and own[1]:
            r.add(GROUP, "Erkannt an den Tabellen", f"Standardtabellen der IJG-Bibliothek (libjpeg), Qualität {own[0]}",
                  risk=RISK_INFO, note="genutzt von vielen Programmen (Bildbearbeitung, Browser, Messenger, Webseiten)")
        else:
            r.add(GROUP, "Erkannt an den Tabellen", "eigene Tabellen (nicht libjpeg-Standard)",
                  note="typisch für Kameras, Smartphones, Photoshop oder spezielle Encoder")
        if quality not in (None, ""):
            r.add(GROUP, "Qualität (geschätzt)", f"{quality} von 100", key="Composite:JPEGQualityEstimate")
        elif own:
            r.add(GROUP, "Qualität (geschätzt)", f"{own[0]} von 100" + ("" if own[1] else " (Näherung)"))
        sub = subsampling(comps)
        if sub:
            r.add(GROUP, "Farbunterabtastung", sub,
                  note="4:2:0 ist üblich; 4:4:4 deutet auf hohe Qualitätseinstellung oder Bildbearbeitung hin")
        for tid, (bit, vals) in sorted(tables.items()):
            label = {0: "Helligkeit", 1: "Farbe"}.get(tid, f"Tabelle {tid}")
            r.add(GROUP, f"Tabelle {tid} ({label})", " ".join(str(v) for v in vals), note=f"{bit} Bit, Zickzack-Folge")

        # Hinweis: Kamera-Metadaten, aber Software-Tabellen → nach der Aufnahme neu gespeichert
        t = Tags(f.exif)
        make = t.get("Make")
        ijg = (own and own[1]) or (digest and "independent jpeg group" in str(digest).lower())
        if make and ijg:
            r.add(GROUP, "Hinweis", f"Kamera-Angaben ({make}), aber Standard-Tabellen einer Software",
                  risk=RISK_INFO, note="das Bild wurde nach der Aufnahme vermutlich mit einem Programm neu gespeichert")
        return r
