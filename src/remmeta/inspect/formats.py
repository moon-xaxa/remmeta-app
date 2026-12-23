"""Struktur-Parser für häufige Formate: Blöcke mit Offsets, reguläres Dateiende, gefundene Texte.

Alle Parser arbeiten auf einem Puffer (bytes oder mmap) ab ``start`` bis ``limit`` und lesen nie über
``limit`` hinaus. Sie werfen ``ParseError`` nur, wenn schon der Kopf nicht passt; bei abgeschnittenen oder
beschädigten Daten liefern sie das Gelesene mit ``end=None`` und einer Notiz.
"""

from __future__ import annotations

import datetime as dt
import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field

MAX_BLOCKS = 4000
MAX_TEXT = 4000


class ParseError(ValueError):
    pass


@dataclass
class Block:
    name: str
    offset: int
    size: int
    info: str = ""
    children: list[Block] = field(default_factory=list)
    count: int = 1  # zusammengefasste gleichartige Blöcke


@dataclass
class Parsed:
    format: str
    blocks: list[Block]
    end: int | None  # Offset direkt nach dem regulären Dateiende; None = unbekannt/abgeschnitten
    notes: list[str] = field(default_factory=list)
    texts: list[tuple[str, str]] = field(default_factory=list)  # (Bezeichnung, Text) aus der Struktur
    warnings: list[str] = field(default_factory=list)
    # Bekannte Zusatzteile (Offset, Länge, Bezeichnung), z. B. MPF-Bilder oder Bewegungsfoto nach dem JPEG-Ende
    extras: list[tuple[int, int, str]] = field(default_factory=list)
    info: dict[str, str] = field(default_factory=dict)  # Eckdaten für Spezial-Analysen (z. B. MP3-Encoder)


class _Budget:
    def __init__(self) -> None:
        self.n = 0

    def take(self) -> bool:
        self.n += 1
        return self.n <= MAX_BLOCKS


def _u16be(b, o): return struct.unpack_from(">H", b, o)[0]
def _u32be(b, o): return struct.unpack_from(">I", b, o)[0]
def _u64be(b, o): return struct.unpack_from(">Q", b, o)[0]
def _u16le(b, o): return struct.unpack_from("<H", b, o)[0]
def _u32le(b, o): return struct.unpack_from("<I", b, o)[0]


def _text(raw: bytes, enc: str = "utf-8") -> str:
    s = raw.split(b"\x00")[0] if enc != "utf-16" else raw
    return s.decode(enc, "replace").strip()[:MAX_TEXT]


def _printable4(t: bytes) -> bool:
    return len(t) == 4 and all(32 <= c < 127 or c == 0xA9 for c in t)


def merge_blocks(blocks: list[Block]) -> list[Block]:
    """Fasst aufeinanderfolgende gleichnamige Blöcke ohne Zusatzinfo zusammen (z. B. 300 × IDAT)."""
    out: list[Block] = []
    for blk in blocks:
        blk.children = merge_blocks(blk.children)
        prev = out[-1] if out else None
        if prev and prev.name == blk.name and not prev.info and not blk.info and not prev.children \
                and not blk.children and prev.offset + prev.size == blk.offset:
            prev.size += blk.size
            prev.count += blk.count
        else:
            out.append(blk)
    return out


# --- PNG ------------------------------------------------------------------------------------

PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_INFO = {
    b"eXIf": "EXIF-Daten", b"iCCP": "ICC-Farbprofil", b"tIME": "Änderungszeit", b"caBX": "C2PA/Content Credentials",
    b"acTL": "Animation (APNG)", b"pHYs": "Auflösung", b"sRGB": "sRGB", b"gAMA": "Gamma", b"cHRM": "Farbwerte",
    b"PLTE": "Palette", b"tRNS": "Transparenz", b"bKGD": "Hintergrundfarbe", b"vpAg": "Seitengröße",
    b"orNT": "Ausrichtung", b"cICP": "Farbraum (HDR)", b"mkBF": "Fireworks-Daten", b"mkTS": "Fireworks-Daten",
    b"prVW": "Vorschaubild", b"meTa": "Metadaten (privat)", b"iDOT": "Apple-Daten (iDOT)",
}


def parse_png(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 8]) != PNG_SIG:
        raise ParseError("keine PNG-Signatur")
    res = Parsed("PNG", [Block("Signatur", start, 8)], None)
    pos = start + 8
    while pos + 12 <= limit:
        length = _u32be(b, pos)
        ctype = bytes(b[pos + 4:pos + 8])
        if not ctype.isalpha() or length > limit - pos - 12:
            res.notes.append(f"Beschädigter Chunk bei 0x{pos:X}")
            break
        d = pos + 8
        info = _PNG_INFO.get(ctype, "")
        if ctype == b"IHDR" and length >= 13:
            w, h, bd, ct = struct.unpack_from(">IIBB", b, d)
            colors = {0: "Graustufen", 2: "RGB", 3: "Palette", 4: "Graustufen+Alpha", 6: "RGBA"}.get(ct, str(ct))
            info = f"{w} × {h}, {bd} Bit, {colors}"
        elif ctype in (b"tEXt", b"zTXt", b"iTXt"):
            raw = bytes(b[d:d + min(length, 4 * 1024 * 1024)])
            key, _, rest = raw.partition(b"\x00")
            keyword = key.decode("latin-1")
            value = ""
            try:
                if ctype == b"tEXt":
                    value = rest.decode("latin-1")
                elif ctype == b"zTXt":
                    value = zlib.decompressobj().decompress(rest[1:], 4 * 1024 * 1024).decode("latin-1")
                else:
                    comp, _method = rest[0], rest[1]
                    lang, _, rest2 = rest[2:].partition(b"\x00")
                    _trans, _, txt = rest2.partition(b"\x00")
                    if comp:
                        txt = zlib.decompressobj().decompress(txt, 4 * 1024 * 1024)
                    value = txt.decode("utf-8", "replace")
            except (zlib.error, IndexError):
                value = "(nicht lesbar)"
            info = f"„{keyword}“"
            res.texts.append((f"PNG-Text „{keyword}“", value[:MAX_TEXT]))
        elif ctype == b"tIME" and length >= 7:
            y, mo, dd, hh, mi, ss = struct.unpack_from(">HBBBBB", b, d)
            info = f"Änderungszeit {y:04d}-{mo:02d}-{dd:02d} {hh:02d}:{mi:02d}:{ss:02d} UTC"
        elif ctype == b"iCCP":
            info = f"ICC-Farbprofil „{_text(bytes(b[d:d + min(length, 80)]), 'latin-1')}“"
        res.blocks.append(Block(ctype.decode("latin-1"), pos, length + 12, info))
        pos += length + 12
        if ctype == b"IEND":
            res.end = pos
            break
    if res.end is None:
        res.notes.append("IEND fehlt – Datei abgeschnitten?")
    res.blocks = merge_blocks(res.blocks)
    return res


# --- JPEG -----------------------------------------------------------------------------------

_SOF = {0xC0: "Baseline", 0xC1: "Extended", 0xC2: "Progressiv", 0xC3: "Verlustfrei", 0xC5: "Differentiell",
        0xC6: "Diff. progressiv", 0xC7: "Diff. verlustfrei", 0xC9: "Arithmetisch", 0xCA: "Arithm. progressiv",
        0xCB: "Arithm. verlustfrei"}


