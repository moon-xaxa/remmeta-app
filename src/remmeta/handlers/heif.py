"""HEIF-Container (HEIC, AVIF) lesen: Einträge (Items), ihre Daten und Verweise.

Beim Bereinigen baut remmeta HEIF **nicht** selbst neu auf: Die Bilddaten werden über absolute Offsets (``iloc``)
adressiert, das Umschreiben übernimmt ExifTool. Dieses Modul prüft danach streng (Grundsatz 5):
- keine EXIF-/XMP-Einträge mehr,
- die kodierten Daten des Hauptbildes (bei Kachelbildern aller Kacheln) sind **Byte für Byte** gleich – das ersetzt
  den Pixelvergleich, für HEIC gibt es ohne GPL-Baustein keinen Decoder,
- nach dem letzten Kasten wird abgeschnitten.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field


class HeifError(ValueError):
    pass


@dataclass
class Item:
    type: str
    name: str = ""
    content_type: str = ""
    extents: list[tuple[int, int, int]] = field(default_factory=list)  # (Bauweise, Offset, Länge)
    length_fields: list[tuple[int, int]] = field(default_factory=list)  # (Position, Breite) der Längen in iloc
    name_span: tuple[int, int] = (0, 0)  # Lage des Namens in der Datei


@dataclass
class Heif:
    primary: int
    items: dict[int, Item]
    refs: dict[tuple[str, int], list[int]]  # (Verweisart, von) → [nach]
    idat: tuple[int, int] = (0, 0)  # Nutzdaten-Bereich des idat-Kastens
    end: int = 0  # Ende des letzten Kastens auf oberster Ebene

    def data(self, raw: bytes, item_id: int) -> bytes:
        out = bytearray()
        for method, off, length in self.items[item_id].extents:
            if method == 0:
                out += raw[off:off + length] if length else raw[off:]
            elif method == 1:
                start = self.idat[0] + off
                out += raw[start:start + length]
            else:
                raise HeifError("Item-Verweis als Datenquelle wird nicht unterstützt")
        return bytes(out)

    def image_ids(self) -> list[int]:
        """Hauptbild und – bei Kachelbildern – seine Kacheln."""
        return [self.primary, *self.refs.get(("dimg", self.primary), [])]

    def metadata_ids(self) -> list[int]:
        """EXIF-/XMP-Einträge mit Inhalt. ExifTool löscht sie nicht, sondern leert sie (alle Längen 0); solche leeren
        Hüllen zählen als entfernt."""
        return [i for i, it in self.items.items() if (it.type in ("Exif", "uri ") or (
                it.type == "mime" and ("xmp" in it.content_type.lower() or "xml" in it.content_type.lower())))
                and any(length for _m, _o, length in it.extents)]


def _boxes(data: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", data, pos)
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                raise HeifError("Kasten abgeschnitten")
            size, hdr = struct.unpack_from(">Q", data, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise HeifError(f"beschädigter Kasten bei Offset {pos}")
        yield typ, pos + hdr, pos + size
        pos += size


def _uint(data: bytes, pos: int, n: int) -> tuple[int, int]:
    if n == 0:
        return 0, pos
    if n not in (4, 8):
        raise HeifError("ungültige Feldbreite in iloc")
    return int.from_bytes(data[pos:pos + n], "big"), pos + n


def _iloc(data: bytes, p: int, items: dict[int, Item]) -> None:
    v = data[p]
    p += 4
    sizes = data[p], data[p + 1]
    off_n, len_n, base_n = sizes[0] >> 4, sizes[0] & 15, sizes[1] >> 4
    idx_n = sizes[1] & 15 if v in (1, 2) else 0
    p += 2
    count, p = (struct.unpack_from(">H", data, p)[0], p + 2) if v < 2 else (struct.unpack_from(">I", data, p)[0], p + 4)
    for _ in range(count):
        iid, p = (struct.unpack_from(">H", data, p)[0], p + 2) if v < 2 else (struct.unpack_from(">I", data, p)[0], p + 4)
        method = 0
        if v in (1, 2):
            method = struct.unpack_from(">H", data, p)[0] & 15
            p += 2
        p += 2  # data_reference_index
        base, p = _uint(data, p, base_n)
        ext_count = struct.unpack_from(">H", data, p)[0]
        p += 2
        item = items.setdefault(iid, Item("?"))
        for _ in range(ext_count):
            _idx, p = _uint(data, p, idx_n)
            off, p = _uint(data, p, off_n)
            item.length_fields.append((p, len_n))
            length, p = _uint(data, p, len_n)
            item.extents.append((method, base + off, length))


def _cstr(data: bytes, p: int, end: int) -> tuple[str, int]:
    z = data.find(b"\0", p, end)
    z = end if z < 0 else z
    return data[p:z].decode("utf-8", "replace"), z + 1


def parse(data: bytes) -> Heif:
    meta = None
    end = 0
    while end + 8 <= len(data):  # oberste Ebene: am ersten ungültigen Kasten endet die Datei (Rest = angehängt)
        size, typ = struct.unpack_from(">I4s", data, end)
        hdr = 16 if size == 1 else 8
        if size == 1 and end + 16 <= len(data):
            size = struct.unpack_from(">Q", data, end + 8)[0]
        elif size == 0:
            size = len(data) - end
        if size < hdr or end + size > len(data) or not typ.isascii() or not typ.decode("latin-1").isprintable():
            break
        if typ == b"meta":
            meta = (end + hdr + 4, end + size)  # Full-Box
        end += size
    if meta is None:
        raise HeifError("kein meta-Kasten (kein HEIF-Bild?)")
    items: dict[int, Item] = {}
    refs: dict[tuple[str, int], list[int]] = {}
    primary, idat = 0, (0, 0)
    try:
        for typ, s, e in _boxes(data, *meta):
            if typ == b"pitm":
                primary = struct.unpack_from(">H" if data[s] == 0 else ">I", data, s + 4)[0]
            elif typ == b"iloc":
                _iloc(data, s, items)
            elif typ == b"idat":
                idat = (s, e)
            elif typ == b"iinf":
                first = s + 4 + (2 if data[s] == 0 else 4)
                for t2, s2, e2 in _boxes(data, first, e):
                    if t2 != b"infe" or data[s2] < 2:
                        continue
                    v = data[s2]
                    iid, p = (struct.unpack_from(">H", data, s2 + 4)[0], s2 + 6) if v == 2 else (
                        struct.unpack_from(">I", data, s2 + 4)[0], s2 + 8)
                    p += 2  # protection_index
                    it = items.setdefault(iid, Item("?"))
                    it.type = data[p:p + 4].decode("latin-1")
                    at = p + 4
                    it.name, p = _cstr(data, at, e2)
                    it.name_span = (at, min(p - 1, e2))
                    if it.type == "mime":
                        it.content_type, p = _cstr(data, p, e2)
            elif typ == b"iref":
                wide = data[s] != 0
                for t2, s2, _e2 in _boxes(data, s + 4, e):
                    fmt, w = (">I", 4) if wide else (">H", 2)
                    frm = struct.unpack_from(fmt, data, s2)[0]
                    n = struct.unpack_from(">H", data, s2 + w)[0]
                    refs.setdefault((t2.decode("latin-1"), frm), []).extend(
                        struct.unpack_from(fmt, data, s2 + w + 2 + i * w)[0] for i in range(n))
    except (struct.error, IndexError) as e:
        raise HeifError(f"meta-Kasten beschädigt: {e}") from e
    if primary not in items:
        raise HeifError("Hauptbild nicht gefunden")
    return Heif(primary, items, refs, idat, end)


def _labels(h: Heif) -> list[str]:
    out = []
    for i in h.metadata_ids():
        it = h.items[i]
        out.append("EXIF (Eintrag)" if it.type == "Exif" else ("XMP (Eintrag)" if it.type == "mime" else
                   f"Eintrag „{it.type.strip()}“"))
    return out


def rebuild(data: bytes) -> tuple[bytes, list[str]]:
    """Prüft die (von ExifTool geschriebene) Datei und schneidet alles nach dem letzten Kasten ab."""
    h = parse(data)
    if left := _labels(h):
        raise HeifError("Metadaten-Einträge noch vorhanden: " + ", ".join(left))
    dropped = [f"Daten nach dem Bildende ({len(data) - h.end} Bytes)"] if h.end < len(data) else []
    return data[:h.end], dropped


def describe(data: bytes) -> list[str]:
    try:
        h = parse(data)
    except HeifError:
        return []
    labels = _labels(h)
    if h.end < len(data):
        labels.append(f"Daten nach dem Bildende ({len(data) - h.end} Bytes)")
    return labels


def same_image(a: bytes, b: bytes) -> bool:
    """Gleiche kodierte Bilddaten (Hauptbild und Kacheln) in beiden Dateien?"""
    ha, hb = parse(a), parse(b)
    ids = ha.image_ids()
    if ids != hb.image_ids():
        return False
    return all(ha.items[i].type == hb.items[i].type and ha.data(a, i) == hb.data(b, i) for i in ids)


def end(data: bytes) -> int:
    """Offset direkt nach dem regulären Dateiende (alles danach ist angehängt)."""
    return parse(data).end


# --- Farbprofil und Bildfolgen (TB1b) -----------------------------------------------------------------


def _icc_spans(data: bytes) -> list[tuple[int, int]]:
    """(Anfang, Ende) der eingebetteten ICC-Profile (``colr`` vom Typ ``prof``/``rICC`` in ``meta/iprp/ipco``)."""
    out: list[tuple[int, int]] = []
    for typ, s, e in _boxes(data, 0, parse(data).end):
        if typ != b"meta":
            continue
        for t2, s2, e2 in _boxes(data, s + 4, e):
            if t2 != b"iprp":
                continue
            for t3, s3, e3 in _boxes(data, s2, e2):
                if t3 == b"ipco":
                    out += [(s4 + 4, e4) for t4, s4, e4 in _boxes(data, s3, e3)
                            if t4 == b"colr" and data[s4:s4 + 4] in (b"prof", b"rICC")]
    return out


def icc_profiles(data: bytes) -> list[bytes]:
    """Eingebettete ICC-Profile."""
    return [data[s:e] for s, e in _icc_spans(data)]


def zero_jpeg_tails(data: bytes) -> tuple[bytes, list[str]]:
    """Reste hinter dem Bildende eingebetteter JPEG-Einträge (Vorschaubild) mit Nullen überschreiben. TB1d: Sony
    schreibt das Vorschaubild in einen festen 12-KiB-Platz; dahinter stehen Füllbytes und Reste älterer Daten, die
    niemand liest und die Nachkontrolle nicht prüfen kann. Länge und Offsets bleiben gleich."""
    from .jpegseg import JpegError, scan

    h = parse(data)
    out = bytearray(data)
    zeroed = 0
    for it in h.items.values():
        if it.type != "jpeg" or len(it.extents) != 1:
            continue
        method, off, length = it.extents[0]
        if method not in (0, 1) or not length:
            continue
        start = off if method == 0 else h.idat[0] + off
        payload = data[start:start + length]
        try:
            _segs, end = scan(payload)
        except JpegError:
            continue  # die Nachkontrolle (pipeline._bare_previews) meldet das Vorschaubild als ungeprüft
        if payload[end:].strip(b"\0"):
            out[start + end:start + length] = b"\0" * (length - end)
            zeroed += length - end
    return bytes(out), ([f"Reste hinter dem Vorschaubild ({zeroed} Bytes, mit Nullen überschrieben)"] if zeroed else [])


def replace_icc(data: bytes, fn) -> tuple[bytes, bool, bool]:
    """Jedes ICC-Profil durch ``fn(profil) -> (neu, verändert)`` ersetzen, an Ort und Stelle (TB1d: iPhone-HEIC hat
    zwei; ExifTool schreibt nur eines). Ein kürzeres neues Profil wird mit Nullen auf die alte Länge aufgefüllt (die
    Profilgröße im Kopf zählt sie mit), damit sich keine Offsets verschieben. Ergebnis: (Daten, etwas verändert,
    alles gepasst); passt ein neues Profil nicht in den alten Platz, bleibt dieses unverändert und das dritte Feld
    ist False."""
    out = bytearray(data)
    changed, fits = False, True
    for s, e in _icc_spans(data):
        new, ch = fn(data[s:e])
        if not ch:
            continue
        if len(new) > e - s:
            fits = False
            continue
        padded = bytearray(new) + b"\0" * (e - s - len(new))
        padded[0:4] = struct.pack(">I", e - s)
        out[s:e] = padded
        changed = True
    return bytes(out), changed, fits


# Kästen auf oberster Ebene, die zum Bild gehören; alles andere (z. B. Samsungs ``mpvd`` mit dem Video eines Motion
# Photos samt GPS) ist eingebettete Fremdware
_TOP_KEEP = {b"ftyp", b"meta", b"mdat", b"moov", b"free", b"skip", b"wide"}
_TOP_LABEL = {b"mpvd": "Bewegtbild (Motion Photo: eingebettetes Video, {n} Bytes; enthält oft Ort und Gerät)"}


def drop_foreign(data: bytes) -> tuple[bytes, list[str]]:
    """Fremde Kästen auf oberster Ebene entfernen: am Dateiende abschneiden, sonst an Ort und Stelle zu leerem
    ``free`` machen (Offsets in ``iloc`` bleiben gültig). Kästen, in die ``iloc`` zeigt, bleiben (Bilddaten)."""
    h = parse(data)
    # geleerte EXIF-/XMP-Einträge haben Länge 0, das hieße sonst „bis zum Dateiende“
    meta_ids = {i for i, it in h.items.items() if it.type in ("Exif", "uri ", "mime")}
    used = [(off, off + (length or len(data))) for i, it in h.items.items() if i not in meta_ids
            for method, off, length in it.extents if method == 0]
    boxes = []
    for typ, s, e in _boxes(data, 0, h.end):
        start = s - 8 if data[s - 4:s] == typ else s - 16
        referenced = any(a < e and b > start for a, b in used)
        boxes.append((typ, start, s, e, typ not in _TOP_KEEP and not referenced, referenced))
    notes = [_TOP_LABEL.get(t, "Unbekannter Kasten „{t}“ ({n} Bytes)").format(
        n=e - st, t=t.decode("latin-1", "replace")) for t, st, _s, e, f, _r in boxes if f]
    if not notes:
        return data, []
    cut = len(boxes)
    while cut and (boxes[cut - 1][4] or (boxes[cut - 1][0] in (b"free", b"skip") and not boxes[cut - 1][5])):
        cut -= 1
    out = bytearray(data[:boxes[cut - 1][3] if cut else 0])
    for typ, start, s, e, foreign, _r in boxes[:cut]:
        if foreign:
            out[start + 4:start + 8] = b"free"
            out[s:e] = bytes(e - s)
    return bytes(out), notes


# Namen, die Kodierer selbst vergeben (libheif, libavif, ffmpeg, Apple); andere könnten vom Nutzer stammen
_ITEM_NAMES = {"", "color", "alpha", "exif", "xmp", "hevc image", "av1 image", "image", "thumbnail", "grid", "tile"}
# Freie Texte und Zeiten zu einem Bild (``udes``: Name, Beschreibung, Stichwörter; ``crtt``/``mdft``: erstellt, geändert)
_PROPS = {b"udes": "Beschreibung des Bildes (udes)", b"altt": "Alternativtext des Bildes (altt)",
          b"crtt": "Erstellzeit des Bildes (crtt)", b"mdft": "Änderungszeit des Bildes (mdft)"}


def blank_texts(data: bytes) -> tuple[bytes, list[str]]:
    """An Ort und Stelle: frei vergebene Namen der Einträge (``infe``) mit Leerzeichen überschreiben und beschreibende
    Eigenschaften zu leerem ``free`` machen (ihre Nummer in ``ipma`` bleibt damit gültig)."""
    h = parse(data)
    out = bytearray(data)
    notes: list[str] = []
    for it in h.items.values():
        a, b = it.name_span
        if b > a and it.name.strip().lower() not in _ITEM_NAMES:
            out[a:b] = b" " * (b - a)
            notes.append("Namen der Bildteile")

    def props(start: int, end: int, path: tuple[bytes, ...]) -> None:
        for typ, s, e in _boxes(data, start, end):
            if path and typ == path[0]:
                props(s + (4 if typ == b"meta" else 0), e, path[1:])
            elif not path and typ in _PROPS:
                at = s - 8 if data[s - 4:s] == typ else s - 16
                out[at + 4:at + 8] = b"free"
                out[s:e] = bytes(e - s)
                notes.append(_PROPS[typ])

    props(0, h.end, (b"meta", b"iprp", b"ipco"))
    return bytes(out), list(dict.fromkeys(notes))


def blank_names(data: bytes) -> tuple[bytes, list[str]]:
    """An Ort und Stelle mit Nullen füllen: Name im Handler des Bildteils (``meta/hdlr``, oft der Programmname, z. B.
    „GPAC pict Handler“) und den Inhalt von Füllkästen (``free``/``skip`` oben und im ``meta``; können alte Daten
    enthalten). Die Größen bleiben, nichts verschiebt sich."""
    out = bytearray(data)
    notes: list[str] = []
    for typ, s, e in _boxes(data, 0, parse(data).end):
        if typ in (b"free", b"skip") and any(data[s:e]):
            out[s:e] = bytes(e - s)
            notes.append("Inhalt eines Füllbereichs (free)")
        elif typ == b"meta":
            for t2, s2, e2 in _boxes(data, s + 4, e):
                if t2 == b"hdlr" and e2 > s2 + 24 and any(data[s2 + 24:e2]):
                    out[s2 + 24:e2] = bytes(e2 - s2 - 24)
                    notes.append("Handler-Name (meist das Schreibprogramm)")
                elif t2 in (b"free", b"skip") and any(data[s2:e2]):
                    out[s2:e2] = bytes(e2 - s2)
                    notes.append("Inhalt eines Füllbereichs (free)")
    return bytes(out), list(dict.fromkeys(notes))


_MOOV_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}
_MOOV_TIMES = {b"mvhd", b"tkhd", b"mdhd"}
_MOOV_DROP = {b"udta": "Benutzerdaten der Bildfolge (udta)", b"meta": "Metadaten der Bildfolge (meta im moov)",
              b"uuid": "Herstellerdaten der Bildfolge (uuid)"}


def blank_metadata(data: bytes) -> tuple[bytes, list[str]]:
    """EXIF-/XMP-Einträge, die ExifTool stehen lässt (Daten im ``idat``-Kasten), an Ort und Stelle leeren: Bytes auf
    0, Längen in ``iloc`` auf 0 – wie ExifTool es im ``mdat`` macht. Nichts verschiebt sich."""
    h = parse(data)
    ids = h.metadata_ids()
    if not ids:
        return data, []
    out = bytearray(data)
    for i in ids:
        it = h.items[i]
        if any(n == 0 for _p, n in it.length_fields):
            raise HeifError("Metadaten-Eintrag ohne Längenangabe – nicht sicher zu leeren")
        for method, off, length in it.extents:
            start = off if method == 0 else h.idat[0] + off
            if method not in (0, 1) or start + length > (len(data) if method == 0 else h.idat[1]):
                raise HeifError("Metadaten-Eintrag zeigt außerhalb der Datei")
            out[start:start + length] = bytes(length)
        for pos, width in it.length_fields:
            out[pos:pos + width] = bytes(width)
    return bytes(out), _labels(h)


def scrub_moov(data: bytes) -> tuple[bytes, list[str]]:
    """Bildfolge (HEIF ``msf1``, AVIF ``avis``): im ``moov`` Erstell-/Änderungszeiten auf 0, Handler-Namen leeren,
    ``udta``/``meta``/``uuid`` zu leerem ``free`` machen. Alles an Ort und Stelle (keine Offsets verschieben)."""
    out = bytearray(data)
    notes: list[str] = []

    def visit(start: int, end: int) -> None:
        for typ, s, e in _boxes(data, start, end):
            box_start = s - 8 if data[s - 4:s] == typ else s - 16  # 16: 64-Bit-Größe
            if typ in _MOOV_TIMES:
                width = 8 if data[s] == 1 else 4
                field = slice(s + 4, s + 4 + 2 * width)
                if any(out[field]):
                    out[field] = bytes(2 * width)
                    if "Erstell- und Änderungszeiten der Bildfolge" not in notes:
                        notes.append("Erstell- und Änderungszeiten der Bildfolge")
            elif typ == b"hdlr" and e > s + 24:
                if any(out[s + 24:e]):
                    out[s + 24:e] = bytes(e - s - 24)
                    if "Handler-Name der Bildfolge" not in notes:
                        notes.append("Handler-Name der Bildfolge")
            elif typ in _MOOV_DROP:
                out[box_start + 4:box_start + 8] = b"free"
                out[s:e] = bytes(e - s)
                notes.append(_MOOV_DROP[typ])
            elif typ in _MOOV_CONTAINERS:
                visit(s, e)

    try:
        for typ, s, e in _boxes(data, 0, parse(data).end):
            if typ == b"moov":
                visit(s, e)
    except (struct.error, IndexError) as e:
        raise HeifError(f"moov-Kasten beschädigt: {e}") from e
    return bytes(out), notes
