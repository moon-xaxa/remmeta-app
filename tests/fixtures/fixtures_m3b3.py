"""Testdateien für M3b3 (fragmentierte MP4), in reinem Python gebaut, nur ausgedachte Daten.

``fmp4``: aufgebaut wie eine Aufnahme im Fragment-Modus (OBS, DASH/CMAF): ``ftyp``, ``free``, ``prft``
(Uhrzeit der Kodierung), ``moov`` mit ``mvex`` (Vorgaben je Spur) und leeren Sample-Tabellen, ``sidx``, zwei
Fragmente (``moof`` + ``mdat``), ``emsg`` dazwischen, ``mfra`` hinten, angehängte Daten. Spuren: Video (1), Ton (2),
Ortsspur (3, ``mebx`` mit Koordinaten in den Samples). Lockvögel („RMCANARY“, „Mustermann“, 47.1372/19.5756) in
``udta``, ``meta``, Handler-Namen, ``uuid`` im ``traf``, ``emsg``, Ortsspur, versteckten Bytes im ``mdat`` und
angehängten Daten.

Reihenfolge der ``traf`` je ``moof``: Video, Ort, Ton – so liegt die entfernte Ortsspur zwischen zwei Spuren, die
bleiben. ``base`` bestimmt, wie der Ton-``traf`` seine Daten findet:
- „moof“: default-base-is-moof (OBS, ffmpeg mit ``+default_base_moof``)
- „explicit“: eigene Basis im ``tfhd`` (ältere ffmpeg-Versionen, Smooth Streaming)
- „spec“: keine Angabe → nach Norm ab dem Ende der Daten des vorigen ``traf``
- „relative“: keine Angabe, Versatz trotzdem ab ``moof`` (so schreiben manche Werkzeuge, so liest Chromium)
``implicit``: Ton-``trun`` ohne Daten-Versatz (Daten folgen direkt auf die Ortsdaten, Norm-Regel).
"""

from __future__ import annotations

import struct
from pathlib import Path

import fixtures_m3b1 as F1
from fixtures_m3a2 import MATRIX, T, box, esds, full

VIDEO = [[b"\x00\x00\x00\x10" + bytes([0x65 if i == 0 else 0x41]) + b"Fragment %d Bild %d " % (f, i) * (3 + i)
          for i in range(2)] for f in range(2)]
AUDIO = [[bytes([0x21, i]) + b"AAC %d/%d " % (f, i) * (2 + i) for i in range(3)] for f in range(2)]
META = [[b"\x00\x00\x00\x24\x00\x00\x00\x01RMCANARY +47.1372+019.5756+520.000/"] for _ in range(2)]
JUNK = b"RMCANARY versteckt im mdat "


def _stbl(entry: bytes) -> bytes:
    """Leere Sample-Tabellen (alle Samples stehen in den Fragmenten)."""
    return box(b"stbl", full(b"stsd", 0, 0, struct.pack(">I", 1), entry), full(b"stts", 0, 0, bytes(4)),
               full(b"stsc", 0, 0, bytes(4)), full(b"stsz", 0, 0, bytes(8)), full(b"stco", 0, 0, bytes(4)))


def _moov(crypt: bool) -> bytes:
    mp4a = box(b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHHI", 2, 16, 0, 0, 44100 << 16),
               esds())
    mebx = box(b"mebx", bytes(6), struct.pack(">H", 1),
               box(b"keys", box(struct.pack(">I", 1), box(b"keyd", b"mdta", b"com.apple.quicktime.location.ISO6709"))))
    avc1 = F1._avc1(False)
    if crypt:
        sinf = box(b"sinf", box(b"frma", b"avc1"), full(b"schm", 0, 0, b"cenc", struct.pack(">I", 0x10000)),
                   box(b"schi", full(b"tenc", 0, 0, bytes(2), b"\x01\x08", bytes(16))))
        avc1 = F1._avc1(False, typ=b"encv", extra=sinf)
    v = F1._trak(1, b"vide", b"Core Media Video", full(b"vmhd", 0, 1, bytes(8)), _stbl(avc1), w=320, h=240)
    a = F1._trak(2, b"soun", b"Core Media Audio", full(b"smhd", 0, 0, bytes(4)), _stbl(mp4a), scale=44100)
    m = F1._trak(3, b"meta", b"Core Media Metadata", full(b"nmhd", 0, 0), _stbl(mebx))
    trex = [full(b"trex", 0, 0, struct.pack(">IIIII", tid, 1, dur, 0, 0)) for tid, dur in ((1, 100), (2, 1024),
                                                                                               (3, 300))]
    mvex = box(b"mvex", full(b"mehd", 0, 0, struct.pack(">I", 1200)), *trex)
    udta = box(b"udta", box(b"\xa9xyz", struct.pack(">HH", 26, 0x15C7), b"+47.1372+019.5756+520.000/"),
               box(b"\xa9swr", struct.pack(">HH", 17, 0), b"OBS RMCANARY 31.0"))
    mvhd = full(b"mvhd", 0, 0, struct.pack(">IIII", T, T + 5, 600, 0), struct.pack(">IH", 0x10000, 0x100),
                bytes(10), MATRIX, bytes(24), struct.pack(">I", 4))
    return box(b"moov", mvhd, v, a, m, mvex, udta)


