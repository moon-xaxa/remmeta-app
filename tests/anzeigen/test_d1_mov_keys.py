"""Befund D1: iPhone-MOV mit zwei ``meta/keys``-Tabellen (Spur und ``moov``) bekam im ``moov`` die Schlüsselnamen
der ersten Tabelle; der Ort stand unter einem falschen Namen und war nicht heikel. Datei hier nachgebaut."""

from __future__ import annotations

import struct

from remmeta.inspect import formats
from remmeta.inspect.universal.structure import text_kind


def _box(typ: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I", 8 + len(body)) + typ + body


def _meta(names: list[str], values: list[str]) -> bytes:
    keys = _box(b"keys", b"\0\0\0\0", struct.pack(">I", len(names)),
                *(_box(b"mdta", n.encode()) for n in names))
    items = [_box(struct.pack(">I", i + 1), _box(b"data", struct.pack(">II", 1, 0), v.encode()))
             for i, v in enumerate(values)]
    return _box(b"meta", _box(b"hdlr", b"\0" * 8, b"mdta", b"\0" * 12), keys, _box(b"ilst", *items))


def test_two_keys_tables() -> None:
    track = _box(b"trak", _meta(["com.apple.quicktime.camera.focal_length.35mm_equivalent"], ["24"]))
    moov = _box(b"moov", track, _meta(["com.apple.quicktime.make", "com.apple.quicktime.location.ISO6709"],
                                      ["Apple", "+47.4928+019.4932+036.546/"]))
    data = _box(b"ftyp", b"qt  \0\0\0\0qt  ") + moov
    texts = dict(formats.parse_isobmff(memoryview(data), 0, len(data)).texts)
    assert texts["Metadaten com.apple.quicktime.camera.focal_length.35mm_equivalent"] == "24"
    assert texts["Metadaten com.apple.quicktime.make"] == "Apple"
    place = "Metadaten com.apple.quicktime.location.ISO6709"
    assert texts[place] == "+47.4928+019.4932+036.546/"
    assert text_kind(place, texts[place])[0] == "warn"
    assert text_kind("Metadaten irgendwas", "+47.4928+019.4932/")[0] == "warn"  # Ort auch unter fremdem Namen
