"""Testdateien für M3b1 (MP4/MOV-Video ohne ffmpeg), in reinem Python gebaut, nur ausgedachte Daten.

``mov``: aufgebaut wie ein iPhone-Video (``ftyp qt``, ``wide``, ``mdat``, ``moov`` hinten) mit Lockvögeln
(„RMCANARY“, „Mustermann“, Ort 47.1372/19.5756) an allen typischen Stellen: Apple-Metadaten (``moov/meta`` mit
``keys``/``ilst``: Ort, Gerät, Software, Aufnahmezeit), Ortsspur (``mebx``), Zeitcode-Spur (``tmcd``, Startzeit =
Uhrzeit), ``udta`` mit ``©xyz``/``©mak``, ``trak/meta``, QuickTime-Handler-Namen, versteckte Bytes im ``mdat``,
angehängte Daten. Varianten: ohne ``ftyp`` und ``moov`` vorn (ältere QuickTime-Dateien); als MP4 (``isom``) mit
Hersteller-``uuid`` im Sample-Eintrag.
"""

from __future__ import annotations

import struct
from pathlib import Path

from fixtures_m3a2 import MATRIX, T, box, esds, full

VIDEO = [b"\x00\x00\x00\x10" + bytes([0x65 if i == 0 else 0x41]) + b"Bilddaten-%02d " % i * (4 + i) for i in range(6)]
AUDIO = [bytes([0x21, i]) + b"AAC-Daten " * (2 + i) for i in range(6)]
META = [b"\x00\x00\x00\x24\x00\x00\x00\x01RMCANARY +47.1372+019.5756+520.000/" for _ in range(2)]
TMCD = [struct.pack(">I", 1_234_567)]  # Zeitcode-Start: Frame-Nummer seit Mitternacht
JUNK = b"RMCANARY versteckt im mdat "
# mdat: Video- und Ton-Chunks verschachtelt, dazwischen Ort, Zeitcode und versteckte Bytes
LAYOUT = [("v", (0, 1, 2)), ("a", (0, 1, 2)), ("m", 0), ("t", 0), ("j", None), ("v", (3, 4, 5)), ("m", 1),
          ("a", (3, 4, 5))]
SAMPLES = {"v": VIDEO, "a": AUDIO, "m": META, "t": TMCD}


def _qt_hdlr(comp: bytes, sub: bytes, name: bytes) -> bytes:
    """QuickTime-Handler: Komponententyp und Name als Pascal-String."""
    return full(b"hdlr", 0, 0, comp, sub, b"appl", bytes(8), bytes([len(name)]) + name)


def _stbl(entry: bytes | list[bytes], sizes: list[int], chunks: list[tuple[int, int]], delta: int,
          sync: bool = False, *, descs: list[int] | None = None, stz2: int = 0, extra: bytes = b"") -> bytes:
    """chunks: [(Offset, Samples im Chunk)]; descs: Sample-Eintrag je Chunk (1-basiert); stz2: Bits je Größe."""
    entries = entry if isinstance(entry, list) else [entry]
    descs = descs or [1] * len(chunks)
    runs: list[tuple[int, int, int]] = []
    for i, ((_o, n), d) in enumerate(zip(chunks, descs), 1):
        if not runs or runs[-1][1:] != (n, d):
            runs.append((i, n, d))
    if stz2:
        packed = struct.pack(f">{len(sizes)}{'H' if stz2 == 16 else 'B'}", *sizes)
        sz = full(b"stz2", 0, 0, bytes(3), bytes([stz2]), struct.pack(">I", len(sizes)), packed)
    else:
        sz = full(b"stsz", 0, 0, struct.pack(f">II{len(sizes)}I", 0, len(sizes), *sizes))
    return box(b"stbl",
               full(b"stsd", 0, 0, struct.pack(">I", len(entries)), *entries),
               full(b"stts", 0, 0, struct.pack(">III", 1, len(sizes), delta)),
               full(b"stss", 0, 0, struct.pack(">II", 1, 1)) if sync else b"",
               full(b"stsc", 0, 0, struct.pack(">I", len(runs)), *(struct.pack(">III", *r) for r in runs)),
               sz,
               full(b"stco", 0, 0, struct.pack(f">I{len(chunks)}I", len(chunks), *(o for o, _n in chunks))),
               extra)


def _tkhd(tid: int, dur: int, width: int = 0, height: int = 0, volume: int = 0, group: int = 0) -> bytes:
    return full(b"tkhd", 0, 3, struct.pack(">IIIII", T, T + 1, tid, 0, dur), bytes(8),
                struct.pack(">hhhH", 0, group, volume, 0), MATRIX, struct.pack(">II", width << 16, height << 16))


