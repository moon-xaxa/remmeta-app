"""Echter Dateityp, Endungs-Widerspruch, angehängte Daten nach dem Dateiende, eingebettete Dateien per Signatur."""

from __future__ import annotations

import re
import struct
from pathlib import Path

from ...core import progress
from ...core.detect import K
from .. import formats
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from .fsinfo import human_size

GROUP_TYPE = "Dateityp"
GROUP_APPENDED = "Angehängte Daten"
GROUP_EMBEDDED = "Eingebettete Dateien (Signatursuche)"
MAX_EMBEDDED = 100

# Signatur -> (Typ, Parser, Verschiebung des Dateibeginns relativ zum Treffer)
_SIGS: list[tuple[bytes, str]] = [
    (b"\xff\xd8\xff", "jpeg"), (formats.PNG_SIG, "png"), (b"GIF89a", "gif"), (b"GIF87a", "gif"),
    (b"%PDF-", "pdf"), (b"PK\x03\x04", "zip"), (b"Rar!\x1a\x07", "rar"), (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"), (b"RIFF", "riff"), (b"ftyp", "isobmff"),
    (b"\x1a\x45\xdf\xa3", "ebml"), (b"\x7fELF", "elf"), (b"SQLite format 3\x00", "sqlite"), (b"8BPS\x00\x01", "psd"),
    (b"MZ\x90\x00", "pe"), (b"OggS\x00\x02", "ogg"), (b"bplist00", "plist"), (b"fLaC", "flac"),
]
_SIG_RE = re.compile(b"|".join(re.escape(s) for s, _ in _SIGS))
_SIG_KIND = {s: k for s, k in _SIGS}
_JPEG_4TH = set(range(0xE0, 0xF0)) | {0xDB, 0xFE, 0xC0, 0xC2, 0xC4}
_ZIP_METHODS = {0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 12, 14, 18, 19, 20, 93, 94, 95, 96, 97, 98, 99}
_PARSE = {"jpeg": formats.parse_jpeg, "png": formats.parse_png, "gif": formats.parse_gif, "pdf": formats.parse_pdf,
          "riff": formats.parse_riff, "isobmff": formats.parse_isobmff, "ebml": formats.parse_ebml,
          "7z": formats.parse_7z}
_LABEL = {"riff": "RIFF-Datei (WAV/AVI/WebP)", "isobmff": "MP4/MOV/HEIF-Datei", "ebml": "Matroska/WebM-Datei"}
_EXT = {"jpeg": "jpg", "png": "png", "gif": "gif", "pdf": "pdf", "zip": "zip", "rar": "rar", "7z": "7z",
        "ole": "ole", "riff": "riff", "isobmff": "mp4", "ebml": "mkv", "elf": "elf", "sqlite": "sqlite",
        "psd": "psd", "pe": "exe", "ogg": "ogg", "plist": "plist", "flac": "flac"}


GROUP_EXTRAS = "Zusatzteile (MPF/XMP)"
_SENSITIVE_EXTRAS = {"Bewegungsfoto": "kurzes Video, das beim Auslösen mitläuft – oft mit Ton",
                     "Originalbild": "das unbearbeitete Original steckt noch in der Datei"}


def _uncovered(start: int, end: int, extras: list[tuple[int, int, str]]) -> list[tuple[int, int]]:
    """Bereiche zwischen ``start`` und ``end``, die kein bekannter Zusatzteil abdeckt."""
    out, pos = [], start
    for a, n, _ in sorted(extras):
        if a > pos:
            out.append((pos, min(a, end) - pos))
        pos = max(pos, a + n)
    if pos < end:
        out.append((pos, end - pos))
    return [(a, n) for a, n in out if n > 0]


def _label(kind: str) -> str:
    return _LABEL.get(kind) or (K[kind].label if kind in K else kind)


def _v_flac(b, s, limit):
    # Ogg-FLAC: „fLaC“ steht im ersten Ogg-Paket hinter „\x7fFLAC“ + Version + Kopfzahl – gehört zur Datei (TB1d3)
    if s >= 9 and bytes(b[s - 9:s - 4]) == b"\x7fFLAC":
        return False
    # erster Metadatenblock muss STREAMINFO (Typ 0) mit Länge 34 sein
    return (b[s + 4] & 0x7F) == 0 and bytes(b[s + 5:s + 8]) == b"\x00\x00\x22" and \
        struct.unpack_from(">H", b, s + 8)[0] >= 16


def _v_elf(b, s, limit):
    return b[s + 4] in (1, 2) and b[s + 5] in (1, 2) and b[s + 6] == 1


def _v_ole(b, s, limit):
    return bytes(b[s + 28:s + 30]) == b"\xfe\xff" and struct.unpack_from("<H", b, s + 30)[0] in (9, 12)


def _v_psd(b, s, limit):
    return bytes(b[s + 6:s + 12]) == b"\x00" * 6 and 1 <= struct.unpack_from(">H", b, s + 12)[0] <= 56


def _v_sqlite(b, s, limit):
    page = struct.unpack_from(">H", b, s + 16)[0]
    return page == 1 or (512 <= page <= 32768 and page & (page - 1) == 0)


def _v_ogg(b, s, limit):
    return b[s + 26] >= 1 and bytes(b[s + 28:s + 36]) in (b"\x01vorbis", b"OpusHead", b"\x80theora") or \
        bytes(b[s + 28:s + 33]) == b"\x7fFLAC"


def _v_plist(b, s, limit):
    return (b[s + 8] >> 4) in (0x0, 0x1, 0x2, 0x3, 0x4, 0x5, 0x6, 0x8, 0xA, 0xC, 0xD)


def _v_rar(b, s, limit):
    return b[s + 6] in (0x00, 0x01)


_VALIDATE = {"flac": _v_flac, "elf": _v_elf, "ole": _v_ole, "psd": _v_psd, "sqlite": _v_sqlite, "ogg": _v_ogg,
             "plist": _v_plist, "rar": _v_rar}
EST_CAP = 16 * 1024 * 1024  # geschätzte Längen höchstens so groß (Metadaten stehen am Anfang)


_PREVIEW_POS = re.compile(r"^(.*?)(Thumbnail|PreviewImage|JpgFromRaw|OtherImage)(Offset|Start)( \(\d+\))?$")


def _int(v) -> int | None:
    try:
        return int(str(v).split()[0])
    except (ValueError, IndexError):
        return None


def known_previews(exif: dict | None, parsed) -> list[tuple[int, int]]:
    """Bereiche, in denen ein bekanntes Vorschaubild liegt: Positionen laut ExifTool (Vorschaubild der EXIF-Daten,
    Kamera-Vorschau, RAW-JPEG) und Herkunftsnachweise (C2PA), deren Vorschaubilder über mehrere Segmente verteilt
    sein können und bei der Signatursuche sonst als kaputte JPEG-Datei erscheinen."""
    out: list[tuple[int, int]] = []
    for key, value in (exif or {}).items():
        m = _PREVIEW_POS.match(key)
        if not m:
            continue
        start = _int(value)
        length = _int((exif or {}).get(f"{m.group(1)}{m.group(2)}Length{m.group(4) or ''}"))
        if start is not None and length:
            out.append((start, start + length))

    def walk(blocks):
        for blk in blocks:
            if "C2PA" in blk.info:
                out.append((blk.offset, blk.offset + blk.size))
            walk(blk.children)
    if parsed is not None:
        walk(parsed.blocks)
    return out


def _candidate(b, start: int, kind: str, limit: int) -> tuple[int, int | None] | None:
    """(Beginn, Ende oder None=unbekannt) für einen Signaturtreffer, oder None wenn ungültig."""
    if kind == "isobmff":
        start -= 4
        if start < 0 or struct.unpack_from(">I", b, start)[0] < 8:
            return None
        if bytes(b[start + 8:start + 12]) in (b"jp2 ", b"jpx ", b"jpm ", b"mjp2"):
            return None  # JPEG 2000: eigener ftyp-Kasten hinter der Kennung (Offset 12), kein Video (TB1d3)
    if kind == "jpeg" and (start + 3 >= limit or b[start + 3] not in _JPEG_4TH):
        return None
    if kind == "riff" and bytes(b[start + 8:start + 12]) not in (b"WAVE", b"AVI ", b"WEBP"):
        return None
    if kind == "pe":
        if start + 0x40 > limit:
            return None
        off = struct.unpack_from("<I", b, start + 0x3C)[0]
        if not (0x40 <= off < 4096) or bytes(b[start + off:start + off + 4]) != b"PE\x00\x00":
            return None
        return start, None
    if kind == "zip":
        if start + 30 > limit:
            return None
        ver, _flags, method = struct.unpack_from("<HHH", b, start + 4)
        name_len = struct.unpack_from("<H", b, start + 26)[0]
        if (ver & 0xFF) > 63 or method not in _ZIP_METHODS or not 0 < name_len <= 1024:
            return None  # Zufallstreffer „PK\3\4“, z. B. in komprimierten Videodaten
        return start, formats.zip_end(b, start, limit)
    if kind in _VALIDATE:
        try:
            if not _VALIDATE[kind](b, start, limit):
                return None
        except (struct.error, IndexError):
            return None
        return start, None
    parser = _PARSE.get(kind)
    if parser is None:
        return start, None
    try:
        p = parser(b, start, limit)
    except (formats.ParseError, struct.error, IndexError, ValueError):
        return None
    if p.end is None or p.end - start < 16:
        return None
    return start, p.end


def scan_embedded(b, size: int, main_kind: str, main_end: int | None, limit: int,
                  skip: list[tuple[int, int]] | None = None, *, count: bool = False) -> tuple[list, int]:
    """Sucht eingebettete Dateien. Rückgabe: Liste (Beginn, Ende, Typ, Länge geschätzt?), Anzahl übersprungen.

    ``skip``: Bereiche (Beginn, Ende) mit bekannten Vorschaubildern, die keine versteckten Dateien sind. ``count``: Fortschritt melden.
    """
    skip = skip or []
    found: list[tuple[int, int, str, bool]] = []
    skipped = 0
    covered_until = 0
    scan_limit = min(size, limit)
    zip_main = main_kind in formats.ZIP_KINDS
    counted = 0
    for m in _SIG_RE.finditer(b, 0, scan_limit):
        kind = _SIG_KIND[m.group()]
        pos = m.start()
        if count and pos - counted >= 1 << 24:
            progress.advance(pos - counted)
            counted = pos
        if pos == 0 or (kind == "isobmff" and pos == 4):
            continue  # die Datei selbst
        if pos < covered_until:
            continue  # liegt in einer schon gefundenen eingebetteten Datei → findet die Rekursion
        if zip_main and kind == "zip" and (main_end is None or pos < main_end):
            continue  # ZIP-Einträge des Archivs selbst
        if any(a <= pos < e for a, e in skip):
            continue  # bekanntes Vorschaubild (EXIF, C2PA): ExifTool zieht es selbst heraus
        if len(found) >= MAX_EMBEDDED:
            skipped += 1
            continue
        cand = _candidate(b, pos, kind, size)
        if cand is None:
            continue
        start, end = cand
        found.append((start, end if end is not None else -1, kind, end is None))
        if end is not None:
            covered_until = end
    if count:
        progress.advance(scan_limit - counted)
    # Unbekannte Längen: bis zum nächsten Treffer bzw. Dateiende
    out = []
    for i, (start, end, kind, est) in enumerate(found):
        if est:
            nxt = found[i + 1][0] if i + 1 < len(found) else size
            end = min(nxt, start + EST_CAP)
        out.append((start, end, kind, est))
    return out, skipped


# Allgemeine Endungen, die zu einem genaueren Inhaltstyp passen
_ALSO_OK = {"geojson": (".json",), "gpx": (".xml",), "kml": (".xml",), "dae": (".xml",)}


class Signatures:
    name = "Signaturen"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return True

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        k = f.kind
        r.add(GROUP_TYPE, "Erkannt am Inhalt", k.label, key=k.kind)
        r.add(GROUP_TYPE, "MIME-Typ", k.mime)
        match = k.extension_matches(f.display_name)
        ext = Path(f.display_name).suffix
        if match is False and ext.lower() in _ALSO_OK.get(k.kind, ()):
            match = True  # z. B. GeoJSON/TopoJSON als .json: übliche allgemeine Endung
        if match is False and k.kind in ("gzip", "zstd") and ext.lower() == ".blend":
            r.add(GROUP_TYPE, "Endung", f"{ext} passt (komprimierte Blender-Datei; Inhalt siehe eingebettete Datei)")
        elif match is False and ext:
            expected = ", ".join("." + e for e in k.extensions[:5])
            r.add(GROUP_TYPE, "Endung", f"{ext} passt nicht (erwartet {expected})", risk=RISK_WARN)
            r.warnings.append(f"Endung {ext} passt nicht zum Inhalt ({k.label})")
        elif match:
            r.add(GROUP_TYPE, "Endung", f"{ext} passt")
        elif k.kind == "unknown" and f.size > 0 and ext:
            claimed = next((c for c in K.values() if ext.lower().lstrip(".") in c.extensions), None)
            if claimed is not None:  # z. B. „.wav“ ohne RIFF-Kopf: abgeschnitten, beschädigt oder Rohdaten
                r.add(GROUP_TYPE, "Endung", f"{ext} passt nicht: Inhalt ist kein {claimed.label} (Kopf fehlt)",
                      risk=RISK_WARN, note="beschädigt, abgeschnitten, Rohdaten oder absichtlich umbenannt")
                r.warnings.append(f"Endung {ext} passt nicht zum Inhalt (kein {claimed.label})")

        parsed = f.parsed
        if parsed is not None:
            r.add(GROUP_TYPE, "Format laut Struktur", parsed.format)

        if f.size == 0:
            return r
        limit = ctx.options.limits.max_scan_bytes
        data = f.data
        main_end = parsed.end if parsed else None
        skip = known_previews(f.exif, parsed)
        if f.size >= 92 and bytes(data[:16]) == b"FUJIFILMCCD-RAW ":  # Fujifilm-RAF: Kopf nennt die Kamera-Vorschau
            jpg_at, jpg_len = struct.unpack_from(">II", data, 84)
            skip.append((jpg_at, jpg_at + jpg_len))
        embedded, skipped = scan_embedded(data, f.size, k.kind, main_end, limit, skip, count=f.is_top)
        if f.size > limit:
            r.add(GROUP_EMBEDDED, "Hinweis", f"Nur die ersten {human_size(limit)} durchsucht")

        # Bekannte Zusatzteile (MPF-Bilder, Google-Container: Gain-Map, Tiefenkarte, Bewegungsfoto)
        extras = sorted(parsed.extras) if parsed else []
        if extras:
            embedded = [e for e in embedded if not any(a <= e[0] < a + n for a, n, _ in extras)]
            for a, n, label in extras:
                sensitive = any(w in label for w in _SENSITIVE_EXTRAS)
                r.add(GROUP_EXTRAS, label, f"{human_size(n)} ab 0x{a:X}", key=f"{a}:{n}",
                      risk=RISK_WARN if sensitive else RISK_INFO,
                      note=_SENSITIVE_EXTRAS.get(next((w for w in _SENSITIVE_EXTRAS if w in label), ""), "")
                      or "gehört zum Bild (z. B. für HDR-Anzeige oder Porträt-Effekt)")
                if sensitive:
                    r.warnings.append(f"{label.split(': ', 1)[-1]} im Bild enthalten")
                ext = "mp4" if "Video" in label else "jpg"
                short = label.split(": ", 1)[-1].split(" (")[0]
                r.children.append(EmbeddedItem(f"{short}.{ext}", "Zusatzteil (MPF/XMP)", n, offset=a))

        # Angehängte Daten nach dem regulären Ende
        uncovered = _uncovered(main_end, f.size, extras) if main_end is not None else []
        only_extras = bool(extras) and all(n <= 64 or not bytes(data[a:a + min(n, 1 << 20)]).strip(b"\x00")
                                           for a, n in uncovered)
        if main_end is not None and main_end < f.size and only_extras:
            r.add(GROUP_APPENDED, "Nach dem Dateiende", f"{human_size(f.size - main_end)} ab 0x{main_end:X}: "
                  "Zusatzteile des Bildes (siehe oben)", note="gehören zum Format, keine versteckte fremde Datei")
        elif main_end is not None and main_end < f.size:
            extra = f.size - main_end
            tail = bytes(data[main_end:main_end + min(extra, 1024 * 1024)])
            if not tail.strip(b"\x00") and extra <= 1024 * 1024:
                r.add(GROUP_APPENDED, "Füllbytes", f"{extra} Nullbytes nach dem Dateiende (harmlos)")
            else:
                what = next((_label(kd) for s, _, kd, _ in embedded if main_end <= s < main_end + 64), None)
                if what is None and bytes(data[f.size - 4:f.size]) == b"SEFT":
                    what = "Samsung-Trailer (z. B. Kamera-Infos, Bewegungsfoto)"
                if what is None:
                    what = "unbekannte Daten"
                r.add(GROUP_APPENDED, "Nach dem Dateiende", f"{human_size(extra)} ab 0x{main_end:X}: {what}",
                      risk=RISK_WARN, note="z. B. Bewegungsfoto, Tiefenkarte, Hersteller-Trailer oder versteckte Datei")
                r.add(GROUP_APPENDED, "Anfang (hex)", tail[:32].hex(" "))
                r.warnings.append(f"{human_size(extra)} Daten nach dem regulären Dateiende ({what})")
                if not any(main_end <= s < main_end + 64 for s, _, _, _ in embedded):
                    r.children.append(EmbeddedItem("angehängte Daten.bin", "nach dem Dateiende", extra,
                                                   offset=main_end))

        for start, end, kind, est in embedded:
            length = end - start
            note = "Länge geschätzt (bis zum nächsten Fund/Dateiende, höchstens 16 MB)" if est else ""
            r.add(GROUP_EMBEDDED, f"0x{start:X}", f"{_label(kind)}, {human_size(length)}", note=note,
                  key=f"{start}:{length}")
            r.children.append(EmbeddedItem(f"eingebettet_0x{start:X}.{_EXT.get(kind, 'bin')}", "Signatursuche",
                                           length, offset=start, note=note))
        if skipped:
            r.add(GROUP_EMBEDDED, "Weitere Treffer", f"{skipped} weitere Signaturen nicht ausgewertet (Limit)")
        if embedded:
            r.warnings.append(f"{len(embedded)} eingebettete Datei(en) per Signatur gefunden")
        return r