def _jpeg_segment(marker: int, head: bytes) -> tuple[str, str]:
    if 0xE0 <= marker <= 0xEF:
        n = marker - 0xE0
        ident = {
            b"JFIF\x00": "JFIF", b"JFXX\x00": "JFIF-Vorschaubild", b"Exif\x00": "EXIF", b"AVI1": "AVI1",
            b"http://ns.adobe.com/xap/1.0/\x00": "XMP", b"http://ns.adobe.com/xmp/extension/": "XMP-Erweiterung",
            b"ICC_PROFILE": "ICC-Farbprofil", b"MPF\x00": "MPF (Mehrbild: Tiefenkarte/Gain-Map/Vorschau)",
            b"FPXR": "FlashPix", b"Photoshop 3.0": "Photoshop/IPTC", b"Adobe": "Adobe", b"Ducky": "Ducky (Photoshop)",
            b"JP": "JUMBF/C2PA", b"HDR_RI": "HDR", b"urn:iso:std:iso:ts:21496": "ISO-Gain-Map",
        }
        for k, v in ident.items():
            if head.startswith(k):
                return f"APP{n}", v
        name = head[:20].split(b"\x00")[0]
        # nur lesbare Kennungen zeigen (Samsung schreibt Binärdaten ohne Namen, sonst Zeichensalat im Bericht)
        ok = name and all(32 <= c < 127 for c in name)
        return f"APP{n}", name.decode("ascii").strip() if ok else ""
    if marker in _SOF:
        if len(head) >= 5:
            h, w = struct.unpack_from(">HH", head, 1)
            return f"SOF{marker - 0xC0}", f"{_SOF[marker]}, {w} × {h}"
        return f"SOF{marker - 0xC0}", _SOF[marker]
    return {0xC4: ("DHT", "Huffman-Tabellen"), 0xDB: ("DQT", "Quantisierungstabellen"),
            0xDD: ("DRI", ""), 0xDA: ("SOS", "Scan-Beginn"), 0xFE: ("COM", "Kommentar"),
            0xCC: ("DAC", "")}.get(marker, (f"Marker 0x{marker:02X}", ""))