def _dinf(*entries: bytes) -> bytes:
    entries = entries or (full(b"alis", 0, 1),)
    return box(b"dinf", full(b"dref", 0, 0, struct.pack(">I", len(entries)), *entries))


def _trak(tid: int, handler: bytes, name: bytes, mhd: bytes, stbl: bytes, *, extra: bytes = b"", w: int = 0,
          h: int = 0, scale: int = 600, dinf: bytes = b"", group: int = 0) -> bytes:
    return box(b"trak",
               _tkhd(tid, 3000, w, h, 0x100 if handler == b"soun" else 0, group),
               extra,
               box(b"mdia",
                   full(b"mdhd", 0, 0, struct.pack(">IIIIHH", T, T + 2, scale, 6 * 100, 0x55C4, 0)),
                   _qt_hdlr(b"mhlr", handler, name),
                   box(b"minf", mhd, _qt_hdlr(b"dhlr", b"alis", b"Core Media Data Handler RMCANARY"),
                       dinf or _dinf(), stbl)),
               box(b"meta", full(b"hdlr", 0, 0, bytes(4), b"mdta", bytes(12), b"\0"),
                   box(b"keys", struct.pack(">II", 0, 1), box(b"mdta", b"com.apple.quicktime.camera.lens_model")),
                   box(b"ilst", box(struct.pack(">I", 1), box(b"data", struct.pack(">II", 1, 0),
                                                             b"RMCANARY iPhone back camera")))))


def _avc1(vendor: bool, *, dref: int = 1, pps: bytes = b"\x68\xeb\xe3\xcb", typ: bytes = b"avc1",
          extra: bytes = b"") -> bytes:
    avcc = box(b"avcC", bytes([1, 0x64, 0, 0x1F, 0xFF, 0xE1]), struct.pack(">H", 4), b"\x67\x64\x00\x1f",
               b"\x01", struct.pack(">H", len(pps)), pps)
    uuid = box(b"uuid", bytes.fromhex("6D1D9B0542D544E680E2141DAFF757B2"), b"Herstellerdaten") if vendor else b""
    return box(typ, bytes(6), struct.pack(">H", dref), bytes(16), struct.pack(">HH", 320, 240),
               struct.pack(">II", 0x480000, 0x480000), bytes(4), struct.pack(">H", 1),
               bytes([5]) + b"H.264" + bytes(26), struct.pack(">Hh", 0x18, -1),
               avcc, box(b"colr", b"nclx", struct.pack(">HHHB", 1, 1, 1, 0)), box(b"pasp", struct.pack(">II", 1, 1)),
               uuid, extra)


# Untertitel: Handler → (Sample-Eintrag, Medienkopf); Inhalt wie bei Drohnen von DJI (Ort und Uhrzeit im Text)
SUBS = [b"\x00\x3a2026-12-05 16:43:56 GPS (19.5756, 47.1372, 18) ISO 100 Shutter 1000",
        b"\x00\x3a2026-12-05 16:43:57 GPS (19.5757, 47.1373, 18) ISO 100 Shutter 1000"]
WVTT = [box(b"vttc", box(b"payl", b"Untertitel Zeile 1")), box(b"vtte")]


def _sub_entry(kind: bytes) -> tuple[bytes, bytes]:
    if kind == b"tx3g":
        return (box(b"tx3g", bytes(6), struct.pack(">H", 1), struct.pack(">I", 0), b"\x01\xff", bytes(4), bytes(8),
                    struct.pack(">HHHBBI", 0, 0, 1, 0, 18, 0xFFFFFFFF),
                    box(b"ftab", struct.pack(">HHB", 1, 1, 5), b"Serif")), full(b"nmhd", 0, 0))
    if kind == b"wvtt":
        return box(b"wvtt", bytes(6), struct.pack(">H", 1), box(b"vttC", b"WEBVTT")), full(b"sthd", 0, 0)
    # QuickTime-Text: Anzeige-Flags, Ausrichtung, Farben, Textfeld, Schrift (Pascal-String)
    return (box(b"text", bytes(6), struct.pack(">H", 1), struct.pack(">Ii", 0, 0), bytes(6), bytes(8), bytes(8),
                struct.pack(">HHBH", 0, 0, 0, 0), bytes(6), b"\x09Helvetica"),
            box(b"gmhd", full(b"gmin", 0, 0, bytes(12)), box(b"text", MATRIX)))


