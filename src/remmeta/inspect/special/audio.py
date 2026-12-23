"""Audio: alle ID3-Frames (auch private), Encoder-Angaben, iTunes-Kaufdaten, Broadcast-WAV (bext/iXML)."""

from __future__ import annotations

import struct

from .. import id3
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem, Field
from ..sensitive import CAT_DEVICE_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT
from . import Tags

GROUP_ID3 = "ID3-Tag (alle Frames)"
GROUP_ID3V1 = "ID3v1-Tag"
GROUP_ENC = "Kodierung"
GROUP_ITUNES = "iTunes-Kauf"
GROUP_BWF = "Broadcast-WAV"
GROUP_APE = "APE-Tag"

# Frames, die meist etwas über die Person verraten, die die Datei hatte (nicht über den Künstler):
# Kennung → (Kategorie, Erklärung); leere Kategorie = verrät etwas, meist harmlos
_PERSONAL = {
    "COMM": (CAT_TEXT, "Kommentar, oft von der Person eingetragen, die die Datei hatte"),
    "TOWN": (CAT_PERSON, "Besitzer der Datei"),
    "TENC": (CAT_PERSON, "Person oder Programm, das die Datei erstellt hat"),
    "POPM": (CAT_PERSON, "Bewertung samt E-Mail-Adresse der Person, die bewertet hat"),
    "GEOB": (CAT_TEXT, "eingebettete Datei oder Daten eines Programms"),
    "OWNE": (CAT_PERSON, "Kaufangaben: Verkäufer, Preis und Datum"),
    "USER": (CAT_TEXT, "Nutzungsbedingungen"),
    "TOFN": (CAT_TEXT, "ursprünglicher Dateiname"),
    "TXXX": ("", "frei benannte Zusatzangabe eines Programms"),
    "PRIV": ("", "Daten eines bestimmten Programms (z. B. Kauf-Kennungen, Mediathek-IDs)"),
    "UFID": ("", "Kennung einer Musikdatenbank oder Mediathek"),
    "WXXX": ("", "Internetadresse"),
    "USLT": ("", "Liedtext"),
}


def _chunks(b, size: int, little: bool):
    """(Kennung, Beginn der Daten, Länge) der obersten Chunks einer RIFF-/AIFF-Datei."""
    pos = 12
    fmt = "<I" if little else ">I"
    for _ in range(10000):
        if pos + 8 > size:
            return
        cid = bytes(b[pos:pos + 4])
        n = struct.unpack_from(fmt, b, pos + 4)[0]
        yield cid, pos + 8, min(n, size - pos - 8)
        pos += 8 + n + (n & 1)


def find_id3v2(b, size: int, kind: str) -> list[tuple[str, id3.Id3Tag]]:
    """Alle ID3v2-Tags: am Anfang (auch mehrere hintereinander) und in WAV/AIFF als Chunk „id3 “/„ID3 “."""
    out: list[tuple[str, id3.Id3Tag]] = []
    pos = 0
    while len(out) < 8:
        tag = id3.parse_id3v2(b, pos, size)
        if tag is None or tag.size <= 10:
            break
        out.append(("", tag))
        pos += tag.size
        while pos < min(size, tag.offset + tag.size + 4096) and b[pos] == 0:
            pos += 1  # Füllbytes zwischen zwei Tags
    if kind in ("wav", "aiff") and size >= 12:
        for cid, start, n in _chunks(b, size, little=kind == "wav"):
            if cid.lower() == b"id3 ":
                tag = id3.parse_id3v2(b, start, start + n)
                if tag is not None:
                    out.append(("im WAV-Chunk" if kind == "wav" else "im AIFF-Chunk", tag))
    return out