def parse_jpeg(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 3]) != b"\xff\xd8\xff":
        raise ParseError("keine JPEG-Signatur")
    res = Parsed("JPEG", [Block("SOI", start, 2)], None)
    pos = start + 2
    seen_sof = False
    xmp: list[bytes] = []
    budget = _Budget()
    while pos < limit and budget.take():
        if b[pos] != 0xFF:
            res.notes.append(f"Unerwartete Daten bei 0x{pos:X}")
            break
        while pos < limit and b[pos] == 0xFF:
            pos += 1
        if pos >= limit:
            break
        marker = b[pos]
        mstart = pos - 1
        pos += 1
        if marker == 0xD9:
            res.blocks.append(Block("EOI", mstart, 2))
            res.end = pos
            break
        if 0xD0 <= marker <= 0xD7 or marker in (0x01, 0xD8):
            continue
        if pos + 2 > limit:
            break
        seglen = _u16be(b, pos)
        seg_end = pos + seglen
        if seglen < 2 or seg_end > limit:
            res.notes.append(f"Segment bei 0x{mstart:X} abgeschnitten")
            break
        head = bytes(b[pos + 2:pos + 2 + min(seglen - 2, 64)])
        name, info = _jpeg_segment(marker, head)
        if marker == 0xFE:
            txt = bytes(b[pos + 2:seg_end]).decode("utf-8", "replace").strip("\x00 ")
            res.texts.append(("JPEG-Kommentar", txt[:MAX_TEXT]))
            info = f"Kommentar „{txt[:60]}“" if txt else f"Kommentar leer ({seglen - 2} B Füllbytes)"
        if marker in _SOF:
            seen_sof = True
        if marker == 0xE2 and head.startswith(b"MPF\x00"):
            try:
                _jpeg_mpf(b, pos + 6, seg_end, start, limit, res)
            except (struct.error, IndexError):
                res.notes.append("MPF-Verzeichnis beschädigt")
        elif marker == 0xE1 and head.startswith(b"http://ns.adobe.com/xap/1.0/\x00") and len(xmp) < 4:
            xmp.append(bytes(b[pos + 31:min(seg_end, pos + 31 + 1024 * 1024)]))
        res.blocks.append(Block(name, mstart, seg_end - mstart, info))
        pos = seg_end
        if marker == 0xDA:
            scan_start = pos
            while True:
                pos = b.find(b"\xff", pos, limit)
                if pos < 0 or pos + 1 >= limit:
                    pos = -1
                    break
                nxt = b[pos + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    pos += 2
                elif nxt == 0xFF:
                    pos += 1
                else:
                    break
            if pos < 0:
                res.blocks.append(Block("Bilddaten", scan_start, limit - scan_start))
                res.notes.append("Bilddaten ohne Ende (EOI fehlt) – Datei abgeschnitten?")
                break
            res.blocks.append(Block("Bilddaten", scan_start, pos - scan_start))
    if res.end is not None and not seen_sof:
        res.end = None  # ohne Bildkopf kein gültiges JPEG (wichtig für die Signatursuche)
        res.notes.append("Kein Bildkopf (SOF) gefunden")
    if xmp and start == 0 and res.end is not None:
        _jpeg_xmp_container(b"".join(xmp).decode("utf-8", "replace"), b, res.end, limit, res)
    res.blocks = merge_blocks(res.blocks)
    return res


_MPF_TYPES = {0x030000: "Hauptbild", 0x010001: "Großes Vorschaubild (VGA)", 0x010002: "Großes Vorschaubild (Full HD)",
              0x010003: "Großes Vorschaubild (4K)", 0x020001: "Panorama-Teilbild",
              0x020002: "Stereo-/Tiefenbild (Disparität)", 0x020003: "Mehrwinkel-Bild",
              0x000000: "Zusatzbild (meist HDR-Gain-Map oder Tiefenkarte)"}


def mpf_type_label(code: int) -> str:
    return _MPF_TYPES.get(code, f"Bildart 0x{code:06X}")


def _jpeg_mpf(b, t: int, seg_end: int, start: int, limit: int, res: Parsed) -> None:
    """MPF-Verzeichnis (CIPA DC-007): Lage und Art der weiteren Bilder. ``t`` = Beginn des TIFF-Kopfs."""
    bo = bytes(b[t:t + 2])
    e = "<" if bo == b"II" else ">" if bo == b"MM" else None
    if e is None:
        return
    ifd = t + struct.unpack_from(e + "I", b, t + 4)[0]
    n = struct.unpack_from(e + "H", b, ifd)[0]
    for i in range(min(n, 64)):
        ent = ifd + 2 + 12 * i
        if ent + 12 > seg_end:
            break
        tag, _typ, cnt, val = struct.unpack_from(e + "HHII", b, ent)
        if tag != 0xB002:
            continue
        off = t + val if cnt > 4 else ent + 8
        for k in range(min(cnt // 16, 32)):
            q = off + 16 * k
            if q + 16 > seg_end:
                break
            attr, size, offset = struct.unpack_from(e + "III", b, q)
            code = attr & 0xFFFFFF
            if offset == 0:
                continue  # Hauptbild (diese Datei)
            a = t + offset
            if a + size <= limit and size > 0:
                res.extras.append((a, size, f"MPF-Bild {k + 1}: {mpf_type_label(code)}"))


_GC_LABELS = {"GainMap": "HDR-Gain-Map", "Depth": "Tiefenkarte", "Confidence": "Tiefen-Konfidenzkarte",
              "MotionPhoto": "Bewegungsfoto (Video)", "Original": "Originalbild vor der Bearbeitung"}
_XMP_ATTR = re.compile(r'([\w:]+)\s*=\s*"([^"]*)"')


def _plausible_start(b, a: int, limit: int) -> bool:
    head = bytes(b[a:a + 12])
    return head[:3] == b"\xff\xd8\xff" or head[4:8] == b"ftyp" or head[:8] == PNG_SIG


def _jpeg_xmp_container(xmp: str, b, main_end: int, limit: int, res: Parsed) -> None:
    """Google-Container (Ultra HDR, Bewegungsfoto, Tiefe): Teile liegen in Reihenfolge am Dateiende."""
    items: list[tuple[str, int, int, str]] = []  # (Semantik, Länge, Padding, MIME)
    for m in re.finditer(r"Item:Semantic\s*=", xmp):
        lo, hi = xmp.rfind("<", 0, m.start()), xmp.find(">", m.end())
        attrs = dict(_XMP_ATTR.findall(xmp[lo:hi]))
        try:
            items.append((attrs.get("Item:Semantic", ""), int(attrs.get("Item:Length", "0") or 0),
                          int(attrs.get("Item:Padding", "0") or 0), attrs.get("Item:Mime", "")))
        except ValueError:
            continue
    found: list[tuple[int, int, str]] = []
    if items:
        end = limit
        for sem, length, _pad, mime in reversed(items[1:]):
            if length <= 0 or end - length < main_end:
                found = []
                break
            a = end - length
            label = _GC_LABELS.get(sem, sem or "Zusatzteil")
            found.append((a, length, f"Container: {label}" + (f" ({mime})" if mime else "")))
            end = a
        found.reverse()
    mv = re.search(r'MicroVideoOffset\s*=\s*"(\d+)"', xmp)
    if mv and not any("Bewegungsfoto" in x[2] for x in found):
        off = int(mv.group(1))
        if 0 < off <= limit - main_end:
            found.append((limit - off, off, "Container: Bewegungsfoto (Video)"))
    for a, length, label in found:
        if _plausible_start(b, a, limit):
            res.extras.append((a, length, label))
        else:
            res.notes.append(f"{label} laut XMP angekündigt, aber nicht an der erwarteten Stelle")


# --- GIF ------------------------------------------------------------------------------------

def _gif_subblocks(b, pos: int, limit: int, collect: bool) -> tuple[bytes, int]:
    data = bytearray()
    while True:
        if pos >= limit:
            raise IndexError("abgeschnitten")
        n = b[pos]
        pos += 1
        if n == 0:
            return bytes(data), pos
        if pos + n > limit:
            raise IndexError("abgeschnitten")
        if collect and len(data) < 1024 * 1024:
            data += b[pos:pos + n]
        pos += n


def parse_gif(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 6]) not in (b"GIF87a", b"GIF89a") or limit - start < 13:
        raise ParseError("keine GIF-Signatur")
    w, h, flags = struct.unpack_from("<HHB", b, start + 6)
    res = Parsed("GIF", [Block("Kopf", start, 13, f"{w} × {h}")], None)
    pos = start + 13
    if flags & 0x80:
        n = 3 * (2 ** ((flags & 7) + 1))
        res.blocks.append(Block("Farbtabelle", pos, n))
        pos += n
    frames = 0
    budget = _Budget()
    try:
        while pos < limit:
            t = b[pos]
            if t == 0x3B:
                res.blocks.append(Block("Ende (Trailer)", pos, 1))
                res.end = pos + 1
                break
            if t == 0x21:
                label = b[pos + 1]
                bstart = pos
                data, pos = _gif_subblocks(b, pos + 2, limit, collect=label in (0xFE, 0xFF, 0x01))
                name = {0xF9: "Grafiksteuerung", 0xFE: "Kommentar", 0xFF: "Anwendung", 0x01: "Klartext"}.get(
                    label, f"Erweiterung 0x{label:02X}")
                info = ""
                if label == 0xFF:
                    info = data[:11].decode("latin-1")
                    if data.startswith(b"XMP DataXMP"):
                        info = "XMP-Metadaten"
                elif label == 0xFE:
                    txt = data.decode("latin-1").strip()
                    res.texts.append(("GIF-Kommentar", txt[:MAX_TEXT]))
                    info = f"„{txt[:60]}“"
                if budget.take():
                    res.blocks.append(Block(name, bstart, pos - bstart, info))
            elif t == 0x2C:
                bstart = pos
                iflags = b[pos + 9]
                pos += 10
                if iflags & 0x80:
                    pos += 3 * (2 ** ((iflags & 7) + 1))
                pos += 1
                _, pos = _gif_subblocks(b, pos, limit, collect=False)
                frames += 1
                if budget.take():
                    res.blocks.append(Block("Einzelbild", bstart, pos - bstart))
            else:
                res.notes.append(f"Unbekannter Block 0x{t:02X} bei 0x{pos:X}")
                break
    except (IndexError, struct.error):
        res.notes.append("GIF abgeschnitten")
    if frames > 1:
        res.notes.append(f"Animiert: {frames} Einzelbilder")
    res.blocks = merge_blocks(res.blocks)
    return res


# --- RIFF (WAV, AVI, WebP) --------------------------------------------------------------------

RIFF_INFO = {
    b"INAM": "Titel", b"IART": "Künstler", b"ICMT": "Kommentar", b"ICOP": "Copyright", b"ICRD": "Erstelldatum",
    b"ISFT": "Software", b"IENG": "Techniker", b"ITCH": "Bearbeiter", b"IKEY": "Stichwörter", b"ISBJ": "Thema",
    b"ISRC": "Quelle", b"IPRD": "Produkt/Album", b"IGNR": "Genre", b"ICMS": "Auftraggeber", b"IARL": "Archivort",
    b"ITRK": "Titelnummer", b"IPRT": "Teil", b"ILNG": "Sprache", b"ISMP": "SMPTE-Zeit", b"IDIT": "Aufnahmedatum",
}
_RIFF_CHUNK_INFO = {
    b"fmt ": "Audioformat", b"data": "Audiodaten", b"bext": "Broadcast-Extension (Urheber, Zeit)",
    b"iXML": "iXML (Aufnahmegerät)", b"_PMX": "XMP-Metadaten", b"id3 ": "ID3-Tags", b"ID3 ": "ID3-Tags",
    b"EXIF": "EXIF-Daten", b"XMP ": "XMP-Metadaten", b"ICCP": "ICC-Farbprofil", b"VP8 ": "Bilddaten (verlustbehaftet)",
    b"VP8L": "Bilddaten (verlustfrei)", b"VP8X": "Erweiterter Kopf", b"ANIM": "Animation", b"cue ": "Cue-Punkte",
    b"smpl": "Sampler", b"JUNK": "Füllbytes", b"strd": "Treiberdaten", b"idx1": "Index", b"ixds": "Index",
}


def _riff_chunks(b, pos: int, end: int, depth: int, res: Parsed, budget: _Budget) -> list[Block]:
    out: list[Block] = []
    while pos + 8 <= end and budget.take():
        cid = bytes(b[pos:pos + 4])
        csize = _u32le(b, pos + 4)
        if not _printable4(cid):
            res.notes.append(f"Beschädigter Chunk bei 0x{pos:X}")
            break
        cend = min(pos + 8 + csize, end)
        if cid == b"LIST" and csize >= 4:
            ltype = bytes(b[pos + 8:pos + 12])
            blk = Block(f"LIST {ltype.decode('latin-1')}", pos, 8 + csize)
            if ltype != b"movi" and depth < 4:
                blk.children = _riff_chunks(b, pos + 12, cend, depth + 1, res, budget)
            out.append(blk)
        else:
            info = _RIFF_CHUNK_INFO.get(cid, "")
            if cid in RIFF_INFO:
                txt = _text(bytes(b[pos + 8:pos + 8 + min(csize, MAX_TEXT)]), "latin-1")
                info = f"{RIFF_INFO[cid]}: „{txt[:60]}“"
                res.texts.append((f"RIFF {RIFF_INFO[cid]}", txt))
            elif cid == b"bext" and csize >= 346:
                d = pos + 8
                desc = _text(bytes(b[d:d + 256]), "latin-1")
                orig = _text(bytes(b[d + 256:d + 288]), "latin-1")
                ref = _text(bytes(b[d + 288:d + 320]), "latin-1")
                date = _text(bytes(b[d + 320:d + 338]), "latin-1")
                for label, v in (("Beschreibung", desc), ("Urheber", orig), ("Urheber-Referenz", ref), ("Datum", date)):
                    if v:
                        res.texts.append((f"BWF {label}", v))
            elif cid == b"iXML":
                res.texts.append(("iXML", _text(bytes(b[pos + 8:pos + 8 + min(csize, MAX_TEXT)]))))
            elif cid == b"fmt " and csize >= 16:
                fmt, ch, rate = struct.unpack_from("<HHI", b, pos + 8)
                bits = _u16le(b, pos + 22)
                info = f"Format {fmt}, {ch} Kanäle, {rate} Hz, {bits} Bit"
            out.append(Block(cid.decode("latin-1"), pos, 8 + csize, info))
        pos = pos + 8 + csize + (csize & 1)
    return out


def parse_riff(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 4]) not in (b"RIFF", b"RF64", b"BW64") or limit - start < 12:
        raise ParseError("keine RIFF-Signatur")
    size = _u32le(b, start + 4)
    form = bytes(b[start + 8:start + 12])
    if not _printable4(form):
        raise ParseError("ungültiger RIFF-Typ")
    res = Parsed(f"RIFF/{form.decode('latin-1').strip()}", [], None)
    end = start + 8 + size
    rf64 = bytes(b[start:start + 4]) != b"RIFF"
    if rf64:
        end = limit  # Größe steht im ds64-Chunk
    complete = end <= limit
    root = Block(f"RIFF {form.decode('latin-1')}", start, min(end, limit) - start)
    root.children = _riff_chunks(b, start + 12, min(end, limit), 0, res, _Budget())
    res.blocks = merge_blocks([root])
    if complete:
        res.end = end + (size & 1 if end + 1 <= limit and not rf64 and b[end:end + 1] == b"\x00" else 0)
    else:
        res.notes.append("RIFF-Größe größer als die Datei – abgeschnitten?")
    return res


# --- ISO-BMFF (MP4, MOV, M4A, HEIC, AVIF, 3GP, CR3) -------------------------------------------

_BMFF_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"edts", b"dinf", b"moof", b"traf",
                    b"mvex", b"mfra", b"iprp", b"ipco", b"meco", b"sinf", b"schi", b"tref", b"gmhd", b"tapt",
                    b"clip", b"matt", b"ilst", b"wave", b"trgr", b"grpl"}
