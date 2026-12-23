"""Ü4a: Übertragen auf Audio-Ziele FLAC, Ogg Opus/Vorbis und WAV, in reinem Python (``transfer/audiotags.py``).

Quelle ist das M4A aus M3a2 (iTunes-Titel, -Künstler, Datum), Ziele die Testdateien aus M3a. Nur ausgedachte Daten.
Randfälle stehen in TESTLISTE.md Abschnitt 3.
"""

from __future__ import annotations

from pathlib import Path

import fixtures_m3a as A
import fixtures_m3a2 as B
import pytest

from remmeta.core import filetimes
from remmeta.handlers import audio
from remmeta.transfer import audiotags
from remmeta.transfer.apply import apply_plan
from remmeta.transfer.plan import build_plan

TARGETS = {"flac": A.flac, "opus": A.opus, "ogg": A.vorbis, "wav": A.wav}


def _payload(path: Path, kind: str) -> str:
    data = path.read_bytes()
    return audio._payload(audio._format(kind, data), data)


@pytest.mark.parametrize("ext", list(TARGETS))
def test_audio_target(tmp_path: Path, exiftool, ext: str) -> None:
    """Datum, Titel, Künstler landen im Ziel; vorhandene andere Einträge und der Ton bleiben; ein zweites Übertragen
    ersetzt statt zu verdoppeln."""
    src = B.m4a(tmp_path / "quelle.m4a")
    tgt = TARGETS[ext](tmp_path / f"ziel.{ext}")
    kind = "wav" if ext == "wav" else "flac" if ext == "flac" else "ogg"
    sound = _payload(tgt, kind)
    old = exiftool.read(tgt)

    plan = build_plan(src, tgt, preset="alles", et=exiftool)
    za = "riffinfo" if ext == "wav" else "vorbis"
    assert plan.target.za == za
    rows = {r.key for r in plan.rows if r.selected and not r.fs_which}
    assert rows == {"aufnahmedatum", "beschreibung", "urheber"}
    res = apply_plan(plan, et=exiftool)
    assert res.exit_code == 0, (res.message, res.errors, [(r.key, r.result) for r in plan.rows if r.status != "ok"])

    meta = exiftool.read(tgt)
    g = "RIFF" if ext == "wav" else "Vorbis"
    assert meta[f"{g}:Title"] == plan.source.disp["ItemList:Title"]
    assert meta[f"{g}:Artist"] == plan.source.disp["ItemList:Artist"]
    date = meta[f"{g}:DateCreated" if ext == "wav" else f"{g}:Date"]
    assert date.startswith(("1999:01:24", "1999-01-24")), date
    if ext == "wav":
        assert meta["RIFF:Comment"] == "RMCANARY_KOMMENTAR" and meta["RIFF:Software"] == "RMCANARY_Recorder"
        assert tgt.read_bytes().endswith(A.APPENDED)  # angehängte Daten bleiben (Übertragen bereinigt nicht)
    else:  # nicht gewählte Einträge bleiben (Kommentar, Ort, Cover, Herstellerangabe)
        assert {k: v for k, v in old.items() if k.startswith("Vorbis:") and k not in (
            "Vorbis:Title", "Vorbis:Artist", "Vorbis:Date")}.items() <= meta.items()
    assert _payload(tgt, kind) == sound

    title = plan.source.disp["ItemList:Title"].encode("cp1252" if ext == "wav" else "utf-8")
    count, size = tgt.read_bytes().count(title), tgt.stat().st_size
    again = build_plan(src, tgt, preset="alles", et=exiftool)
    assert apply_plan(again, et=exiftool).exit_code == 0
    assert tgt.read_bytes().count(title) == count and tgt.stat().st_size == size


def test_wav_charset_and_times(tmp_path: Path, exiftool) -> None:
    """Zeichen, die WAV-Infos nicht speichern können, scheitern einzeln mit Grund; der Rest wird geschrieben.
    Ohne gewählte Dateidaten bleiben Erstell- und Änderungszeit des Ziels."""
    src = A.flac(tmp_path / "quelle.flac")
    audiotags.write_file(src, "flac", {"Title": "Grüße aus 日本", "Album": "Ä-Album", "TrackNumber": "3/12"})
    tgt = A.wav(tmp_path / "ziel.wav")
    filetimes.set_times(tgt, modified=1_000_000_000 * filetimes.NS)
    before = filetimes.read(tgt)

    plan = build_plan(src, tgt, preset=None, tags=["beschreibung", "musik"], et=exiftool)
    res = apply_plan(plan, et=exiftool)

    assert res.exit_code == 1 and res.ok == 1 and res.partial == 1, res.message
    title = plan.row("beschreibung")
    assert title.status == "partial" and "Zeichen" in title.result
    assert plan.row("musik").status == "ok"
    meta = exiftool.read(tgt)
    assert meta["RIFF:Product"] == "Ä-Album" and str(meta["RIFF:TrackNumber"]) == "3/12"
    assert meta["RIFF:Genre"] == "Other"  # ID3v1-Genre 12 als lesbarer Wert
    after = filetimes.read(tgt)
    assert after.modified == before.modified
    if filetimes.can_set_created():
        assert after.created == before.created