class Id3Frames:
    name = "ID3"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        if f.size <= 10:
            return False
        return f.kind.family == "audio" or (f.kind.family == "unknown" and bytes(f.data[:3]) == b"ID3")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        tags = find_id3v2(f.data, f.size, f.kind.kind)
        for i, (where, tag) in enumerate(tags):
            group = GROUP_ID3 if i == 0 and not where else f"{GROUP_ID3} – {where or f'{i + 1}. Tag'}"
            self._v2(tag, f, ctx, r, group)
        if len(tags) > 1:
            r.warnings.append(f"ID3: {len(tags)} ID3-Tags in der Datei (Programme zeigen meist nur eins an)")
        v1 = id3.parse_id3v1(f.data, f.size)
        if v1:
            for k, v in v1.items():
                r.add(GROUP_ID3V1, k, v, key=f"ID3v1:{k}", risk=RISK_WARN if k == "Kommentar" else "",
                      cat=CAT_TEXT if k == "Kommentar" else "")
        return r

    @staticmethod
    def _v2(tag: id3.Id3Tag, f: FileInput, ctx: Context, r: AnalyzerResult, g: str = GROUP_ID3) -> None:
        r.add(g, "Version", f"ID3v{tag.version}, {tag.size} Bytes, {len(tag.frames)} Frames")
        privs: list[str] = []
        for fr in tag.frames:
            dec = id3.decode_frame(fr)
            label = f"{fr.id}" + (f" ({fr.label})" if fr.label else "")
            value = dec.value + (f" [{dec.detail}]" if dec.detail else "")
            cat, note = _PERSONAL.get(fr.id, ("", ""))
            risk = RISK_WARN if cat else (RISK_INFO if fr.id in _PERSONAL else "")
            if fr.id == "TSSE" or (fr.id == "TENC" and "lame" in dec.value.lower()):
                risk, cat, note = RISK_INFO, CAT_SOFTWARE, "Programm, mit dem die Datei erzeugt wurde"
            if fr.id == "POPM" and "@" not in dec.detail:
                risk, cat, note = RISK_INFO, "", "Bewertung"  # z. B. „Windows Media Player 9 Series“ statt E-Mail
            r.add(g, label, value, key=f"ID3:{fr.raw_id}", risk=risk, note=note, cat=cat)
            if fr.id == "PRIV":
                privs.append(dec.detail.split(" (")[0])
            elif fr.id == "POPM" and "@" in dec.detail:
                r.warnings.append("ID3: Bewertung mit E-Mail-Adresse (POPM)")
            elif fr.id == "TOWN":
                r.warnings.append("ID3: Datei-Besitzer eingetragen (TOWN)")
            elif fr.id == "OWNE":
                r.warnings.append("ID3: Kaufdaten eingetragen (OWNE)")
            elif fr.id == "GEOB":
                r.warnings.append("ID3: eingebettetes Objekt (GEOB)")
                lim = ctx.options.limits
                if dec.embedded and fr.data_offset is not None and ctx.options.recurse and f.depth < lim.max_depth:
                    name, _mime, start = dec.embedded
                    size = len(fr.data) - start
                    if 0 < size <= lim.max_child_size:
                        r.children.append(EmbeddedItem(name, "ID3-Frame GEOB", size, offset=fr.data_offset + start))
        if privs:
            r.add(g, "Private Frames von", ", ".join(dict.fromkeys(privs)),
                  note="Programme legen hier eigene Daten ab (z. B. Kauf-Kennungen, Mediathek-IDs)")
        for n in tag.notes:
            r.add(g, "Hinweis", n)


class Encoding:
    """Encoder und Einstellungen aus dem MP3-Kopf (Xing/LAME) bzw. FLAC-Vendor-String."""

    name = "Kodierung"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("mp3", "flac") and f.parsed is not None and bool(f.parsed.info)

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        info = f.parsed.info
        for key, label, note, risk in (
                ("format", "Format", "", ""),
                ("encoder", "Encoder", "Programm/Bibliothek, mit der die Datei erzeugt wurde", RISK_INFO),
                ("vbr", "Bitrate", "", ""), ("lame_method", "LAME-Modus", "", ""),
                ("lame_lowpass", "Tiefpass", "Frequenzgrenze der Kodierung", ""),
                ("md5", "Prüfsumme der Audiodaten (MD5)", "bleibt gleich, wenn nur Tags geändert werden – "
                 "erkennt dieselbe Aufnahme in anderen Dateien", RISK_INFO)):
            if info.get(key):
                r.add(GROUP_ENC, label, info[key], risk=risk, note=note)
        return r


# --- iTunes-Käufe (M4A/M4V/M4P/MP4) --------------------------------------------------------------------------------

_ITUNES = [  # (Tag bei ExifTool, Atom, Bezeichnung, Risiko, Erklärung)
    ("AppleStoreAccount", "apID", "Apple-ID des Käufers", RISK_WARN, "E-Mail-Adresse des iTunes-Kontos"),
    ("Owner", "ownr", "Besitzer", RISK_WARN, "Name des Käufers"),
    ("UserName", "", "Kontoinhaber", RISK_WARN, ""),
    ("PurchaseDate", "purd", "Kaufdatum", RISK_INFO, ""),
    ("AppleStoreCountry", "sfID", "Store-Land", RISK_INFO, "Kennzahl des Landes-Stores"),
    ("AppleStoreAccountType", "akID", "Kontoart", "", ""),
    ("AppleStoreCatalogID", "cnID", "Katalog-Nummer", "", "Artikel im iTunes Store"),
    ("PlaylistID", "plID", "Album-Nummer (Store)", "", ""),
    ("ArtistID", "atID", "Interpreten-Nummer (Store)", "", ""),
    ("GenreID", "geID", "Genre-Nummer (Store)", "", ""),
]