_EPOCH_1904 = dt.datetime(1904, 1, 1, tzinfo=dt.UTC)
_UUIDS = {"be7acfcb97a942e89c71999491e3afac": "XMP-Metadaten", "0537cdab9d0c4431a72a2bd2e5d6f69c": "Canon-RAW",
          "85c0b687820f11e08111f4ce462b6a48": "Canon-Metadaten", "eaf42b5e1c984b88b9fbb7dc406e4d16": "Canon-Vorschau",
          "d8fec3d61b0e483c92975828877ec481": "C2PA/Content Credentials"}


def _bmff_time(secs: int) -> str:
    if secs == 0:
        return "0 (nicht gesetzt)"
    try:
        return (_EPOCH_1904 + dt.timedelta(seconds=secs)).strftime("%Y-%m-%d %H:%M:%S UTC")
    except OverflowError:
        return str(secs)


class _BmffState:
    def __init__(self) -> None:
        self.keys: list[str] = []
        self.budget = _Budget()
        self.handlers: list[str] = []


def _bmff_data_value(b, pos: int, end: int) -> str | None:
    """Wert aus einem 'data'-Kasten (iTunes-/QuickTime-Metadaten)."""
    if end - pos < 16 or bytes(b[pos + 4:pos + 8]) != b"data":
        return None
    size = min(_u32be(b, pos), end - pos)
    typ = _u32be(b, pos + 8) & 0xFFFFFF
    raw = bytes(b[pos + 16:pos + min(size, 16 + MAX_TEXT)])
    if typ in (1, 4):  # UTF-8 / UTF-16
        return raw.decode("utf-8" if typ == 1 else "utf-16-be", "replace").strip("\x00")
    if typ in (13, 14, 27):
        return f"(Bild, {size - 16} Bytes)"
    if typ in (21, 22) and len(raw) in (1, 2, 4, 8):
        return str(int.from_bytes(raw, "big", signed=typ == 21))
    return f"(Daten, {size - 16} Bytes)"


def _bmff_info(typ: bytes, b, d: int, end: int, parent: bytes, res: Parsed, st: _BmffState) -> str:
    try:
        if typ == b"ftyp" and end - d >= 8:
            brands = [bytes(b[i:i + 4]).decode("latin-1") for i in range(d + 8, min(end, d + 64) - 3, 4)]
            return f"Marke {bytes(b[d:d + 4]).decode('latin-1')}, kompatibel: {', '.join(brands)}"
        if typ in (b"mvhd", b"tkhd", b"mdhd") and end - d >= 12:
            v = b[d]
            ct, mt = (struct.unpack_from(">QQ", b, d + 4) if v == 1 else struct.unpack_from(">II", b, d + 4))
            if typ == b"mvhd":
                res.texts.append(("Erstellt (mvhd)", _bmff_time(ct)))
                res.texts.append(("Geändert (mvhd)", _bmff_time(mt)))
            return f"erstellt {_bmff_time(ct)}, geändert {_bmff_time(mt)}"
        if typ == b"hdlr" and end - d >= 24:
            ht = bytes(b[d + 8:d + 12]).decode("latin-1")
            name = _text(bytes(b[d + 24:min(end, d + 24 + 256)]))
            st.handlers.append(ht)
            if ht in ("meta", "mebx"):
                res.warnings.append("Metadaten-Spur vorhanden (kann z. B. Ort oder Live-Photo-ID enthalten)")
            return f"Typ {ht}" + (f", „{name}“" if name else "")
        if typ == b"stsd" and end - d >= 16:
            fmt = bytes(b[d + 12:d + 16])
            if fmt in (b"gpmd", b"camm", b"mebx", b"djmd", b"rtmd"):
                res.warnings.append(f"Datenspur „{fmt.decode('latin-1')}“ (Telemetrie/GPS/Gerätedaten möglich)")
            return f"Codec {fmt.decode('latin-1')}"
        if typ == b"keys" and end - d >= 8:
            n = _u32be(b, d + 4)
            p = d + 8
            for _ in range(min(n, 500)):
                if p + 8 > end:
                    break
                ks = _u32be(b, p)
                if ks < 8:
                    break
                st.keys.append(bytes(b[p + 8:p + ks]).decode("utf-8", "replace"))
                p += ks
            return f"{len(st.keys)} Schlüssel"
        if typ == b"uuid" and end - d >= 16:
            u = bytes(b[d:d + 16]).hex()
            return _UUIDS.get(u, f"UUID {u}")
        if typ[:1] == b"\xa9" and parent == b"udta" and end - d >= 4:
            n = _u16be(b, d)
            txt = bytes(b[d + 4:d + 4 + min(n, MAX_TEXT)]).decode("utf-8", "replace")
            label = typ.decode("latin-1")
            res.texts.append((f"QuickTime {label}", txt))
            return f"„{txt[:60]}“"
    except (struct.error, IndexError):
        return "(beschädigt)"
    return ""


def _bmff_boxes(b, pos: int, end: int, depth: int, parent: bytes, res: Parsed, st: _BmffState) -> list[Block]:
    out: list[Block] = []
    while pos + 8 <= end and st.budget.take():
        size = _u32be(b, pos)
        typ = bytes(b[pos + 4:pos + 8])
        hdr = 8
        if size == 1 and pos + 16 <= end:
            size, hdr = _u64be(b, pos + 8), 16
        elif size == 0:
            size = end - pos
        if size < hdr or not (_printable4(typ) or parent == b"ilst"):
            res.notes.append(f"Beschädigter Kasten bei 0x{pos:X}")
            res.end = None
            break
        truncated = pos + size > end
        if truncated:
            res.notes.append(f"Kasten „{typ.decode('latin-1')}“ bei 0x{pos:X} abgeschnitten")
            size = end - pos
        name = typ.decode("latin-1")
        info = _bmff_info(typ, b, pos + hdr, pos + size, parent, res, st)
        if parent == b"ilst":
            if not _printable4(typ) and st.keys:
                idx = int.from_bytes(typ, "big")
                if 1 <= idx <= len(st.keys):
                    name = st.keys[idx - 1]
            value = _bmff_data_value(b, pos + hdr, pos + size)
            if value is not None:
                info = f"„{value[:80]}“"
                res.texts.append((f"Metadaten {name}", value))
            out.append(Block(name, pos, size, info))
        else:
            blk = Block(name, pos, size, info)
            if depth < 10:
                if typ in _BMFF_CONTAINERS:
                    blk.children = _bmff_boxes(b, pos + hdr, pos + size, depth + 1, typ, res, st)
                elif typ == b"meta":
                    inner = pos + hdr
                    if inner + 4 <= pos + size and _u32be(b, inner) == 0:
                        inner += 4  # Full-Box (ISO); QuickTime-meta hat keine Versionsbytes
                    # Jede meta hat ihre eigene keys-Tabelle (iPhone-MOV: eine in der Spur, eine im moov)
                    outer_keys, st.keys = st.keys, []
                    blk.children = _bmff_boxes(b, inner, pos + size, depth + 1, typ, res, st)
                    st.keys = outer_keys
            out.append(blk)
        pos += size
        if truncated:
            break
    return out


