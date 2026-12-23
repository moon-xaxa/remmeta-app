"""Ü4b: Übertragen auf MKV/WebM (``mkvelements.plan_tags`` über ``transfer/audiotags.py``), in reinem Python.

Quelle ist das M4A aus M3a2 (iTunes-Titel, -Künstler, Datum), Ziele die Matroska-Testdateien aus M3b2. Nur
ausgedachte Daten. Randfälle stehen in TESTLISTE.md Abschnitt 3.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import fixtures_m3a2 as B
import fixtures_m3b2 as F
from test_m3b2 import _check_index

from remmeta.handlers import mkvelements as M
from remmeta.transfer.apply import apply_plan
from remmeta.transfer.plan import build_plan


def test_mkv_target(tmp_path: Path, exiftool) -> None:
    """MKV wie von mkvmerge: Titel (Info und Tag), Künstler, Datum (Tag und DateUTC) gesetzt; vorhandene Tags,
    Kapitel, Anhänge und alle Blöcke bleiben; SeekHead und Cues zeigen danach richtig; zweites Übertragen ändert
    nichts mehr."""
    src = B.m4a(tmp_path / "quelle.m4a")
    tgt = F.mkv(tmp_path / "ziel.mkv")
    before = tgt.read_bytes()

    plan = build_plan(src, tgt, preset="alles", et=exiftool)
    assert plan.target.za == "matroska"
    assert not plan.row("ort").writable and "kann das nicht speichern" in plan.row("ort").reason
    res = apply_plan(plan, et=exiftool)
    assert res.exit_code == 0, (res.message, [(r.key, r.result) for r in plan.rows if r.status != "ok"])

    meta = exiftool.read(tgt)
    title = plan.source.disp["ItemList:Title"]
    assert meta["Matroska:Title"] == title and meta["Info:Title"] == title
    assert meta["Matroska:Artist"] == plan.source.disp["ItemList:Artist"]
    # Die Quelle nennt nur UTC (05:20); eingetragen wird die Ortszeit dieses Rechners
    local = dt.datetime(1999, 1, 24, 5, 20, tzinfo=dt.UTC).astimezone()
    assert meta["Matroska:DateTimeOriginal"] == f"{local:%Y:%m:%d %H:%M:%S}"
    assert meta["Info:DateTimeOriginal"].endswith("Z")  # DateUTC
    assert meta["Matroska:Encoder"] == "RMCANARY Lavf"  # nicht gewählt → bleibt
    data = tgt.read_bytes()
    assert M.signature(data) == M.signature(before)
    ids = [k.id for k in M.File(data).segments[0].children]
    assert ids.count(M.TAGS) == 1 and M.CHAPTERS in ids and M.ATTACHMENTS in ids and ids[0] == M.SEEKHEAD
    assert data.count(b"DATE_RECORDED") == 1
    assert _check_index(data) == 3  # Übertragen behält auch den Cue-Eintrag zur Ortsspur

    size = len(data)
    again = build_plan(src, tgt, preset="alles", et=exiftool)
    assert apply_plan(again, et=exiftool).exit_code == 0
    assert tgt.stat().st_size == size


def test_live_webm_target(tmp_path: Path, exiftool) -> None:
    """Browser-WebM ohne Größen, ohne Tags und SeekHead: Tags hinter der Spurliste, feste Größen, neuer SeekHead."""
    src = B.m4a(tmp_path / "quelle.m4a")
    tgt = F.live(tmp_path / "ziel.webm")
    before = tgt.read_bytes()

    plan = build_plan(src, tgt, preset=None, tags=["beschreibung"], et=exiftool)
    assert apply_plan(plan, et=exiftool).exit_code == 0

    data = tgt.read_bytes()
    assert F.UNKNOWN not in data and M.signature(data) == M.signature(before)
    ids = [k.id for k in M.File(data).segments[0].children]
    assert ids[:4] == [M.SEEKHEAD, M.INFO, M.TRACKS, M.TAGS]
    _check_index(data)
    assert exiftool.read(tgt)["Matroska:Title"] == plan.source.disp["ItemList:Title"]


def test_anamorph_and_result_text(tmp_path: Path, exiftool) -> None:
    """HandBrake-MKV ist anamorph (Anzeigegröße zählt, keine falsche Warnung); „Ergebnis“ zeigt den neuen Wert."""
    from remmeta.transfer.plan import _ratio
    assert _ratio({"Track1:ImageWidth": 1080, "Track1:ImageHeight": 1080,
                   "Track1:DisplayWidth": 135, "Track1:DisplayHeight": 236}) == 135 / 236

    src = B.m4a(tmp_path / "quelle.m4a")
    tgt = F.live(tmp_path / "ziel.webm")
    plan = build_plan(src, tgt, preset=None, tags=["beschreibung"], et=exiftool)
    row = next(r for r in plan.rows if r.key == "beschreibung")
    before = row.target_text
    assert apply_plan(plan, et=exiftool).exit_code == 0
    assert row.status == "ok" and row.target_text and row.target_text != before