def _trun(sizes: list[int], offset: int | None, dur: int | None = None) -> bytes:
    flags = 0x200 | (1 if offset is not None else 0) | (0x100 if dur else 0)
    body = struct.pack(">I", len(sizes)) + (struct.pack(">i", offset) if offset is not None else b"")
    body += b"".join((struct.pack(">I", dur) if dur else b"") + struct.pack(">I", s) for s in sizes)
    return full(b"trun", 0, flags, body)


def _fragment(n: int, start: int, base: str, implicit: bool, crypt: bool) -> bytes:
    """moof + mdat des Fragments ``n`` ab Dateiposition ``start``."""
    junk = b"" if implicit else JUNK
    v, m, a = VIDEO[n], META[n], AUDIO[n]
    payload = b"".join(v) + b"".join(m) + junk + b"".join(a)
    pos_v, pos_m = 0, len(b"".join(v))
    pos_a = pos_m + len(b"".join(m)) + len(junk)

    def moof(size: int) -> bytes:
        data = start + size + 8  # Beginn des mdat-Inhalts
        tfdt = [full(b"tfdt", 1, 0, struct.pack(">Q", n * x)) for x in (200, 3072, 300)]
        vt = box(b"traf", full(b"tfhd", 0, 0x20000, struct.pack(">I", 1)), tfdt[0],
                 _trun([len(x) for x in v], data + pos_v - start),
                 box(b"uuid", bytes.fromhex("6D1D9B0542D544E680E2141DAFF757B2"), b"RMCANARY Mustermann"),
                 full(b"senc", 0, 0, bytes(4)) if crypt else b"")
        mt = box(b"traf", full(b"tfhd", 0, 0x20000, struct.pack(">I", 3)), tfdt[2],
                 _trun([len(x) for x in m], data + pos_m - start))
        end_m = data + pos_m + len(m[0])
        if base == "moof":
            tfhd, off = full(b"tfhd", 0, 0x20000, struct.pack(">I", 2)), data + pos_a - start
        elif base == "explicit":
            tfhd, off = full(b"tfhd", 0, 1, struct.pack(">IQ", 2, 0)), data + pos_a  # Basis 0 = Dateianfang
        elif base == "spec":
            tfhd, off = full(b"tfhd", 0, 0, struct.pack(">I", 2)), data + pos_a - end_m
        else:  # relative
            tfhd, off = full(b"tfhd", 0, 0, struct.pack(">I", 2)), data + pos_a - start
        at = box(b"traf", tfhd, tfdt[1], _trun([len(x) for x in a], None if implicit else off, 1024))
        return box(b"moof", full(b"mfhd", 0, 0, struct.pack(">I", n + 1)), vt, mt, at)

    size = len(moof(0))
    return moof(size) + box(b"mdat", payload)


def fmp4(path: Path, *, base: str = "moof", implicit: bool = False, crypt: bool = False) -> Path:
    head = box(b"ftyp", b"iso6", bytes(4), b"iso6dashcmfc") + box(b"free", b"RMCANARY")
    head += full(b"prft", 1, 0, struct.pack(">IQQ", 1, 0xEB0A_1234_0000_0000, 0))
    head += _moov(crypt)
    sidx_len = 8 + 4 + 8 + 8 + 4 + 2 * 12
    emsg = full(b"emsg", 0, 0, b"urn:mpeg:dash:event\0\0", struct.pack(">IIII", 1000, 0, 0, 1), b"RMCANARY Mustermann")
    frags, pos = [], len(head) + sidx_len
    for n in range(2):
        f = _fragment(n, pos, base, implicit, crypt)
        frags.append((pos, f))
        pos += len(f)
        if n == 0:
            frags.append((pos, emsg))
            pos += len(emsg)
    # sidx: zwei Verweise (Fragment 1 samt emsg, Fragment 2)
    sizes = [frags[1][0] + len(emsg) - frags[0][0], len(frags[2][1])]
    sidx = full(b"sidx", 0, 0, struct.pack(">IIII", 1, 600, 0, 0), struct.pack(">HH", 0, 2),
                *(struct.pack(">III", s, 200, 0x90000000) for s in sizes))
    assert len(sidx) == sidx_len
    tfra = full(b"tfra", 1, 0, struct.pack(">III", 1, 0, 2),
                *(struct.pack(">QQBBB", n * 200, frags[i][0], 1, 1, 1) for n, i in enumerate((0, 2))))
    mfra = box(b"mfra", tfra, full(b"mfro", 0, 0, struct.pack(">I", len(tfra) + 24)))
    path.write_bytes(head + sidx + b"".join(f for _p, f in frags) + mfra + b"RMCANARY angehaengt")
    return path


def segment(path: Path) -> Path:
    """Nur ein Teilstück eines DASH-Streams (styp, moof, mdat) ohne Spurbeschreibung."""
    data = fmp4(path).read_bytes()
    i = data.index(b"moof") - 4
    path.write_bytes(box(b"styp", b"msdh", bytes(4), b"msdhmsix") + data[i:i + len(_fragment(0, 0, "moof", False,
                                                                                               False))])
    return path