def _schi_names(b, size: int, moov: tuple[int, int] | None) -> list[str]:
    """Kontoname aus DRM-Daten (sinf/schi/name) älterer iTunes-Käufe (M4P)."""
    if moov is None:
        return []
    start, length = moov
    end = min(start + length, size)
    names: list[str] = []
    pos = start
    while (pos := b.find(b"schi", pos, end)) >= 0 and len(names) < 4:
        box_end = min(pos - 4 + struct.unpack_from(">I", b, pos - 4)[0], end) if pos >= 4 else end
        q = pos + 4
        while q + 8 <= box_end:
            sz = struct.unpack_from(">I", b, q)[0]
            typ = bytes(b[q + 4:q + 8])
            if sz < 8:
                break
            if typ == b"name":
                n = bytes(b[q + 8:q + min(sz, 256)]).split(b"\x00")[0].decode("utf-8", "replace").strip()
                if n and n not in names:
                    names.append(n)
            q += sz
        pos += 4
    return names


class ItunesPurchase:
    name = "iTunes-Kauf"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("m4a", "mp4", "mov") and f.size > 16

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        t = Tags(f.exif)
        texts = dict(f.parsed.texts) if f.parsed else {}
        hits = 0
        for tag, atom, label, risk, note in _ITUNES:
            hit = t.with_group(tag)
            if hit and (hit[0] in ("ItemList", "UserData") or tag != "Owner"):
                value, key = hit[1], f"{hit[0]}:{tag}"
            elif atom and f"Metadaten {atom}" in texts:
                value, key = texts[f"Metadaten {atom}"], atom
            else:
                continue
            r.add(GROUP_ITUNES, label, value, key=key, risk=risk, note=note, cat=CAT_PERSON if risk == RISK_WARN else "")
            hits += risk == RISK_WARN
        moov = None
        if f.parsed:
            blk = next((x for x in f.parsed.blocks if x.name == "moov"), None)
            moov = (blk.offset, blk.size) if blk else None
        for n in _schi_names(f.data, f.size, moov):
            r.add(GROUP_ITUNES, "Kontoinhaber (DRM)", n, key="sinf/schi/name", risk=RISK_WARN, cat=CAT_PERSON,
                  note="Name des Kontos, mit dem die Datei gekauft wurde")
            hits += 1
        if hits:
            r.warnings.append("Kaufdaten aus dem iTunes Store: Name bzw. Apple-ID des Käufers eingebettet")
        return r


# --- Broadcast-WAV ---------------------------------------------------------------------------------------------

_BWF = [("Description", "Beschreibung", RISK_WARN, CAT_TEXT),
        ("Originator", "Urheber (Gerät/Programm/Person)", RISK_WARN, CAT_PERSON),
        ("OriginatorReference", "Urheber-Kennung", RISK_WARN, CAT_DEVICE_ID),
        ("DateTimeOriginal", "Aufnahmezeit", RISK_INFO, ""), ("TimeReference", "Zeitmarke (Samples seit Mitternacht)", "", ""),
        ("BWFVersion", "BWF-Version", "", ""), ("BWF_UMID", "UMID (weltweit eindeutige Kennung)", RISK_INFO, ""),
        ("CodingHistory", "Bearbeitungsverlauf", RISK_INFO, "Geräte und Programme, die die Aufnahme verarbeitet haben"),
        ("Project", "Projekt (iXML)", RISK_WARN, CAT_TEXT), ("Scene", "Szene (iXML)", "", ""),
        ("Take", "Take (iXML)", "", ""), ("Tape", "Band/Speicherkarte (iXML)", "", ""),
        ("Note", "Notiz (iXML)", RISK_WARN, CAT_TEXT), ("UserBits", "User-Bits (iXML)", "", "")]

_BWF_CATS = {CAT_TEXT, CAT_PERSON, CAT_DEVICE_ID}
_BWF_NOTES = {"OriginatorReference": "oft mit Seriennummer des Aufnahmegeräts"}