def parse_isobmff(b, start: int, limit: int) -> Parsed:
    if limit - start < 8 or not _printable4(bytes(b[start + 4:start + 8])):
        raise ParseError("kein ISO-BMFF")
    res = Parsed("ISO-BMFF (MP4/MOV/HEIF)", [], None)
    st = _BmffState()
    blocks = _bmff_boxes(b, start, limit, 0, b"", res, st)
    if not blocks:
        raise ParseError("keine Kästen")
    res.blocks = merge_blocks(blocks)
    last = blocks[-1]
    if not any("abgeschnitten" in n or "Beschädigt" in n for n in res.notes):
        res.end = last.offset + last.size
    res.warnings = list(dict.fromkeys(res.warnings))
    return res


# --- Matroska / WebM (EBML) ---------------------------------------------------------------------

_EBML_NAMES = {
    0x1A45DFA3: "EBML-Kopf", 0x18538067: "Segment", 0x114D9B74: "SeekHead", 0x1549A966: "Info",
    0x1654AE6B: "Tracks", 0x1F43B675: "Cluster", 0x1C53BB6B: "Cues", 0x1941A469: "Anhänge (Attachments)",
    0x1043A770: "Kapitel", 0x1254C367: "Tags", 0xEC: "Void", 0xBF: "CRC-32",
}
_EBML_TEXT = {0x4282: "DocType", 0x4D80: "MuxingApp", 0x5741: "WritingApp", 0x7BA9: "Titel", 0x466E: "Anhang-Dateiname",
              0x4660: "Anhang-MIME", 0x467E: "Anhang-Beschreibung", 0x45A3: "Tag-Name", 0x4487: "Tag-Wert",
              0x536E: "Spurname", 0x86: "CodecID", 0x22B59C: "Sprache"}
_EBML_MASTER_SCAN = {0x1549A966, 0x1654AE6B, 0x1941A469, 0x1254C367, 0xAE, 0x61A7, 0x7373, 0x67C8, 0x1043A770}


def _ebml_vint(b, pos: int, limit: int, keep_marker: bool) -> tuple[int, int]:
    if pos >= limit:
        raise IndexError
    first = b[pos]
    length = 1
    mask = 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8 or pos + length > limit:
        raise IndexError
    value = first if keep_marker else first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | b[pos + i]
    unknown = not keep_marker and value == (1 << (7 * length)) - 1
    return (-1 if unknown else value), pos + length


def _ebml_elements(b, pos: int, end: int, depth: int, res: Parsed, budget: _Budget) -> list[Block]:
    out: list[Block] = []
    while pos < end and budget.take():
        try:
            eid, p = _ebml_vint(b, pos, end, True)
            size, p = _ebml_vint(b, p, end, False)
        except IndexError:
            res.notes.append(f"Beschädigtes Element bei 0x{pos:X}")
            res.end = None
            break
        dend = end if size < 0 else p + size
        if dend > end:
            res.notes.append(f"Element bei 0x{pos:X} abgeschnitten")
            res.end = None
            dend = end
        name = _EBML_NAMES.get(eid, _EBML_TEXT.get(eid, f"0x{eid:X}"))
        info = ""
        if eid in _EBML_TEXT:
            txt = bytes(b[p:min(dend, p + MAX_TEXT)]).decode("utf-8", "replace").strip("\x00")
            info = f"„{txt[:80]}“"
            if eid not in (0x86, 0x22B59C, 0x4660):
                res.texts.append((f"Matroska {_EBML_TEXT[eid]}", txt))
        elif eid == 0x4461 and dend - p == 8:
            ns = struct.unpack_from(">q", b, p)[0]
            when = dt.datetime(2001, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=ns // 1000)
            info = f"Erstellt {when:%Y-%m-%d %H:%M:%S} UTC"
            name = "DateUTC"
            res.texts.append(("Matroska Erstellzeit", f"{when:%Y-%m-%d %H:%M:%S} UTC"))
        elif eid == 0x465C:
            name, info = "Anhang-Daten", f"{dend - p} Bytes"
        blk = Block(name, pos, dend - pos, info)
        if depth < 6 and (eid in (0x1A45DFA3, 0x18538067) or eid in _EBML_MASTER_SCAN):
            blk.children = _ebml_elements(b, p, dend, depth + 1, res, budget)
        if eid in _EBML_NAMES or eid in _EBML_TEXT or depth < 2 or blk.children or info:
            out.append(blk)
        pos = dend
    return out


def parse_ebml(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 4]) != b"\x1a\x45\xdf\xa3":
        raise ParseError("kein EBML")
    res = Parsed("Matroska/WebM (EBML)", [], limit)
    res.blocks = merge_blocks(_ebml_elements(b, start, limit, 0, res, _Budget()))
    if res.end is not None and res.blocks:
        last = res.blocks[-1]
        res.end = last.offset + last.size
    if any(blk.name.startswith("Anhänge") for top in res.blocks for blk in [top, *top.children]):
        res.warnings.append("Eingebettete Anhänge (z. B. Schriften, Bilder)")
    return res


# --- ZIP --------------------------------------------------------------------------------------

ZIP_SYSTEMS = {0: "MS-DOS/Windows (FAT)", 3: "Unix (Linux/macOS)", 7: "Macintosh (klassisch)", 10: "Windows NTFS",
               11: "MVS", 14: "VFAT", 19: "macOS (OS X)"}
ZIP_METHODS = {0: "gespeichert", 8: "Deflate", 9: "Deflate64", 12: "bzip2", 14: "LZMA", 93: "Zstandard", 95: "xz",
               98: "PPMd", 99: "AES-verschlüsselt"}


def zip_end(b, start: int, limit: int) -> int | None:
    """Ende eines ZIP-Archivs (nach dem End-of-Central-Directory-Satz)."""
    pos = b.rfind(b"PK\x05\x06", max(start, limit - 65557), limit)
    if pos < 0 or pos + 22 > limit:
        return None
    end = pos + 22 + _u16le(b, pos + 20)
    return end if end <= limit else None


def _zip_extra(extra: bytes) -> list[str]:
    out = []
    p = 0
    while p + 4 <= len(extra):
        hid, n = struct.unpack_from("<HH", extra, p)
        data = extra[p + 4:p + 4 + n]
        if hid == 0x5455 and data:
            flags = data[0]
            if flags & 1 and len(data) >= 5:
                t = struct.unpack_from("<I", data, 1)[0]
                out.append(f"UT-Zeit {dt.datetime.fromtimestamp(t, dt.UTC):%Y-%m-%d %H:%M:%S} UTC")
            else:
                out.append("UT-Zeit")
        elif hid == 0x7875 and len(data) >= 3:
            try:
                us = data[1]
                uid = int.from_bytes(data[2:2 + us], "little")
                gs = data[2 + us]
                gid = int.from_bytes(data[3 + us:3 + us + gs], "little")
                out.append(f"Unix-UID {uid}, GID {gid}")
            except IndexError:
                out.append("Unix-UID")
        elif hid == 0x000A:
            out.append("NTFS-Zeiten")
        elif hid == 0x0001:
            out.append("ZIP64")
        elif hid == 0x7075:
            out.append("Unicode-Pfad")
        elif hid == 0x9901:
            out.append("AES")
        elif hid == 0xCAFE:
            out.append("JAR")
        else:
            out.append(f"Extra 0x{hid:04X}")
        p += 4 + n
    return out


def parse_zip(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 2]) != b"PK":
        raise ParseError("keine ZIP-Signatur")
    res = Parsed("ZIP", [], zip_end(b, start, limit))
    if start != 0 or limit != len(b):
        return res  # eingebettet: nur Länge bestimmen, Inhalt analysiert die Rekursion
    try:
        b.seek(0) if hasattr(b, "seek") else None
        import io

        fp = b if hasattr(b, "seek") else io.BytesIO(b)
        with zipfile.ZipFile(fp) as zf:
            infos = zf.infolist()
            mac_traces = 0
            for i, zi in enumerate(infos):
                extra = _zip_extra(zi.extra)
                if zi.filename.startswith("__MACOSX/") or "/._" in "/" + zi.filename or \
                        zi.filename.endswith(".DS_Store"):
                    mac_traces += 1
                if i < MAX_BLOCKS:
                    flags = []
                    if zi.flag_bits & 1:
                        flags.append("verschlüsselt")
                    info = (f"{zi.file_size} B, {ZIP_METHODS.get(zi.compress_type, zi.compress_type)}, "
                            f"{dt.datetime(*zi.date_time):%Y-%m-%d %H:%M:%S}"
                            + (f", {', '.join(extra)}" if extra else "") + (f", {', '.join(flags)}" if flags else "")
                            + (f", Kommentar „{zi.comment.decode('utf-8', 'replace')[:60]}“" if zi.comment else ""))
                    res.blocks.append(Block(zi.filename, zi.header_offset, zi.compress_size, info))
            if len(infos) > MAX_BLOCKS:
                res.notes.append(f"Nur die ersten {MAX_BLOCKS} von {len(infos)} Einträgen gelistet")
            res.notes.append(f"{len(infos)} Einträge")
            if mac_traces:
                res.warnings.append(f"macOS-Spuren im Archiv ({mac_traces} × __MACOSX, ._-Dateien oder .DS_Store)")
            # Zeitzone und Kommentare zeigt special/archive.py (ZIP-Archiv)
            first = min((zi.header_offset for zi in infos), default=0)
            if first > 0:
                res.warnings.append(f"{first} Bytes vor dem ZIP-Inhalt (vorangestellte Daten)")
    except (zipfile.BadZipFile, OSError, ValueError, struct.error, NotImplementedError) as e:
        res.notes.append(f"ZIP nicht vollständig lesbar: {e}")
    return res


