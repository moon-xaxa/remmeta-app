"""Testdateien für M3b2 (MKV/WebM ohne ffmpeg), in reinem Python gebaut, nur ausgedachte Daten.

``mkv``: aufgebaut wie eine mkvmerge-Datei (SeekHead, Info, Tracks, Cluster, Cues, Chapters, Tags, Attachments) mit
Lockvögeln („RMCANARY“, „Mustermann“, Ort 47.1372) an allen typischen Stellen: Titel, Erstellzeit, Muxing-/Writing-
App, Segment-Kennung und Dateiname, Spur- und Codec-Namen, Metadaten-Spur (Ort) samt Blöcken, Füllbereiche
(``Void``) mit Inhalt, Kapitel, Tags, Anhang (Schrift), unbekanntes Element, angehängte Daten. Die Cues zeigen auf
Cluster und Blöcke (``CueRelativePosition``).

``live``: wie eine Browser-Aufnahme (MediaRecorder, DocType ``webm``): Segment und Cluster ohne Größenangabe,
kein SeekHead, keine Cues; optional am Ende abgeschnitten.
"""

from __future__ import annotations

import struct
from pathlib import Path

from remmeta.handlers.mkvelements import enc_id, enc_size

UNKNOWN = b"\x01\xff\xff\xff\xff\xff\xff\xff"