class BroadcastWav:
    name = "Broadcast-WAV"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        if f.kind.kind != "wav" or not f.parsed:
            return False
        names = {blk.name for top in f.parsed.blocks for blk in (top, *top.children)}
        return bool(names & {"bext", "iXML"})

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        t = Tags(f.exif)
        for tag, label, risk, note in _BWF:
            hit = t.with_group(tag)
            if hit:
                cat = note if note in _BWF_CATS else ""
                note = _BWF_NOTES.get(tag, "" if cat else note)
                r.add(GROUP_BWF, label, hit[1], key=f"{hit[0]}:{tag}", risk=risk, note=note, cat=cat)
        if r.groups:
            r.groups[GROUP_BWF].insert(0, Field("Bedeutung", "Rundfunk-WAV mit Aufnahme-Angaben (bext/iXML), typisch "
                                                             "für Audiorekorder und Studios"))
        return r


# --- APE-Tag (am Dateiende von MP3, Monkey's Audio, WavPack, Musepack) -------------------------------------------

# Schlüssel klein geschrieben → (Risiko, Kategorie, Erklärung); andere Einträge: neutral
_APE_KEYS = {
    "comment": (RISK_WARN, CAT_TEXT, "Kommentar, oft von der Person eingetragen, die die Datei hatte"),
    "encodedby": (RISK_WARN, CAT_PERSON, "Person oder Programm, das die Datei erstellt hat"),
    "encoded by": (RISK_WARN, CAT_PERSON, "Person oder Programm, das die Datei erstellt hat"),
    "notes": (RISK_WARN, CAT_TEXT, "Notizen"),
    "tool name": (RISK_INFO, CAT_SOFTWARE, "Programm, das den Tag geschrieben hat"),
    "tool version": (RISK_INFO, CAT_SOFTWARE, ""),
    "mp3gain_minmax": ("", "", "von MP3Gain geschrieben (Lautstärke-Angleich)"),
    "mp3gain_undo": ("", "", "von MP3Gain geschrieben (Lautstärke-Angleich)"),
}
MAX_APE_ITEMS = 300


def find_ape(b, size: int, parsed) -> tuple[int, int] | None:
    """(Beginn der Einträge, Ende inkl. Fußzeile) des APE-Tags: aus der Struktur oder am Dateiende/vor ID3v1."""
    ends = [size, size - 128]
    if parsed is not None:
        ends = [blk.offset + blk.size for blk in parsed.blocks if blk.name == "APE-Tag"] + ends
    for end in ends:
        if end - 32 < 0 or bytes(b[end - 32:end - 24]) != b"APETAGEX":
            continue
        _ver, tsize, _items, _flags = struct.unpack_from("<IIII", b, end - 24)
        if 32 <= tsize <= end:
            return end - tsize, end - 32
    return None


def parse_ape(b, start: int, end: int) -> list[tuple[str, str, bool]]:
    """[(Schlüssel, Wert, binär?)]; binäre Werte als Beschreibung („Bild, 12 KB“)."""
    out: list[tuple[str, str, bool]] = []
    pos = start
    while pos + 8 < end and len(out) < MAX_APE_ITEMS:
        n, flags = struct.unpack_from("<II", b, pos)
        k_end = pos + 8
        while k_end < end and b[k_end] != 0:
            k_end += 1
        key = bytes(b[pos + 8:k_end]).decode("ascii", "replace")
        v0 = k_end + 1
        if not key or v0 + n > end:
            break
        raw = bytes(b[v0:v0 + min(n, 64 * 1024)])
        kind = (flags >> 1) & 3
        if kind == 1:
            out.append((key, f"Binärdaten, {n} Bytes" + (" (Bild)" if b"\xff\xd8\xff" in raw[:300] or
                                                         b"\x89PNG" in raw[:300] else ""), True))
        else:
            out.append((key, raw.decode("utf-8", "replace").replace("\x00", " / ").strip(), False))
        pos = v0 + n
    return out


class ApeTag:
    name = "APE-Tag"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.family == "audio" and f.size > 64

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        where = find_ape(f.data, f.size, f.parsed)
        if where is None:
            return r
        items = parse_ape(f.data, *where)
        for key, value, binary in items:
            risk, cat, note = _APE_KEYS.get(key.lower(), ("", "", ""))
            r.add(GROUP_APE, key, value, key=f"APE:{key}", risk=risk, cat=cat, note=note)
            if risk == RISK_WARN and value:
                r.warnings.append(f"APE-Tag: {key} eingetragen")
        return r
