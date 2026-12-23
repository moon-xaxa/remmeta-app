"""TB1c2: Randfälle Video mit selbst gebauten Dateien (TESTLISTE.md Abschnitt 3): MP4/MOV/M4V, M4A, MKV/WebM.

Nur die wichtigsten Aufbauten und die behobenen Fehler; weitere Befunde stehen in TESTLISTE.md. Nur ausgedachte Daten.
"""

from __future__ import annotations

from pathlib import Path

import fixtures_m3a2 as A
import fixtures_m3b1 as V
import fixtures_m3b2 as F
import pytest
from test_m3b2 import _check_index

from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, ERROR, HINTS
from remmeta.handlers import mkvelements as M
from remmeta.handlers import mp4boxes as P

CANARIES = (b"RMCANARY", b"Mustermann", b"47.1372", b"iPhone")


def _clean(src: Path, exiftool, status: str, mod=P) -> tuple:
    rep = clean_file(src, et=exiftool)
    assert rep.status == status, (rep.error, rep.warnings, rep.residual)
    data = Path(rep.output).read_bytes()
    assert mod.signature(src.read_bytes()) == mod.signature(data)
    return rep, data


@pytest.mark.parametrize("opts", [dict(mdat="zwei"), dict(mdat="64"), dict(mdat="null", moov_first=True),
                                  dict(stz2=True), dict(stsd2=True), dict(shared=True)],
                         ids=["zwei-mdat", "mdat-64bit", "mdat-groesse-0", "stz2", "zwei-stsd-dref", "geteilte-chunks"])
def test_mp4_layouts(tmp_path: Path, exiftool, opts: dict) -> None:
    """Aufbauten echter Dateien: Daten auf zwei mdat, 64-Bit- oder offene mdat-Größe, kompakte Sample-Größen
    (stz2, vorher „mit Hinweisen“), zwei Sample-Einträge mit eigenem Datenverweis, zwei Tonspuren auf denselben
    Chunks → sauber, Spurdaten gleich, ein mdat mit genau den Daten der Spuren."""
    rep, data = _clean(V.mov(tmp_path / "film.mov", **opts), exiftool, CLEAN)
    assert not [c for c in CANARIES if c in data]
    mv = P.Movie(data)
    assert [b.name() for b in mv.top if b.type == b"mdat"] == ["mdat"]
    kept = {t.tid for t in mv.tracks}
    assert kept == ({1, 2, 5} if opts.get("shared") else {1, 2})
    assert mv.mdats[0][1] - mv.mdats[0][0] == sum(map(len, V.VIDEO + V.AUDIO))  # geteilte Chunks nur einmal


def test_mp4_subtitles(tmp_path: Path, exiftool) -> None:
    """Untertitel bleiben (Inhalt). Sieht der Text nach Ort/Uhrzeit aus (Drohnen von DJI), warnt der Bericht;
    WebVTT ohne solche Angaben bleibt „Sauber“ (Medienkopf, vttC = „WEBVTT“ und Text gelten als harmlos)."""
    rep, data = _clean(V.mov(tmp_path / "DJI_0001.MP4", mp4=True, subs=(b"sbtl", b"tx3g")), exiftool, HINTS)
    assert "Untertitelspur 6 enthält offenbar Ort oder Uhrzeit" in rep.warnings[0]
    assert [t.handler for t in P.Movie(data).tracks] == [b"vide", b"soun", b"sbtl"]

    rep, data = _clean(V.mov(tmp_path / "film.mp4", mp4=True, subs=(b"text", b"wvtt")), exiftool, CLEAN)
    assert V.WVTT[0] in data


def test_m4b_chapter_pictures_and_alac(tmp_path: Path, exiftool) -> None:
    """Hörbuch: Kapitelbilder (Videospur als Kapitel-Ziel, JPEG mit EXIF) fallen samt Daten weg; ALAC bleibt sauber."""
    rep, data = _clean(A.m4a(tmp_path / "buch.m4b", pictures=True), exiftool, CLEAN)
    assert "Spur 3: Kapitelspur (Bild), samt 88 Bytes Daten" in rep.removed
    assert b"RMCANARY" not in data and [t.tid for t in P.Movie(data).tracks] == [1]
    _clean(A.m4a(tmp_path / "lossless.m4a", alac=True), exiftool, CLEAN)


def test_mp4_errors(tmp_path: Path, exiftool) -> None:
    """Fehler statt Kopie, mit verständlicher Meldung. Untertitelspur ohne Sample-Tabellen brach vorher mit einer
    Python-Ausnahme ab."""
    sub = V.mov(tmp_path / "x.mov", subs=(b"sbtl", b"tx3g")).read_bytes()
    i = sub.rindex(b"stbl")
    (tmp_path / "ohne_stbl.mov").write_bytes(sub[:i] + b"xtbl" + sub[i + 4:])
    cases = {V.mov(tmp_path / "extern.mov", extern=True): "liegen in einer anderen Datei",
             V.mov(tmp_path / "crypt.mp4", crypt=True): "ist verschlüsselt",
             V.cmov(tmp_path / "alt.mov"): "Komprimierter Dateikopf (cmov)",
             tmp_path / "ohne_stbl.mov": "Spur 6: Sample-Tabellen (stbl) fehlen"}
    for path, msg in cases.items():
        rep = clean_file(path, et=exiftool)
        assert rep.status == ERROR and msg in (rep.error or ""), (path.name, rep.error)


def test_mkv_layouts(tmp_path: Path, exiftool) -> None:
    """Cues vor den Clustern, zweiter SeekHead am Ende, Lacing, BlockAdditions, ContentEncodings, leere Cluster;
    zwei Segmente hintereinander: gleiche Bericht-Einträge einmal mit Anzahl."""
    src = F.mkv(tmp_path / "alles.mkv", cues_first=True, seekhead2=True, extras=True, encodings=True,
                empty_clusters=True)
    rep, data = _clean(src, exiftool, CLEAN, M)
    assert not [c for c in CANARIES if c in data]
    assert _check_index(data) == 2
    assert "Unbekanntes Element (0xAF in Cluster, 44 Bytes) (2×)" in rep.removed  # veralteter EncryptedBlock

    rep, data = _clean(F.mkv(tmp_path / "zwei.mkv", segments=2), exiftool, CLEAN, M)
    assert len(M.File(data).segments) == 2 and "Titel (Title) (2×)" in rep.removed


def test_mkv_subtitles(tmp_path: Path, exiftool) -> None:
    """ASS-Kopf verliert Namen, Pfade, Kommentare und Aegisub-Projektdaten (vorher blieben sie unverändert); Stile
    bleiben. Untertitel mit Ort und Uhrzeit (Drohne) → Hinweis."""
    rep, data = _clean(F.single(tmp_path / "folge.mks", "s"), exiftool, CLEAN, M)
    assert F.ASS_CLEAN in data and b"Mustermann" not in data
    assert "Namen, Pfade und Kommentare im Untertitel-Kopf (ASS) (1)" in rep.removed
    assert M.rebuild(data)[0] == data  # zweiter Durchlauf gleich

    rep, _data = _clean(F.single(tmp_path / "DJI_0002.mkv", "t"), exiftool, HINTS, M)
    assert "Untertitelspur 1 enthält offenbar Ort oder Uhrzeit" in rep.warnings[0]