def el(eid: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return enc_id(eid) + enc_size(len(body)) + body


def el8(eid: int, *parts: bytes) -> bytes:
    """Mit 8-Byte-Größe (wie ffmpeg/mkvmerge bei Segment und Cluster)."""
    body = b"".join(parts)
    return enc_id(eid) + (len(body) | (1 << 56)).to_bytes(8, "big") + body


def u(eid: int, v: int, n: int = 0) -> bytes:
    n = n or max(1, (v.bit_length() + 7) // 8)
    return el(eid, v.to_bytes(n, "big"))


def s(eid: int, text: str) -> bytes:
    return el(eid, text.encode())


def f64(eid: int, v: float) -> bytes:
    return el(eid, struct.pack(">d", v))


def block(track: int, rel: int, payload: bytes, key: bool = True, lacing: int = 0) -> bytes:
    """lacing: 0 keins, 1 Xiph, 2 fest, 3 EBML (zwei Frames je Block)."""
    flags = (0x80 if key else 0) | lacing << 1
    if lacing:
        a, b = payload[:len(payload) // 2], payload[len(payload) // 2:]
        if lacing == 2:
            b = b[:len(a)]
            head = b"\x01"
        elif lacing == 1:
            head = b"\x01" + b"\xff" * (len(a) // 255) + bytes([len(a) % 255])
        else:
            head = b"\x01" + enc_size(len(a))
        payload = head + a + b
    return bytes([0x80 | track]) + struct.pack(">hB", rel, flags) + payload


VIDEO = [b"H264-Bild-%02d " % i * (3 + i) for i in range(6)]
AUDIO = [b"Opus-Ton-%02d " % i * (2 + i) for i in range(6)]
SUBS = [b"Untertitel Zeile 1", b"Untertitel Zeile 2"]
GPS = [b"RMCANARY GPS +47.1372+019.5756 Mustermann", b"RMCANARY GPS +47.1373+019.5757"]


def header(doctype: str = "matroska", void: bool = True) -> bytes:
    return el(0x1A45DFA3, u(0x4286, 1), u(0x42F7, 1), u(0x42F2, 4), u(0x42F3, 8), s(0x4282, doctype),
              u(0x4287, 4), u(0x4285, 2), el(0xEC, b"RMCANARY") if void else b"")


def _info(full: bool) -> bytes:
    extra = [s(0x7BA9, "RMCANARY Urlaub bei Mustermann"), u(0x4461, 789_000_000_000_000_000, 8),
             el(0x73A4, b"RMCANARY-UUID-16"), s(0x7384, "RMCANARY_Mustermann.mkv"), el(0xBF, b"\x01\x02\x03\x04"),
             s(0x7E7E, "RMCANARY unbekannt")] if full else []
    return el(0x1549A966, u(0x2AD7B1, 1_000_000), *extra[:2], f64(0x4489, 2000.0),
              s(0x4D80, "libebml v1.4.4 + libmatroska v1.7.1 RMCANARY"),
              s(0x5741, "mkvmerge v80.0 ('Mustermann') 64-bit"), *extra[2:])


def _encodings() -> tuple[bytes, bytes]:
    """(Header-Kompression für Bild, Verschlüsselung für Ton) – technische Angaben, bleiben unverändert."""
    comp = el(0x6D80, el(0x6240, u(0x5031, 0), u(0x5032, 1), u(0x5033, 0),
                         el(0x5034, u(0x4254, 3), el(0x4255, b"\x00\x00\x00"))))
    enc = el(0x6D80, el(0x6240, u(0x5031, 0), u(0x5032, 1), u(0x5033, 1),
                        el(0x5035, u(0x47E1, 5), el(0x47E2, bytes(range(16))), el(0x47E7, u(0x47E8, 1)))))
    return comp, enc


def _tracks(full: bool, encodings: bool = False) -> bytes:
    comp, enc = _encodings() if encodings else (b"", b"")
    video = el(0xAE, u(0xD7, 1), u(0x73C5, 0x1111), u(0x83, 1), s(0x86, "V_MPEG4/ISO/AVC"),
               el(0x63A2, b"\x01avcC-Daten"), s(0x536E, "RMCANARY Kamera Mustermann" if full else "Kamera"),
               s(0x22B59C, "und"),
               el(0xE0, u(0xB0, 320), u(0xBA, 240), el(0xEC, b"RMCANARY im Void")),
               u(0x23E383, 33_333_333), comp)
    audio = el(0xAE, u(0xD7, 2), u(0x73C5, 0x2222), u(0x83, 2), s(0x86, "A_OPUS"), el(0x63A2, b"OpusHead\x01\x02"),
               s(0x258688, "Lavf RMCANARY"), u(0x56AA, 6_500_000), u(0x56BB, 80_000_000),
               el(0xE1, f64(0xB5, 48000.0), u(0x9F, 2)), enc)
    if not full:
        return el(0x1654AE6B, video, audio)
    subs = el(0xAE, u(0xD7, 3), u(0x73C5, 0x3333), u(0x83, 0x11), s(0x86, "S_TEXT/UTF8"), s(0x22B59C, "ger"),
              s(0x536E, "Deutsch (RMCANARY)"), u(0x7446, 0x9999))
    meta = el(0xAE, u(0xD7, 4), u(0x73C5, 0x4444), u(0x83, 0x21), s(0x86, "D_RMCANARY/GPS"),
              s(0x536E, "RMCANARY Ort"))
    return el(0x1654AE6B, video, audio, subs, meta)


def _clusters(full: bool, sizes=el8, extras: bool = False) -> tuple[list[bytes], int]:
    """Zwei Cluster; je Cluster 3 Bild- und 3 Tonblöcke (verschachtelt), dazu Untertitel und Ort.
    Dazu die Lage der BlockGroup im zweiten Cluster (relativ zum Beginn der Cluster-Daten).
    extras: Tonblöcke mit Lacing (Xiph, fest, EBML), BlockGroup mit BlockAdditions, veralteter EncryptedBlock."""
    out, rel = [], 0
    for c in range(2):
        kids = [el(0xBF, b"\xaa\xbb\xcc\xdd")] if full else []
        kids.append(u(0xE7, c * 1000))
        if full:
            kids.append(u(0xA7, 4242))  # Position
        for i in range(3):
            n = c * 3 + i
            if i == 1 and c == 1:  # BlockGroup mit ReferenceBlock und unbekanntem Kind
                rel = sum(map(len, kids))
                kids.append(el(0xA0, el(0xA1, block(1, i * 33, VIDEO[n], False)), el(0xFB, b"\xdf"),
                               el(0xC8, b"RMCANARY") if full else b""))
            else:
                kids.append(el(0xA3, block(1, i * 33, VIDEO[n], i == 0)))
            kids.append(el(0xA3, block(2, i * 20, AUDIO[n], lacing=i + 1 if extras else 0)))
            if full and i == 1:
                kids.append(el(0xA3, block(4, i * 20, GPS[c])))
        if full:
            kids.append(el(0xA0, el(0xA1, block(3, 50, SUBS[c])), u(0x9B, 900)))
            kids.append(el(0xEC, b"RMCANARY Rest im Cluster"))
            kids.append(el(0xA3, block(9, 0, b"RMCANARY Spur 9 gibt es nicht")))
        if extras:
            kids.append(el(0xA0, el(0xA1, block(1, 90, b"Bild mit Zusatz")),
                           el(0x75A1, el(0xA6, u(0xEE, 4), el(0xA5, b"HDR-Zusatzdaten")))))
            kids.append(el(0xAF, b"RMCANARY verschluesselter Block (veraltet)"))
        out.append(sizes(0x1F43B675, *kids))
    return out, rel


def _seek(entries: list[tuple[int, int]]) -> bytes:
    return el(0x114D9B74, *(el(0x4DBB, el(0x53AB, enc_id(i)), u(0x53AC, p, 4)) for i, p in entries))


def _layout(order: list[str], make: dict) -> bytes:
    """Elemente in ``order`` aneinanderhängen; ``make[name](pos)`` baut ein Element mit den Positionen aller
    (relativ zum Beginn der Segment-Daten). Wiederholt, bis die Positionen stimmen."""
    pos = dict.fromkeys([*order, "ende"], 0)
    for _ in range(6):
        parts = {k: make[k](pos) for k in order}
        new, p = {}, 0
        for k in order:
            new[k] = p
            p += len(parts[k])
        new["ende"] = p
        if new == pos:
            break
        pos = new
    return b"".join(parts[k] for k in order)


def segment(*, full: bool = True, cues_first: bool = False, seekhead2: bool = False, extras: bool = False,
            encodings: bool = False, empty_clusters: bool = False) -> bytes:
    """Segment wie von mkvmerge. cues_first: Cues vor den Clustern; seekhead2: zweiter SeekHead am Ende (für
    Kapitel, Tags, Anhänge); extras: Lacing, BlockAdditions, EncryptedBlock, CueCodecState/CueReference;
    encodings: ContentEncodings (Kompression, Verschlüsselung); empty_clusters: Cluster nur mit Zeitstempel (Cues
    zeigen darauf) und Cluster mit Größe 0."""
    info, tracks, (clusters, rel) = _info(full), _tracks(full, encodings), _clusters(full, extras=extras)
    chapters = el(0x1043A770, el(0x45B9, el(0xB6, u(0x73C4, 1), u(0x91, 0),
                                            el(0x80, s(0x85, "RMCANARY Kapitel Mustermann")))))
    tags = el(0x1254C367, el(0x7373, el(0x63C0), el(0x67C8, s(0x45A3, "ENCODER"), s(0x4487, "RMCANARY Lavf")),
                             el(0x67C8, s(0x45A3, "DATE_RECORDED"), s(0x4487, "2026-12-01 Mustermann"))))
    attach = el(0x1941A469, el(0x61A7, s(0x466E, "RMCANARY_Schrift.ttf"), s(0x4660, "font/ttf"),
                                el(0x465C, b"RMCANARY Schriftdaten"), u(0x46AE, 7)))
    void = el(0xEC, b"RMCANARY im Void " * 2)
    names = ["c0", "c1"]
    make = {"void": lambda p: void, "info": lambda p: info, "tracks": lambda p: tracks, "c0": lambda p: clusters[0],
            "c1": lambda p: clusters[1], "chapters": lambda p: chapters, "tags": lambda p: tags,
            "attach": lambda p: attach}
    if empty_clusters:
        names += ["c2", "c3"]
        make["c2"] = lambda p: el8(0x1F43B675, u(0xE7, 3000))
        make["c3"] = lambda p: enc_id(0x1F43B675) + b"\x80"

    def cues(p: dict) -> bytes:
        extra = [u(0xEA, p["c0"]), el(0xDB, u(0x96, 0), u(0x97, p["c0"]))] if extras else []
        return el(0x1C53BB6B,
                  el(0xBB, u(0xB3, 0), el(0xB7, u(0xF7, 1), u(0xF1, p["c0"]))),
                  el(0xBB, u(0xB3, 1033), el(0xB7, u(0xF7, 1), u(0xF1, p["c1"]), u(0xF0, rel), u(0x5378, 3), *extra),
                     *([el(0xB7, u(0xF7, 4), u(0xF1, p["c1"]))] if full else [])),
                  *([el(0xBB, u(0xB3, 3000), el(0xB7, u(0xF7, 1), u(0xF1, p["c2"])))] if empty_clusters else []))

    def seek(p: dict) -> bytes:
        entries = [(0x1549A966, p["info"]), (0x1654AE6B, p["tracks"]), (0x1C53BB6B, p["cues"]),
                   (0x1254C367, p.get("tags", p["ende"]) if not seekhead2 else p["seek2"])]
        if seekhead2:
            entries[-1] = (0x114D9B74, p["seek2"])
        return _seek(entries)

    make.update(cues=cues, seek=seek,
                seek2=lambda p: _seek([(0x1043A770, p["chapters"]), (0x1254C367, p["tags"]),
                                       (0x1941A469, p["attach"])]))
    order = ["seek", "void", "info", "tracks", *(["cues", *names] if cues_first else [*names, "cues"])]
    if full:
        order += ["chapters", "tags", "attach"]
    if seekhead2:
        order.append("seek2")
    return el8(0x18538067, _layout(order, make))


def mkv(path: Path, *, full: bool = True, segments: int = 1, **opts) -> Path:
    """Matroska wie von mkvmerge: SeekHead, Void, Info, Tracks, Cluster, Cues, Chapters, Tags, Attachments.
    segments: mehrere Segmente hintereinander (aneinandergehängte Dateien); opts: siehe ``segment``."""
    data = header() + segment(full=full, **opts) * segments
    if full:
        data += b"RMCANARY angehaengt"
    path.write_bytes(data)
    return path


ASS_HEAD = (b"[Script Info]\r\n; Script generated by Aegisub 3.2.2\r\n; http://www.aegisub.org/\r\n"
            b"Title: Folge 1\r\nOriginal Script: RMCANARY Mustermann\r\nScriptType: v4.00+\r\nPlayResX: 1920\r\n"
            b"PlayResY: 1080\r\n\r\n[Aegisub Project Garbage]\r\n"
            b"Audio File: C:/Users/Mustermann/Videos/RMCANARY.mkv\r\nVideo File: C:/Users/Mustermann/Videos/RMCANARY.mkv\r\n"
            b"Active Line: 3\r\n\r\n[V4+ Styles]\r\nFormat: Name, Fontname, Fontsize\r\nStyle: Default,Arial,48\r\n\r\n"
            b"[Events]\r\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n")
ASS_CLEAN = (b"[Script Info]\r\nTitle: Folge 1\r\nScriptType: v4.00+\r\nPlayResX: 1920\r\nPlayResY: 1080\r\n\r\n"
             b"[V4+ Styles]\r\nFormat: Name, Fontname, Fontsize\r\nStyle: Default,Arial,48\r\n\r\n"
             b"[Events]\r\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n")
# Messwerte als Untertitel, wie Drohnen von DJI sie schreiben
TELEMETRY = [b"FrameCnt: %d 2026-12-05 16:43:5%d [iso: 100] [latitude: 47.137200] [longitude: 19.575600]" % (i, i)
             for i in range(2)]


def single(path: Path, kind: str) -> Path:
    """Nur eine Spurart: „a“ (Ton, .mka), „s“ (ASS-Untertitel mit Aegisub-Kopf, .mks) oder „t“ (Untertitel mit
    Ort und Uhrzeit wie von Drohnen)."""
    if kind == "a":
        entry = el(0xAE, u(0xD7, 1), u(0x73C5, 0x77), u(0x83, 2), s(0x86, "A_FLAC"), el(0x63A2, b"fLaC-Kopf"),
                   s(0x536E, "RMCANARY Mustermann"), el(0xE1, f64(0xB5, 44100.0), u(0x9F, 2)))
        payloads = AUDIO
    elif kind == "s":
        entry = el(0xAE, u(0xD7, 1), u(0x73C5, 0x78), u(0x83, 0x11), s(0x86, "S_TEXT/ASS"), el(0x63A2, ASS_HEAD),
                   s(0x536E, "RMCANARY Mustermann"))
        payloads = [b"%d,0,Default,,0,0,0,,Zeile %d" % (i, i) for i in range(2)]
    else:
        entry = el(0xAE, u(0xD7, 1), u(0x73C5, 0x79), u(0x83, 0x11), s(0x86, "S_TEXT/UTF8"))
        payloads = TELEMETRY
    info = el(0x1549A966, u(0x2AD7B1, 1_000_000), s(0x4D80, "RMCANARY"), s(0x5741, "Mustermann"))
    cluster = el8(0x1F43B675, u(0xE7, 0), *(el(0xA3, block(1, i * 40, x)) for i, x in enumerate(payloads)))
    path.write_bytes(header() + el8(0x18538067, info, el(0x1654AE6B, entry), cluster))
    return path


def live(path: Path, *, cut: int = 0) -> Path:
    """WebM wie aus dem Browser (MediaRecorder): Segment und Cluster ohne Größe, ohne SeekHead und Cues."""
    info = el(0x1549A966, u(0x2AD7B1, 1_000_000), s(0x4D80, "Chrome RMCANARY"), s(0x5741, "Chrome Mustermann"))
    tracks = el(0x1654AE6B,
                el(0xAE, u(0xD7, 1), u(0x73C5, 0x51), u(0x83, 2), s(0x86, "A_OPUS"), el(0x63A2, b"OpusHead"),
                   el(0xE1, f64(0xB5, 48000.0), u(0x9F, 1))),
                el(0xAE, u(0xD7, 2), u(0x73C5, 0x52), u(0x83, 1), s(0x86, "V_VP8"), s(0x536E, "RMCANARY Webcam"),
                   el(0xE0, u(0xB0, 640), u(0xBA, 480))))
    clusters = [enc_id(0x1F43B675) + UNKNOWN + u(0xE7, c * 1000)
                + b"".join(el(0xA3, block(2 - i % 2, i * 10, (VIDEO if i % 2 else AUDIO)[c * 3 + i // 2]))
                           for i in range(6)) for c in range(2)]
    data = header("webm", void=False) + enc_id(0x18538067) + UNKNOWN + info + tracks + b"".join(clusters)
    path.write_bytes(data[:len(data) - cut] if cut else data)
    return path