# --- PDF (Überblick ohne Bibliothek; Details in special/pdf.py) ----------------------------------------------

_PDF_KEYS = {b"/JavaScript": "JavaScript", b"/JS": "JavaScript", b"/EmbeddedFile": "Eingebettete Datei",
             b"/Encrypt": "Verschlüsselung", b"/Sig": "Signatur", b"/AcroForm": "Formular", b"/PieceInfo":
             "PieceInfo (Programmdaten)", b"/Metadata": "XMP-Metadaten", b"/Launch": "Launch-Aktion",
             b"/OpenAction": "Aktion beim Öffnen", b"/RichMedia": "RichMedia", b"/XFA": "XFA-Formular"}


def parse_pdf(b, start: int, limit: int) -> Parsed:
    hdr = b.find(b"%PDF-", start, min(limit, start + 1024))
    if hdr < 0:
        raise ParseError("kein PDF-Kopf")
    version = bytes(b[hdr + 5:hdr + 8]).decode("latin-1", "replace")
    res = Parsed(f"PDF {version}", [Block("Kopf", hdr, 8, f"Version {version}")], None)
    eofs = []
    pos = hdr
    while len(eofs) < 2000:
        pos = b.find(b"%%EOF", pos, limit)
        if pos < 0:
            break
        e = pos + 5
        while e < limit and b[e] in (0x0D, 0x0A, 0x20, 0x00):
            e += 1
            if e - pos > 12:
                break
        eofs.append((pos, e))
        pos += 5
    prev = hdr
    for i, (p, e) in enumerate(eofs[:200]):
        res.blocks.append(Block(f"Speicherstand {i + 1}", prev, e - prev, f"endet mit %%EOF bei 0x{p:X}"))
        prev = e
    if eofs:
        res.end = eofs[-1][1]
    else:
        res.notes.append("Kein %%EOF – Datei abgeschnitten?")
    window = bytes(b[hdr:min(limit, hdr + 4096)])
    linearized = b"/Linearized" in window
    n_rev = len(eofs) - (1 if linearized and len(eofs) >= 2 else 0)
    if linearized:
        res.notes.append("Linearisiert (für das Web optimiert)")
    res.notes.append(f"{n_rev} Speicherstand/-stände")
    found = []
    scan = bytes(b[hdr:min(limit, hdr + 64 * 1024 * 1024)])
    for key, label in _PDF_KEYS.items():
        if re.search(re.escape(key) + rb"(?![A-Za-z])", scan) and label not in found:
            found.append(label)
    if found:
        res.notes.append("Enthält (im unkomprimierten Teil): " + ", ".join(found))
    # Warnungen dazu kommen aus der genauen Analyse (special/pdf.py), hier nur der Überblick
    objs = len(re.findall(rb"\d{1,10}\s+\d{1,5}\s+obj\b", scan))
    res.notes.append(f"{objs} Objekte (unkomprimiert sichtbar)")
    return res


# --- gzip, 7z ---------------------------------------------------------------------------------

_GZIP_OS = {0: "FAT (Windows/DOS)", 3: "Unix", 7: "Macintosh", 11: "NTFS (Windows)", 255: "unbekannt"}


def parse_gzip(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 3]) != b"\x1f\x8b\x08" or limit - start < 10:
        raise ParseError("kein gzip")
    flg = b[start + 3]
    mtime = _u32le(b, start + 4)
    os_ = b[start + 9]
    res = Parsed("gzip", [], None)
    pos = start + 10
    info = [f"Betriebssystem: {_GZIP_OS.get(os_, os_)}"]
    if mtime:
        when = dt.datetime.fromtimestamp(mtime, dt.UTC)
        info.append(f"Zeit {when:%Y-%m-%d %H:%M:%S} UTC")
    if flg & 4 and pos + 2 <= limit:
        pos += 2 + _u16le(b, pos)
    for bit, label in ((8, "Original-Dateiname"), (16, "Kommentar")):
        if flg & bit:
            e = b.find(b"\x00", pos, min(limit, pos + 4096))
            if e < 0:
                break
            txt = bytes(b[pos:e]).decode("latin-1")
            info.append(f"{label} „{txt[:80]}“")
            pos = e + 1
    res.blocks.append(Block("Kopf", start, pos - start, ", ".join(info)))
    res.blocks.append(Block("Komprimierte Daten", pos, limit - pos))
    return res


def parse_7z(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 6]) != b"7z\xbc\xaf\x27\x1c" or limit - start < 32:
        raise ParseError("kein 7z")
    off, size = struct.unpack_from("<QQ", b, start + 12)
    end = start + 32 + off + size
    res = Parsed("7-Zip", [Block("Kopf", start, 32, f"Version {b[start + 6]}.{b[start + 7]}")],
                 end if end <= limit else None)
    if res.end is None:
        res.notes.append("7z-Archiv abgeschnitten")
    return res


# --- MP3 (ID3v2, MPEG-Audio-Frames, Xing/LAME, APE, Lyrics3, ID3v1) ------------------------------

