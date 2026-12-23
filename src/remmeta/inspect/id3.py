"""ID3v2-Tags (MP3, auch vor AAC/FLAC) und ID3v1 lesen: alle Frames, auch private und unbekannte.

Liest nur; dekodiert Texte, Kommentare, URLs, PRIV/UFID/GEOB/POPM. Schützt sich gegen falsche Längen.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAX_FRAMES = 2000
MAX_DATA = 4 * 1024 * 1024  # mehr wird pro Frame nicht dekodiert

# Deutsche Namen der üblichen Frames (v2.3/v2.4; v2.2-Kürzel werden umgesetzt)
FRAME_NAMES = {
    "TIT1": "Werkgruppe", "TIT2": "Titel", "TIT3": "Untertitel", "TALB": "Album", "TPE1": "Interpret",
    "TPE2": "Album-Interpret", "TPE3": "Dirigent", "TPE4": "Bearbeitet von (Remix)", "TCOM": "Komponist",
    "TEXT": "Texter", "TOLY": "Original-Texter", "TOPE": "Original-Interpret", "TOAL": "Original-Album",
    "TOFN": "Original-Dateiname", "TOWN": "Datei-Besitzer", "TENC": "Kodiert von", "TSSE": "Kodier-Software",
    "TCOP": "Copyright", "TPUB": "Verlag", "TRCK": "Titelnummer", "TPOS": "CD-Nummer", "TYER": "Jahr",
    "TDAT": "Datum", "TIME": "Uhrzeit", "TDRC": "Aufnahmezeit", "TDRL": "Veröffentlicht", "TDEN": "Kodiert am",
    "TDTG": "Getaggt am", "TDOR": "Original-Veröffentlichung", "TORY": "Original-Jahr", "TCON": "Genre",
    "TBPM": "Tempo (BPM)", "TKEY": "Tonart", "TLAN": "Sprache", "TLEN": "Länge (ms)", "TMED": "Medium",
    "TSRC": "ISRC", "TFLT": "Dateityp", "TCMP": "Compilation (iTunes)", "TSOA": "Album (Sortierung)",
    "TSOP": "Interpret (Sortierung)", "TSOT": "Titel (Sortierung)", "TSO2": "Album-Interpret (Sortierung)",
    "TSOC": "Komponist (Sortierung)", "TMOO": "Stimmung", "TPRO": "Produziert", "TRSN": "Radiosender",
    "TRSO": "Radiosender-Besitzer", "TSST": "Teil-Titel", "TIPL": "Beteiligte Personen", "IPLS": "Beteiligte Personen",
    "TMCL": "Musiker", "TXXX": "Eigenes Textfeld", "COMM": "Kommentar", "USLT": "Liedtext", "SYLT": "Liedtext (synchron)",
    "APIC": "Bild", "PRIV": "Privater Frame", "UFID": "Eindeutige Kennung", "GEOB": "Eingebettetes Objekt",
    "POPM": "Bewertung (mit E-Mail)", "PCNT": "Abspielzähler", "MCDI": "CD-Inhaltsverzeichnis", "WXXX": "Eigener Link",
    "WCOM": "Kauf-Link", "WCOP": "Copyright-Link", "WOAF": "Datei-Link", "WOAR": "Interpret-Link",
    "WOAS": "Quellen-Link", "WORS": "Radiosender-Link", "WPAY": "Bezahl-Link", "WPUB": "Verlags-Link",
    "USER": "Nutzungsbedingungen", "OWNE": "Besitz (Kauf)", "COMR": "Kaufangebot", "ENCR": "Verschlüsselung",
    "GRID": "Gruppen-Kennung", "LINK": "Verweis", "RVA2": "Lautstärke-Anpassung", "RVAD": "Lautstärke-Anpassung",
    "EQU2": "Equalizer", "CHAP": "Kapitel", "CTOC": "Kapitel-Verzeichnis", "SEEK": "Sprungmarke", "SIGN": "Signatur",
    "ASPI": "Index", "ETCO": "Zeitmarken", "MLLT": "MPEG-Tabelle", "SYTC": "Tempo-Code", "RBUF": "Puffergröße",
    "AENC": "Audio-Verschlüsselung", "POSS": "Position", "GRP1": "Gruppierung (iTunes)", "MVNM": "Satz-Name",
    "MVIN": "Satz-Nummer", "PCST": "Podcast", "TCAT": "Podcast-Kategorie", "TDES": "Podcast-Beschreibung",
    "TGID": "Podcast-ID", "WFED": "Podcast-Feed", "TKWD": "Podcast-Schlagwörter",
}
_V22 = {"TT1": "TIT1", "TT2": "TIT2", "TT3": "TIT3", "TAL": "TALB", "TP1": "TPE1", "TP2": "TPE2", "TP3": "TPE3",
        "TP4": "TPE4", "TCM": "TCOM", "TXT": "TEXT", "TEN": "TENC", "TSS": "TSSE", "TCR": "TCOP", "TPB": "TPUB",
        "TRK": "TRCK", "TPA": "TPOS", "TYE": "TYER", "TDA": "TDAT", "TIM": "TIME", "TCO": "TCON", "TBP": "TBPM",
        "TLA": "TLAN", "TLE": "TLEN", "TOF": "TOFN", "TXX": "TXXX", "COM": "COMM", "ULT": "USLT", "PIC": "APIC",
        "UFI": "UFID", "GEO": "GEOB", "POP": "POPM", "CNT": "PCNT", "MCI": "MCDI", "WXX": "WXXX", "WAF": "WOAF",
        "WAR": "WOAR", "WAS": "WOAS", "WCM": "WCOM", "WCP": "WCOP", "WPB": "WPUB", "IPL": "IPLS", "TOT": "TOAL",
        "TOA": "TOPE", "TOL": "TOLY", "TOR": "TORY", "TKE": "TKEY", "TMT": "TMED", "TRC": "TSRC", "TFT": "TFLT",
        "TCP": "TCMP", "TS2": "TSO2", "TSA": "TSOA", "TSP": "TSOP", "TST": "TSOT", "TSC": "TSOC", "RVA": "RVAD",
        "SLT": "SYLT", "CRA": "AENC", "CRM": "ENCR", "LNK": "LINK", "ETC": "ETCO", "STC": "SYTC", "BUF": "RBUF"}

# Bekannte Besitzer privater Frames (PRIV) und eindeutiger Kennungen (UFID)
PRIV_OWNERS = {
    "WM/MediaClassPrimaryID": "Windows Media Player (Medienklasse)",
    "WM/MediaClassSecondaryID": "Windows Media Player (Medienklasse)",
    "WM/Provider": "Windows Media Player (Anbieter)", "WM/WMContentID": "Windows Media (Inhalts-ID)",
    "WM/WMCollectionID": "Windows Media (Sammlungs-ID)", "WM/WMCollectionGroupID": "Windows Media (Gruppen-ID)",
    "WM/UniqueFileIdentifier": "Windows Media (Datei-ID)", "WM/Mood": "Windows Media (Stimmung)",
    "AverageLevel": "Windows Media Player (Lautstärke)", "PeakValue": "Windows Media Player (Spitzenpegel)",
    "ZuneAlbumArtistMediaID": "Zune", "ZuneAlbumMediaID": "Zune", "ZuneMediaID": "Zune",
    "www.amazon.com": "Amazon (Kauf)", "Google/StoreId": "Google Play (Kauf)", "Google/StoreLabelCode": "Google Play",
    "com.apple.streaming.transportStreamTimestamp": "Apple HLS-Zeitstempel", "XMP": "XMP-Metadaten",
    "http://www.cdbaby.com/": "CD Baby", "Songbird": "Songbird", "PeakValue2": "Windows Media Player",
}


@dataclass
class Frame:
    id: str  # immer 4-stellig (v2.2 umgesetzt)
    raw_id: str
    offset: int  # Beginn des Frame-Kopfs
    size: int  # inkl. Kopf
    data: bytes  # Inhalt (entschlüsselt: Unsynchronisation entfernt), höchstens MAX_DATA
    data_offset: int | None  # Lage des Inhalts in der Datei, wenn unverändert (sonst None)
    flags: int = 0

    @property
    def label(self) -> str:
        return FRAME_NAMES.get(self.id, "")


@dataclass
class Id3Tag:
    version: str
    offset: int
    size: int  # gesamte Länge inkl. Kopf und ggf. Fußzeile
    frames: list[Frame] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _synchsafe(raw: bytes) -> int:
    return (raw[0] << 21) | (raw[1] << 14) | (raw[2] << 7) | raw[3]


def _deunsync(data: bytes) -> bytes:
    return data.replace(b"\xff\x00", b"\xff")


def _valid_id(raw: bytes) -> bool:
    return bool(raw) and all(48 <= c <= 57 or 65 <= c <= 90 for c in raw)


def parse_id3v2(b, pos: int, limit: int) -> Id3Tag | None:
    """ID3v2-Tag ab ``pos`` (b"ID3"), sonst None."""
    if limit - pos < 10 or bytes(b[pos:pos + 3]) != b"ID3":
        return None
    major, _rev, flags = b[pos + 3], b[pos + 4], b[pos + 5]
    sz = bytes(b[pos + 6:pos + 10])
    if major not in (2, 3, 4) or any(c & 0x80 for c in sz):
        return None
    body = _synchsafe(sz)
    total = 10 + body + (10 if major == 4 and flags & 0x10 else 0)
    tag = Id3Tag(f"2.{major}", pos, total)
    end = min(pos + 10 + body, limit)
    if pos + total > limit:
        tag.notes.append("ID3-Tag abgeschnitten")
    raw = bytes(b[pos + 10:end])
    tag_unsync = bool(flags & 0x80) and major < 4
    if tag_unsync:
        raw = _deunsync(raw)
    p = 0
    if flags & 0x40 and major >= 3:  # erweiterter Kopf überspringen
        if len(raw) < 4:
            return tag
        ext = _synchsafe(raw[:4]) if major == 4 else struct.unpack(">I", raw[:4])[0] + 4
        p = ext
    hlen = 6 if major == 2 else 10
    while p + hlen <= len(raw) and len(tag.frames) < MAX_FRAMES:
        if raw[p] == 0:
            break  # Füllbytes
        if major == 2:
            rid, size, fflags = raw[p:p + 3], int.from_bytes(raw[p + 3:p + 6], "big"), 0
        else:
            rid = raw[p:p + 4]
            sraw = raw[p + 4:p + 8]
            size = struct.unpack(">I", sraw)[0]
            if major == 4 and not any(c & 0x80 for c in sraw):
                ss = _synchsafe(sraw)
                # manche Programme schreiben in v2.4 normale Längen: die passende Variante nehmen
                nxt_ss, nxt_pl = p + hlen + ss, p + hlen + size
                ok_ss = nxt_ss == len(raw) or (nxt_ss + 4 <= len(raw) and (_valid_id(raw[nxt_ss:nxt_ss + 4]) or
                                                                           raw[nxt_ss] == 0))
                ok_pl = nxt_pl == len(raw) or (nxt_pl + 4 <= len(raw) and (_valid_id(raw[nxt_pl:nxt_pl + 4]) or
                                                                           raw[nxt_pl] == 0))
                size = ss if ok_ss or not ok_pl else size
            fflags = struct.unpack(">H", raw[p + 8:p + 10])[0]
        if not _valid_id(rid):
            tag.notes.append(f"Ungültiger Frame bei 0x{pos + 10 + p:X}")
            break
        if size > len(raw) - p - hlen:
            tag.notes.append(f"Frame {rid.decode('latin-1')} abgeschnitten")
            size = len(raw) - p - hlen
        rid_s = rid.decode("latin-1")
        fid = _V22.get(rid_s, rid_s) if major == 2 else rid_s
        data = raw[p + hlen:p + hlen + min(size, MAX_DATA)]
        data_off: int | None = None if tag_unsync or flags & 0x40 else pos + 10 + p + hlen
        if major == 4:
            if fflags & 0x0001:  # Datenlängen-Angabe
                data, data_off = data[4:], (data_off + 4 if data_off is not None else None)
            if fflags & 0x0002:  # Unsynchronisation dieses Frames
                data, data_off = _deunsync(data), None
            if fflags & 0x000C:  # komprimiert/verschlüsselt
                data_off = None
        elif major == 3 and fflags & 0x00C0:
            data_off = None
        tag.frames.append(Frame(fid, rid_s, pos + 10 + p, hlen + size, data, data_off, fflags))
        p += hlen + size
    return tag


_ENC = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}


def _term(enc: int) -> bytes:
    return b"\x00\x00" if enc in (1, 2) else b"\x00"


def _split_term(data: bytes, enc: int) -> tuple[bytes, bytes]:
    """Teilt am ersten Nullzeichen (bei UTF-16 an einer geraden Position)."""
    t = _term(enc)
    if len(t) == 1:
        a, _, rest = data.partition(t)
        return a, rest
    i = 0
    while i + 1 < len(data):
        if data[i:i + 2] == t:
            return data[:i], data[i + 2:]
        i += 2
    return data, b""


def _dec(raw: bytes, enc: int) -> str:
    try:
        s = raw.decode(_ENC.get(enc, "latin-1"), "replace")
    except LookupError:
        s = raw.decode("latin-1", "replace")
    return s.replace("﻿", "").strip("\x00").strip()


def _preview(data: bytes, n: int = 48) -> str:
    """Kurze Vorschau beliebiger Bytes: lesbarer Text oder Hex."""
    head = data[:n]
    if head and all(32 <= c < 127 for c in head.rstrip(b"\x00")):
        return "„" + head.rstrip(b"\x00").decode("ascii") + "“" + (" …" if len(data) > n else "")
    return head.hex(" ") + (" …" if len(data) > n else "")


@dataclass
class Decoded:
    value: str
    detail: str = ""  # z. B. Beschreibung/Besitzer
    embedded: tuple[str, str, int] | None = None  # (Dateiname, MIME, Lage der Daten relativ zu Frame.data)


def decode_frame(fr: Frame) -> Decoded:
    d = fr.data
    fid = fr.id
    try:
        if fid == "TXXX" and d:
            desc, val = _split_term(d[1:], d[0])
            return Decoded(_dec(val, d[0]), _dec(desc, d[0]))
        if fid.startswith("T") and d:
            enc = d[0]
            parts = [_dec(x, enc) for x in (d[1:].split(_term(enc)) if enc in (0, 3) else [d[1:]])]
            if enc in (1, 2):
                parts = [p for p in _dec(d[1:], enc).split("\x00")]
            return Decoded(" / ".join(p for p in parts if p))
        if fid == "WXXX" and d:
            desc, url = _split_term(d[1:], d[0])
            return Decoded(url.decode("latin-1", "replace").strip("\x00"), _dec(desc, d[0]))
        if fid.startswith("W"):
            return Decoded(d.decode("latin-1", "replace").strip("\x00"))
        if fid in ("COMM", "USLT", "USER") and len(d) >= 4:
            enc, lang = d[0], d[1:4].decode("latin-1", "replace")
            if fid == "USER":
                return Decoded(_dec(d[4:], enc))
            desc, text = _split_term(d[4:], enc)
            dtxt = _dec(desc, enc)
            lang_txt = f"Sprache {lang}" if lang.strip("\x00 ").lower() not in ("", "und", "xxx", "zxx") else ""
            return Decoded(_dec(text, enc), ", ".join(x for x in (f"„{dtxt}“" if dtxt else "", lang_txt) if x))
        if fid == "PRIV":
            owner, rest = d.partition(b"\x00")[::2]
            o = owner.decode("latin-1", "replace")
            known = PRIV_OWNERS.get(o, "")
            return Decoded(f"{len(rest)} Bytes: {_preview(rest)}", o + (f" ({known})" if known else ""))
        if fid == "UFID":
            owner, rest = d.partition(b"\x00")[::2]
            return Decoded(_preview(rest, 64), owner.decode("latin-1", "replace"))
        if fid == "POPM":
            email, rest = d.partition(b"\x00")[::2]
            rating = rest[0] if rest else 0
            count = int.from_bytes(rest[1:], "big") if len(rest) > 1 else 0
            return Decoded(f"Bewertung {rating}/255" + (f", {count}× gespielt" if count else ""),
                           email.decode("latin-1", "replace"))
        if fid == "PCNT":
            return Decoded(f"{int.from_bytes(d, 'big')}× gespielt")
        if fid == "APIC" and d:
            enc = d[0]
            if fr.raw_id == "PIC":  # v2.2: 3 Zeichen Bildformat
                mime, rest = "image/" + d[1:4].decode("latin-1").lower(), d[4:]
            else:
                m, _, rest = d[1:].partition(b"\x00")
                mime = m.decode("latin-1", "replace")
            ptype = rest[0] if rest else 0
            desc, img = _split_term(rest[1:], enc)
            return Decoded(f"{mime}, {len(img)} Bytes, Bildart {ptype}", _dec(desc, enc))
        if fid == "GEOB" and d:
            enc = d[0]
            m, _, rest = d[1:].partition(b"\x00")
            fname, rest = _split_term(rest, enc)
            desc, obj = _split_term(rest, enc)
            name = _dec(fname, enc) or "objekt.bin"
            start = len(d) - len(obj)
            return Decoded(f"„{name}“ ({m.decode('latin-1', 'replace')}, {len(obj)} Bytes)", _dec(desc, enc),
                           (name, m.decode("latin-1", "replace"), start))
        if fid == "OWNE" and d:
            enc = d[0]
            price, _, rest = d[1:].partition(b"\x00")
            date, seller = rest[:8].decode("latin-1", "replace"), _dec(rest[8:], enc)
            return Decoded(f"Preis {price.decode('latin-1', 'replace')}, gekauft {date}", seller)
        if fid == "CHAP" and d:
            cid, rest = d.partition(b"\x00")[::2]
            if len(rest) >= 8:
                s, e = struct.unpack(">II", rest[:8])
                return Decoded(f"{s / 1000:.1f}–{e / 1000:.1f} s", cid.decode("latin-1", "replace"))
    except (IndexError, struct.error, UnicodeError):
        pass
    return Decoded(f"{len(d)} Bytes: {_preview(d)}")


# ---------------------------------------------------------------------------------------------------------------

def parse_id3v1(b, size: int) -> dict[str, str] | None:
    """ID3v1-Tag in den letzten 128 Bytes (vor einem etwaigen APE-/Lyrics3-Tag liegt er immer am Ende)."""
    if size < 128 or bytes(b[size - 128:size - 125]) != b"TAG":
        return None
    raw = bytes(b[size - 128:size])

    def s(a: int, n: int) -> str:
        return raw[a:a + n].split(b"\x00")[0].decode("latin-1").strip()

    out = {"Titel": s(3, 30), "Interpret": s(33, 30), "Album": s(63, 30), "Jahr": s(93, 4)}
    if raw[125] == 0 and raw[126]:
        out["Kommentar"] = s(97, 28)
        out["Titelnummer"] = str(raw[126])
    else:
        out["Kommentar"] = s(97, 30)
    out["Genre-Nummer"] = str(raw[127]) if raw[127] != 255 else ""
    return {k: v for k, v in out.items() if v}