def _moov(off: dict[str, list[tuple[int, int]]], vendor: bool, *, stz2: bool = False, stsd2: bool = False,
          shared: bool = False, subs: tuple[bytes, bytes] | None = None, extern: bool = False,
          crypt: bool = False) -> bytes:
    mp4a = box(b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHHI", 2, 16, 0, 0, 44100 << 16),
               esds())
    mebx = box(b"mebx", bytes(6), struct.pack(">H", 1),
               box(b"keys", box(struct.pack(">I", 1), box(b"keyd", b"mdta",
                                                          b"com.apple.quicktime.location.ISO6709"),
                                box(b"dtyp", struct.pack(">I", 0), struct.pack(">I", 1)))))
    tmcd = box(b"tmcd", bytes(6), struct.pack(">H", 1), bytes(4), struct.pack(">IIIBB", 0, 600, 20, 30, 0),
               box(b"name", struct.pack(">HH", 8, 0), b"RMCANARY"))
    v_entry: bytes | list[bytes] = _avc1(vendor)
    v_descs, v_dinf, v_extra = None, b"", b""
    if stsd2:  # zwei Sample-Einträge (z. B. Wechsel der Auflösung), der zweite mit eigenem Datenverweis
        v_entry = [_avc1(vendor), _avc1(vendor, dref=2, pps=b"\x68\xee\x3c\x80")]
        v_descs = [1, 2]
        v_dinf = _dinf(full(b"alis", 0, 1), full(b"url ", 0, 1))
    if extern:  # Bilddaten in einer anderen Datei (Referenzfilm)
        v_dinf = _dinf(full(b"url ", 0, 0, b"file:///C:/Users/Mustermann/RMCANARY.mov\0"))
    if crypt:  # Common Encryption: Nebeninformationen (saiz/saio) mit absoluten Offsets
        sinf = box(b"sinf", box(b"frma", b"avc1"), full(b"schm", 0, 0, b"cenc", struct.pack(">I", 0x10000)),
                   box(b"schi", full(b"tenc", 0, 0, bytes(2), b"\x01\x08", bytes(16))))
        v_entry = _avc1(vendor, typ=b"encv", extra=sinf)
        v_extra = full(b"saiz", 0, 0, bytes([8]), struct.pack(">I", 6)) + full(b"saio", 0, 0, struct.pack(">II", 1, 0))
    v = _trak(1, b"vide", b"Core Media Video", full(b"vmhd", 0, 1, bytes(8)),
              _stbl(v_entry, [len(x) for x in VIDEO], [(o, 3) for o, _ in off["v"]], 100, sync=True, descs=v_descs,
                    stz2=16 if stz2 else 0, extra=v_extra),
              extra=box(b"tref", box(b"tmcd", struct.pack(">I", 4))), w=320, h=240, dinf=v_dinf)
    a_stbl = _stbl(mp4a, [len(x) for x in AUDIO], [(o, 3) for o, _ in off["a"]], 1024, stz2=8 if stz2 else 0)
    a = _trak(2, b"soun", b"Core Media Audio", full(b"smhd", 0, 0, bytes(4)), a_stbl, scale=44100,
              group=1 if shared else 0)
    m = _trak(3, b"meta", b"Core Media Metadata", full(b"nmhd", 0, 0),
              _stbl(mebx, [len(x) for x in META], [(o, 1) for o, _ in off["m"]], 300),
              extra=box(b"tref", box(b"cdsc", struct.pack(">I", 1))))
    t = _trak(4, b"tmcd", b"Core Media Time Code", box(b"gmhd", full(b"gmin", 0, 0, bytes(12))),
              _stbl(tmcd, [len(x) for x in TMCD], [(o, 1) for o, _ in off["t"]], 600))
    more = []
    if shared:  # zweite Tonspur (andere Sprache, gleiche Gruppe), teilt sich die Chunks mit Spur 2
        more.append(_trak(5, b"soun", b"Core Media Audio", full(b"smhd", 0, 0, bytes(4)), a_stbl, scale=44100,
                          group=1))
    if subs:
        entry, mhd = _sub_entry(subs[1])
        samples = WVTT if subs[1] == b"wvtt" else SUBS
        more.append(_trak(6, subs[0], b"Core Media Text", mhd,
                          _stbl(entry, [len(x) for x in samples], [(o, 1) for o, _ in off["s"]], 600)))
    loc = b"+47.1372+019.5756+520.000/"
    keys = [b"com.apple.quicktime.location.ISO6709", b"com.apple.quicktime.make", b"com.apple.quicktime.model",
            b"com.apple.quicktime.software", b"com.apple.quicktime.creationdate"]
    vals = [loc, b"Apple", b"iPhone RMCANARY", b"18.1 Mustermann", b"2026-12-05T16:43:56+0100"]
    meta = box(b"meta", full(b"hdlr", 0, 0, bytes(4), b"mdta", bytes(12), b"\0"),
               full(b"keys", 0, 0, struct.pack(">I", len(keys)), *(box(b"mdta", k) for k in keys)),
               box(b"ilst", *(box(struct.pack(">I", i), box(b"data", struct.pack(">II", 1, 0), val))
                              for i, val in enumerate(vals, 1))))
    udta = box(b"udta", box(b"\xa9xyz", struct.pack(">HH", len(loc), 0x15C7), loc),
               box(b"\xa9mak", struct.pack(">HH", 5, 0x15C7), b"Apple"),
               box(b"\xa9swr", struct.pack(">HH", 14, 0), b"RMCANARY 18.1."))
    mvhd = full(b"mvhd", 0, 0, struct.pack(">IIII", T, T + 5, 600, 3000), struct.pack(">IH", 0x10000, 0x100),
                bytes(10), MATRIX, bytes(24), struct.pack(">I", 7 if more else 5))
    return box(b"moov", mvhd, v, a, m, t, *more, meta, udta)