_MP3_BITRATES = {  # (MPEG-1?, Layer) -> kbit/s je Index
    (True, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (True, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (True, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (False, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (False, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (False, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_MP3_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
_MP3_MODES = ["Stereo", "Joint Stereo", "Zweikanal", "Mono"]
MAX_MP3_FRAMES = 3_000_000


def mp3_frame(b, pos: int, limit: int) -> dict | None:
    """Kopf eines MPEG-Audio-Frames oder None."""
    if pos + 4 > limit or b[pos] != 0xFF or (b[pos + 1] & 0xE0) != 0xE0:
        return None
    h = _u32be(b, pos)
    ver = (h >> 19) & 3  # 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5
    layer = 4 - ((h >> 17) & 3)
    br_i, sr_i = (h >> 12) & 15, (h >> 10) & 3
    if ver == 1 or layer == 4 or br_i in (0, 15) or sr_i == 3:
        return None
    mpeg1 = ver == 3
    br = _MP3_BITRATES[(mpeg1, layer)][br_i] * 1000
    sr = _MP3_RATES[ver][sr_i]
    pad = (h >> 9) & 1
    if layer == 1:
        length = (12 * br // sr + pad) * 4
    elif layer == 3 and not mpeg1:
        length = 72 * br // sr + pad
    else:
        length = 144 * br // sr + pad
    mode = (h >> 6) & 3
    return {"version": {3: "MPEG-1", 2: "MPEG-2", 0: "MPEG-2.5"}[ver], "layer": layer, "bitrate": br,
            "rate": sr, "mode": mode, "length": length, "mpeg1": mpeg1, "crc": not (h >> 16) & 1}


def _mp3_vbr_header(b, pos: int, fr: dict, limit: int, res: Parsed) -> str:
    side = (32 if fr["mode"] != 3 else 17) if fr["mpeg1"] else (17 if fr["mode"] != 3 else 9)
    x = pos + 4 + side
    tag = bytes(b[x:x + 4])
    if tag in (b"Xing", b"Info"):
        flags = _u32be(b, x + 4)
        q = x + 8
        frames = _u32be(b, q) if flags & 1 else None
        q += 4 if flags & 1 else 0
        q += 4 if flags & 2 else 0
        q += 100 if flags & 4 else 0
        q += 4 if flags & 8 else 0
        enc = bytes(b[q:q + 9])
        info = f"{'VBR' if tag == b'Xing' else 'CBR'}-Kopf „{tag.decode()}“" + (f", {frames} Frames" if frames else "")
        res.info["vbr"] = "VBR (variable Bitrate)" if tag == b"Xing" else "CBR (konstante Bitrate)"
        if enc[:4].isalpha() and all(32 <= c < 127 for c in enc):
            name = enc.decode("ascii").strip()
            res.info["encoder"] = name
            info += f", Encoder {name}"
            if name.startswith("LAME") and q + 36 <= limit:
                method = b[q + 9] & 15
                lowpass = b[q + 10] * 100
                res.info["lame_method"] = {1: "CBR", 2: "ABR", 3: "VBR (rh)", 4: "VBR (mtrh)", 5: "VBR (mt)",
                                           8: "CBR (2-Pass)", 9: "ABR (2-Pass)"}.get(method, str(method))
                if lowpass:
                    res.info["lame_lowpass"] = f"{lowpass} Hz"
        return info
    v = pos + 36
    if bytes(b[v:v + 4]) == b"VBRI":
        res.info["vbr"] = "VBR (variable Bitrate)"
        res.info["encoder"] = "Fraunhofer (VBRI-Kopf)"
        return "VBR-Kopf „VBRI“ (Fraunhofer-Encoder)"
    return ""


def _mp3_trailing_tags(b, start: int, size: int, res: Parsed) -> int:
    """Erkennt ID3v1/APE/Lyrics3 am Dateiende; gibt den Beginn dieser Tags zurück (sonst ``size``)."""
    end = size
    blocks: list[Block] = []
    for _ in range(4):
        if end - 128 >= start and bytes(b[end - 128:end - 125]) == b"TAG":
            blocks.append(Block("ID3v1", end - 128, 128, "Titel/Interpret/Kommentar am Dateiende"))
            end -= 128
            if end - 227 >= start and bytes(b[end - 227:end - 223]) == b"TAG+":
                blocks.append(Block("ID3v1 (erweitert)", end - 227, 227))
                end -= 227
            continue
        if end - 32 >= start and bytes(b[end - 32:end - 24]) == b"APETAGEX":
            ver, tsize, items, flags = struct.unpack_from("<IIII", b, end - 24)
            total = tsize + (32 if flags & 0x80000000 else 0)
            if 32 <= total <= end - start:
                blocks.append(Block("APE-Tag", end - total, total, f"Version {ver // 1000}, {items} Einträge"))
                end -= total
                continue
        if end - 15 >= start and bytes(b[end - 9:end]) == b"LYRICS200":
            try:
                n = int(bytes(b[end - 15:end - 9]))
            except ValueError:
                n = -1
            if 0 < n and end - 15 - n >= start and bytes(b[end - 15 - n:end - 15 - n + 11]) == b"LYRICSBEGIN":
                blocks.append(Block("Lyrics3v2", end - 15 - n, n + 15, "Liedtext-Tag"))
                end -= n + 15
                continue
        break
    res.blocks += reversed(blocks)
    return end


def parse_mp3(b, start: int, limit: int) -> Parsed:
    from .id3 import parse_id3v2

    res = Parsed("MP3 (MPEG-Audio)", [], None)
    pos = start
    while True:  # auch mehrere ID3v2-Tags hintereinander
        tag = parse_id3v2(b, pos, limit)
        if tag is None:
            break
        blk = Block(f"ID3v{tag.version}", pos, min(tag.size, limit - pos), f"{len(tag.frames)} Frames")
        blk.children = [Block(fr.id, fr.offset, fr.size, fr.label) for fr in tag.frames[:400]]
        res.blocks.append(blk)
        res.notes += tag.notes
        pos += tag.size
        if pos >= limit:
            break
    tail = Parsed("", [], None)
    tail_start = _mp3_trailing_tags(b, pos, limit, tail)
    # erster Frame (kleine Lücke erlaubt, z. B. Nullbytes nach dem Tag); muss von einem zweiten bestätigt werden
    first = None
    q = pos
    scan_to = min(tail_start, pos + 64 * 1024)
    while q < scan_to:
        q = b.find(b"\xff", q, scan_to)
        if q < 0:
            break
        fr = mp3_frame(b, q, tail_start)
        if fr and fr["length"] > 4 and (q + fr["length"] == tail_start or mp3_frame(b, q + fr["length"], tail_start)):
            first = (q, fr)
            break
        q += 1
    if first is None:
        if pos == start:
            raise ParseError("kein MPEG-Audio-Frame")
        res.notes.append("Keine MPEG-Audio-Frames gefunden")
        res.blocks += tail.blocks
        return res
    q, fr = first
    if q > pos:
        res.blocks.append(Block("Lücke" if bytes(b[pos:q]).strip(b"\x00") else "Füllbytes", pos, q - pos))
    res.info["format"] = f"{fr['version']} Layer {'I' * fr['layer']}, {fr['rate']} Hz, {_MP3_MODES[fr['mode']]}"
    vbr = _mp3_vbr_header(b, q, fr, tail_start, res)
    first_blk = Block("Erster Frame", q, fr["length"], f"{fr['bitrate'] // 1000} kbit/s" + (f"; {vbr}" if vbr else ""))
    frames_start, n = q, 0
    end: int | None = None
    while n < MAX_MP3_FRAMES:
        if q >= tail_start:
            end = limit
            break
        nf = mp3_frame(b, q, tail_start)
        if nf is None or nf["length"] <= 4:
            break
        q += nf["length"]
        n += 1
    audio = Block("Audio-Frames", frames_start, min(q, tail_start) - frames_start, f"{n} Frames, {res.info['format']}",
                  children=[first_blk])
    res.blocks.append(audio)
    if end is None and q < tail_start:
        rest = bytes(b[q:min(tail_start, q + 4096)])
        if tail_start - q <= 4096 and not rest.strip(b"\x00"):
            res.blocks.append(Block("Füllbytes", q, tail_start - q))
            end = limit
        elif tail_start - q < fr["length"] and rest[:1] == b"\xff":
            res.notes.append("Letzter Frame unvollständig")
            end = limit
        else:
            end = q  # danach folgen fremde Daten → werden als angehängt gemeldet
    res.blocks += tail.blocks
    res.end = end
    return res


# --- FLAC ------------------------------------------------------------------------------------

_FLAC_BLOCKS = {0: "STREAMINFO", 1: "PADDING", 2: "APPLICATION", 3: "SEEKTABLE", 4: "VORBIS_COMMENT",
                5: "CUESHEET", 6: "PICTURE"}
_FLAC_APPS = {b"riff": "RIFF-Fremddaten (WAV-Chunks)", b"aiff": "AIFF-Fremddaten", b"w64 ": "Wave64-Fremddaten",
              b"ATCH": "FlacFile", b"BSOL": "beSolo", b"BUGS": "Bugs Player", b"Cues": "GoldWave-Marker",
              b"Fica": "CUE Splitter", b"Ftol": "flac-tools", b"MOTB": "MOTB MetaCzar", b"MPSE": "MP3 Stream Editor",
              b"MuML": "MusicML", b"RIFF": "Sound Devices RIFF-Chunk", b"SFFL": "Sound Font FLAC", b"SONY": "Sony",
              b"SQEZ": "flacsqueeze", b"TtWv": "TwistedWave", b"UITS": "UITS (Kauf-Kennung)",
              b"xmcd": "xmcd (CD-Daten)"}


def parse_flac(b, start: int, limit: int) -> Parsed:
    from .id3 import parse_id3v2

    res = Parsed("FLAC", [], None)
    pos = start
    tag = parse_id3v2(b, pos, limit)
    if tag is not None:
        res.blocks.append(Block(f"ID3v{tag.version}", pos, tag.size, f"{len(tag.frames)} Frames (vor FLAC unüblich)"))
        pos += tag.size
    if bytes(b[pos:pos + 4]) != b"fLaC":
        raise ParseError("keine FLAC-Signatur")
    res.blocks.append(Block("Signatur", pos, 4))
    pos += 4
    budget = _Budget()
    while pos + 4 <= limit and budget.take():
        hdr = b[pos]
        last, typ = hdr & 0x80, hdr & 0x7F
        length = int.from_bytes(bytes(b[pos + 1:pos + 4]), "big")
        d = pos + 4
        if d + length > limit:
            res.notes.append(f"Metadatenblock bei 0x{pos:X} abgeschnitten")
            break
        name = _FLAC_BLOCKS.get(typ, f"Block {typ}")
        info = ""
        try:
            if typ == 0 and length >= 34:
                x = int.from_bytes(bytes(b[d + 10:d + 18]), "big")
                rate, ch, bps, total = x >> 44, ((x >> 41) & 7) + 1, ((x >> 36) & 31) + 1, x & 0xFFFFFFFFF
                md5 = bytes(b[d + 18:d + 34]).hex()
                info = f"{rate} Hz, {ch} Kanäle, {bps} Bit" + (f", {total / rate:.1f} s" if rate and total else "")
                res.info["md5"] = md5 if md5.strip("0") else ""
            elif typ == 2 and length >= 4:
                app = bytes(b[d:d + 4])
                info = f"Programm-ID „{app.decode('latin-1')}“ – {_FLAC_APPS.get(app, 'unbekannt')}"
            elif typ == 4 and length >= 4:
                vlen = _u32le(b, d)
                vendor = bytes(b[d + 4:d + 4 + min(vlen, 512)]).decode("utf-8", "replace")
                cnt = _u32le(b, d + 4 + vlen) if d + 8 + vlen <= d + length else 0
                info = f"Encoder „{vendor}“, {cnt} Einträge"
                res.info["encoder"] = vendor
            elif typ == 6 and length >= 32:
                ptype = _u32be(b, d)
                mlen = _u32be(b, d + 4)
                mime = bytes(b[d + 8:d + 8 + min(mlen, 64)]).decode("latin-1", "replace")
                info = f"Bild ({mime}, Bildart {ptype})"
        except (struct.error, IndexError):
            info = "(beschädigt)"
        res.blocks.append(Block(name, pos, 4 + length, info))
        pos = d + length
        if last:
            break
    if pos < limit:
        res.blocks.append(Block("Audio-Frames", pos, limit - pos))
    res.blocks = merge_blocks(res.blocks)
    return res  # Ende der Audiodaten lässt sich ohne Dekodieren nicht sicher bestimmen


# --- MIDI ------------------------------------------------------------------------------------

_MIDI_META = {0x01: "Text", 0x02: "Copyright", 0x03: "Spurname", 0x04: "Instrument", 0x05: "Liedtext",
              0x06: "Marker", 0x07: "Cue-Punkt", 0x08: "Programmname", 0x09: "Gerätename"}
_MIDI_MAKERS = {0x01: "Sequential", 0x04: "Moog", 0x07: "Kurzweil", 0x0F: "Ensoniq", 0x10: "Oberheim",
                0x18: "E-mu", 0x40: "Kawai", 0x41: "Roland", 0x42: "Korg", 0x43: "Yamaha", 0x44: "Casio",
                0x47: "Akai", 0x7D: "nicht kommerziell", 0x7E: "universell (Echtzeit-los)", 0x7F: "universell (Echtzeit)"}
MAX_MIDI_TEXTS = 300


def _vlq(b, pos: int, limit: int) -> tuple[int, int]:
    v = 0
    for _ in range(4):
        if pos >= limit:
            raise IndexError("abgeschnitten")
        c = b[pos]
        pos += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, pos
    raise ValueError("ungültige Längenangabe")


def _midi_track(b, d: int, end: int, idx: int, res: Parsed, makers: set[str]) -> str:
    pos, status, events, texts = d, 0, 0, 0
    while pos < end:
        _delta, pos = _vlq(b, pos, end)
        if pos >= end:
            break
        c = b[pos]
        if c >= 0x80:
            status = c
            pos += 1
        elif not status:
            raise ValueError("Laufstatus ohne vorheriges Ereignis")
        events += 1
        if status == 0xFF:
            mtype = b[pos]
            n, pos = _vlq(b, pos + 1, end)
            data = bytes(b[pos:min(pos + n, end)])
            pos += n
            status = 0  # Meta-Ereignisse setzen keinen Laufstatus
            if mtype in _MIDI_META and len(res.texts) < MAX_MIDI_TEXTS:
                txt = data.decode("utf-8", "replace") if _is_utf8(data) else data.decode("latin-1")
                txt = txt.strip("\x00").strip()
                if txt:
                    res.texts.append((f"MIDI {_MIDI_META[mtype]} (Spur {idx})", txt[:MAX_TEXT]))
                    texts += 1
            elif mtype == 0x7F and data:
                mid = data[0] if data[0] else (data[1] << 8 | data[2] if len(data) > 2 else 0)
                makers.add(_MIDI_MAKERS.get(mid, f"Hersteller 0x{mid:02X}"))
            elif mtype == 0x2F:
                break
        elif status in (0xF0, 0xF7):
            n, pos = _vlq(b, pos, end)
            if n and pos < end and status == 0xF0:
                makers.add(_MIDI_MAKERS.get(b[pos], f"Hersteller 0x{b[pos]:02X}"))
            pos += n
            status = 0
        else:
            pos += 1 if status & 0xF0 in (0xC0, 0xD0) else 2
    return f"{events} Ereignisse" + (f", {texts} Texte" if texts else "")


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def parse_midi(b, start: int, limit: int) -> Parsed:
    if bytes(b[start:start + 4]) != b"MThd" or limit - start < 14:
        raise ParseError("keine MIDI-Signatur")
    hlen = _u32be(b, start + 4)
    fmt_, ntrks, division = struct.unpack_from(">HHH", b, start + 8)
    timing = f"{division} Ticks/Viertel" if not division & 0x8000 else "SMPTE-Zeitbasis"
    res = Parsed("MIDI", [Block("MThd", start, 8 + hlen, f"Format {fmt_}, {ntrks} Spuren, {timing}")], None)
    pos = start + 8 + hlen
    makers: set[str] = set()
    idx = 0
    budget = _Budget()
    while pos + 8 <= limit and budget.take():
        cid = bytes(b[pos:pos + 4])
        n = _u32be(b, pos + 4)
        if not _printable4(cid):
            res.notes.append(f"Unbekannte Daten bei 0x{pos:X}")
            break
        if pos + 8 + n > limit:
            res.notes.append(f"Chunk „{cid.decode('latin-1')}“ abgeschnitten")
            res.blocks.append(Block(cid.decode("latin-1"), pos, limit - pos))
            pos = limit
            res.end = None
            break
        info = ""
        if cid == b"MTrk":
            idx += 1
            try:
                info = _midi_track(b, pos + 8, pos + 8 + n, idx, res, makers)
            except (IndexError, ValueError) as e:
                info = f"(beschädigt: {e})"
        res.blocks.append(Block(cid.decode("latin-1"), pos, 8 + n, info))
        pos += 8 + n
        res.end = pos
    if makers:
        res.texts.append(("MIDI Gerätedaten von", ", ".join(sorted(makers))))
    return res


# --- Verteiler --------------------------------------------------------------------------------

ZIP_KINDS = {"zip", "docx", "docm", "xlsx", "xlsm", "pptx", "pptm", "vsdx", "ooxml", "odt", "ods", "odp", "odg",
             "odf", "epub", "iwork", "jar", "apk", "ipa", "kmz", "3mf"}
PARSERS = {
    "png": parse_png, "jpeg": parse_jpeg, "gif": parse_gif, "webp": parse_riff, "wav": parse_riff,
    "avi": parse_riff, "mp4": parse_isobmff, "mov": parse_isobmff, "3gp": parse_isobmff, "m4a": parse_isobmff,
    "heic": parse_isobmff, "avif": parse_isobmff, "cr3": parse_isobmff, "mkv": parse_ebml, "webm": parse_ebml,
    "pdf": parse_pdf, "gzip": parse_gzip, "7z": parse_7z, "mp3": parse_mp3, "flac": parse_flac,
    "midi": parse_midi, **{k: parse_zip for k in ZIP_KINDS},
}


def parse_main(kind: str, b, size: int) -> Parsed | None:
    parser = PARSERS.get(kind)
    if parser is None:
        return None
    if kind == "jxl" and bytes(b[4:8]) != b"JXL ":
        return None
    return parser(b, 0, size)
