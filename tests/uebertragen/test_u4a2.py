"""Ü4a2: Übertragen auf MP3 (eigener ID3v2-Schreiber in ``transfer/audiotags.py``).

Quelle ist das M4A aus M3a2 (iTunes-Titel, -Künstler, Datum), Ziele die MP3-Testdateien aus M3a. Nur ausgedachte
Daten. Randfälle stehen in TESTLISTE.md Abschnitt 3.
"""

from __future__ import annotations

import struct
from pathlib import Path

import fixtures_m3a as A
import fixtures_m3a2 as B

from remmeta.handlers import audio
from remmeta.transfer import audiotags
from remmeta.transfer.apply import apply_plan
from remmeta.transfer.plan import build_plan


def _payload(path: Path) -> str:
    return audio._payload("mp3", path.read_bytes())


def _v24(frames: dict[str, str]) -> bytes:
    def ss(n: int) -> bytes:
        return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])

    body = b"".join(f.encode() + ss(len(t.encode()) + 1) + b"\0\0\x03" + t.encode() for f, t in frames.items())
    return b"ID3\x04\x00\x00" + ss(len(body)) + body


def test_mp3_v23_and_new(tmp_path: Path, exiftool) -> None:
    """Vorhandener ID3v2.3-Tag: Felder ersetzt, andere Frames (Bild, PRIV, eigenes Textfeld) bleiben, Version bleibt,
    Datum als TYER/TDAT/TIME; MP3 ohne Tag bekommt einen neuen 2.3-Tag. Ton unverändert."""
    src = B.m4a(tmp_path / "quelle.m4a")
    tgt = A.mp3(tmp_path / "ziel.mp3")
    sound = _payload(tgt)

    plan = build_plan(src, tgt, preset="alles", et=exiftool)
    assert plan.target.za == "id3"
    res = apply_plan(plan, et=exiftool)
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.status != "ok"])

    meta = exiftool.read(tgt)
    assert meta["ID3v2_3:Title"] == plan.source.disp["ItemList:Title"]
    assert meta["ID3v2_3:Artist"] == plan.source.disp["ItemList:Artist"]
    assert (meta["ID3v2_3:Year"], str(meta["ID3v2_3:Date"])) == (1999, "2401")  # TDAT = TTMM laut Norm
    assert "ID3v2_3:Picture" in meta and "ID3v2_3:Private" in meta and "ID3v2_3:Ort" in meta
    assert tgt.read_bytes()[:4] == b"ID3\x03" and _payload(tgt) == sound

    bare = tmp_path / "ohne.mp3"
    bare.write_bytes(A.mp3_frames())
    plan = build_plan(src, bare, preset="alles", et=exiftool)
    assert apply_plan(plan, et=exiftool).exit_code == 0
    assert bare.read_bytes()[:4] == b"ID3\x03" and bare.read_bytes().endswith(A.mp3_frames())


def test_mp3_v24_unicode(tmp_path: Path, exiftool) -> None:
    """ID3v2.4 bleibt 2.4 (UTF-8, Datum sekundengenau als TDRC); Unicode-Titel; Kommentar ersetzt nur den
    Kommentar ohne Beschreibung."""
    src = A.flac(tmp_path / "quelle.flac")
    audiotags.write_file(src, "flac", {"Title": "Grüße aus 日本", "Date": "2026-12-01T14:30:45", "Comment": "Neu"})
    tgt = tmp_path / "ziel.mp3"
    tgt.write_bytes(_v24({"TIT2": "Alt", "TPE1": "Bleibt"}) + A.mp3_frames())

    plan = build_plan(src, tgt, preset=None, tags=["aufnahmedatum", "beschreibung"], et=exiftool)
    res = apply_plan(plan, et=exiftool)
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.status != "ok"])

    meta = exiftool.read(tgt)
    assert meta["ID3v2_4:Title"] == "Grüße aus 日本" and meta["ID3v2_4:Artist"] == "Bleibt"
    assert meta["ID3v2_4:RecordingTime"] == "2026:12:01 14:30:45"
    assert meta["ID3v2_4:Comment"] == "Neu"
    data = tgt.read_bytes()
    assert data[:4] == b"ID3\x04" and struct.unpack(">I", data[6:10])[0] & 0x80808080 == 0