def mov(path: Path, *, ftyp: bool = True, moov_first: bool = False, mp4: bool = False, vendor: bool = False,
        mdat: str = "eins", subs: tuple[bytes, bytes] | None = None, tail: bool = True, **opts) -> Path:
    """mdat: „eins“, „zwei“ (Daten auf zwei mdat verteilt), „64“ (64-Bit-Größe), „null“ (Größe 0 = bis Dateiende,
    nur mit ``moov_first``). subs: (Handler, Sample-Eintrag) einer Untertitelspur, z. B. (b"sbtl", b"tx3g").
    opts: stz2, stsd2 (zwei Sample-Einträge und Datenverweise), shared (zweite Tonspur mit denselben Chunks),
    extern (Datenverweis auf andere Datei), crypt (verschlüsselt, saiz/saio)."""
    layout = list(LAYOUT)
    if subs:
        layout[2:2] = [("s", 0)]
        layout.append(("s", 1))
    samples = {**SAMPLES, "s": WVTT if subs and subs[1] == b"wvtt" else SUBS}
    payload = b""
    split = 0
    rel: dict[str, list[tuple[int, int]]] = {k: [] for k in samples}
    for n, (kind, which) in enumerate(layout):
        if n == 5:
            split = len(payload)  # bei „zwei“: hier beginnt das zweite mdat
        if kind == "j":
            payload += JUNK
            continue
        idx = which if isinstance(which, tuple) else (which,)
        rel[kind].append((len(payload), len(idx)))
        payload += b"".join(samples[kind][i] for i in idx)
    if mdat == "zwei":
        boxes = box(b"mdat", payload[:split]) + box(b"mdat", payload[split:])
    elif mdat == "64":
        boxes = struct.pack(">I4sQ", 1, b"mdat", len(payload) + 16) + payload
    elif mdat == "null":
        assert moov_first
        boxes = struct.pack(">I4s", 0, b"mdat") + payload
    else:
        boxes = box(b"mdat", payload)
    hdr = 16 if mdat == "64" else 8
    if mp4:
        head = box(b"ftyp", b"isom", struct.pack(">I", 0x200), b"isomiso2avc1mp41")
    else:
        head = (box(b"ftyp", b"qt  ", struct.pack(">I", 0), b"qt  ") if ftyp else b"") + box(b"wide")

    def moov(base: int) -> bytes:
        def at(o: int) -> int:
            return base + o + (8 if mdat == "zwei" and o >= split else 0)
        return _moov({k: [(at(o), n) for o, n in v] for k, v in rel.items()}, vendor, subs=subs, **opts)

    end = b"RMCANARY angehaengt" if tail else b""
    if moov_first:
        base = len(head) + len(moov(0)) + hdr
        data = head + moov(base) + boxes + end
    else:
        base = len(head) + hdr
        data = head + boxes + moov(base) + end
    path.write_bytes(data)
    return path


def cmov(path: Path) -> Path:
    """QuickTime mit komprimiertem Kopf (``cmov``, zlib), wie alte QuickTime-Versionen ihn schrieben."""
    import zlib
    inner = zlib.compress(box(b"moov", box(b"udta", box(b"\xa9nam", b"RMCANARY"))))
    moov = box(b"moov", box(b"cmov", box(b"dcom", b"zlib"),
                            box(b"cmvd", struct.pack(">I", len(inner) + 100), inner)))
    path.write_bytes(box(b"ftyp", b"qt  ", bytes(4), b"qt  ") + moov + box(b"mdat", b"Daten"))
    return path
