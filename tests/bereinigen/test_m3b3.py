"""M3b3: fragmentierte MP4 bereinigen (``moof``/``mvex``/``sidx``/``mfra``), in reinem Python.

Testdateien aus ``fixtures_m3b3`` (nur ausgedachte Daten). Gegenprobe mit echten Dateien: PLAN.md Abschnitt 27.
"""

from __future__ import annotations

import struct
from pathlib import Path

import fixtures_m3b3 as F

from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, ERROR
from remmeta.handlers import mp4boxes, mp4frag


def _audio(data: bytes) -> tuple[int, int]:
    """(tfhd-Flags, trun-Flags) des Ton-traf im ersten Fragment."""
    fr = mp4frag.Fragments(mp4boxes.Movie(data))
    tr = next(t for t in fr.frags[0].trafs if t.tid == 2)
    return tr.flags, mp4frag._flags(data, tr.runs[0].box)


def test_canary(tmp_path: Path, exiftool) -> None:
    src = F.fmp4(tmp_path / "aufnahme.mp4")
    before = src.read_bytes()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings, rep.residual)
    data = Path(rep.output).read_bytes()
    for canary in (b"RMCANARY", b"Mustermann", b"47.1372", b"OBS"):
        assert canary not in data, canary
    assert mp4boxes.signature(before) == mp4boxes.signature(data)  # Bild und Ton samt Fragment-Tabellen gleich
    assert src.read_bytes() == before
    assert "Erzeugungszeit (prft, Uhrzeit der Aufnahme oder Kodierung) (prft)" in rep.removed
    assert "Spur 3: Metadaten-Spur (z. B. Ort), samt 86 Bytes Daten" in rep.removed
    assert "Nicht zugeordnete Daten im mdat (54 Bytes)" in rep.removed

    mv = mp4boxes.Movie(data)
    top = [b for b in mv.top]
    assert [b.name() for b in top] == ["ftyp", "moov", "sidx", "moof", "mdat", "moof", "mdat", "mfra"]
    assert [t.tid for t in mv.tracks] == [1, 2]
    assert [c.name() for c in mv.moov.child(b"mvex").children] == ["mehd", "trex", "trex"]
    # sidx: Verweise passen auf die neuen Fragmente (emsg fiel weg)
    sidx = top[2]
    first = struct.unpack_from(">I", data, sidx.data + 16)[0]
    sizes = [struct.unpack_from(">I", data, sidx.data + 24 + 12 * i)[0] & 0x7FFFFFFF for i in range(2)]
    assert sidx.end + first == top[3].start
    assert sizes == [top[5].start - top[3].start, top[7].start - top[5].start]
    # mfra: Sprungziele sind die neuen moof
    tfra = mp4boxes._boxes(data, top[7].data, top[7].end)[0][0]
    offs = [struct.unpack_from(">Q", data, tfra.data + 16 + 19 * i + 8)[0] for i in range(2)]
    assert offs == [top[3].start, top[5].start]
    assert struct.unpack_from(">I", data, top[7].end - 4)[0] == top[7].end - top[7].start  # mfro


def test_layouts(tmp_path: Path) -> None:
    """Alle Arten, wie ein traf seine Daten findet; zweiter Durchlauf ändert nichts."""
    for base, implicit in (("moof", False), ("explicit", False), ("spec", False), ("spec", True),
                           ("relative", False)):
        src = F.fmp4(tmp_path / f"{base}{implicit}.mp4", base=base, implicit=implicit).read_bytes()
        out, removed, _notes = mp4boxes.rebuild(src)
        assert mp4boxes.signature(out) == mp4boxes.signature(src), base
        assert mp4boxes.rebuild(out) == (out, [], []), base
        tfhd, trun = _audio(out)
        if base == "explicit":  # eigene Basis zeigt jetzt auf den Beginn des moof
            f = mp4frag.Fragments(mp4boxes.Movie(out)).frags[0]
            box = f.trafs[1].box.child(b"tfhd")
            assert tfhd & 1 and struct.unpack_from(">Q", out, box.data + 8)[0] == f.box.start
        else:  # nach der entfernten Ortsspur: eindeutig ab moof
            assert tfhd & 0x20000, base
        assert trun & 1, base  # Daten-Versatz vorhanden (bei „implicit“ ergänzt)
        assert ("Nicht zugeordnete Daten im mdat (54 Bytes)" in removed) != implicit


def test_errors(tmp_path: Path, exiftool) -> None:
    """Verschlüsselt, Teilstück ohne moov, Daten außerhalb von mdat → Fehler mit Meldung, keine Kopie."""
    crypt = F.fmp4(tmp_path / "drm.mp4", crypt=True)
    seg = F.segment(tmp_path / "segment.m4s.mp4")
    outside = tmp_path / "ausserhalb.mp4"
    good = F.fmp4(tmp_path / "gut.mp4").read_bytes()
    i = good.index(b"trun") + 12  # Daten-Versatz des ersten Video-trun → zeigt ins moov
    outside.write_bytes(good[:i] + struct.pack(">i", -1500) + good[i + 4:])
    for path, msg in ((crypt, "verschlüsselt"), (seg, "Teilstück"), (outside, "außerhalb von mdat")):
        rep = clean_file(path, et=exiftool)
        assert rep.status == ERROR and msg in (rep.error or ""), (path.name, rep.error)
        assert rep.output is None
    assert not list(tmp_path.glob("*_clean*"))
