"""M3a: Audio bereinigen ohne ffmpeg (MP3, AAC, WAV, FLAC, Ogg Vorbis/Opus).

Canary-Methode (PLAN.md Abschnitt 8, Prüfungen 1, 3, 4, 5). Testdateien in reinem Python (``fixtures_m3a``), nur
ausgedachte Daten. Randfälle stehen in TESTLISTE.md Abschnitt 3 (TB1).
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import fixtures_m3a as F
import pytest

from remmeta.cli import main
from remmeta.core.detect import detect
from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, ERROR
from remmeta.handlers import audio, oggpages

CASES = {  # Name → (Testdatei bauen, tatsächliches Format, Teile, die im Bericht als entfernt stehen müssen)
    "lied.mp3": (F.mp3, "mp3", ["ID3v2-Tag (Anfang)", "ID3v1-Tag (Ende)", "APE-Tag (Ende)",
                                "Unbekannte Daten hinter den Audiodaten (62 Bytes)"]),
    "lied.aac": (F.aac, "aac", ["ID3v2-Tag (Anfang)", "ID3v1-Tag (Ende)"]),
    "lied.flac": (F.flac, "flac", ["ID3v2-Tag (Anfang)", "Vorbis-Kommentar (Titel, Künstler …)", "Bild (PICTURE)",
                                   "Füllbereich (PADDING, 30 Bytes)", "Daten hinter den Audiodaten (62 Bytes)"]),
    "aufnahme.wav": (F.wav, "wav", ["Broadcast-WAV-Angaben (bext: Urheber, Gerät, Zeit) (bext)", "XMP (_PMX)",
                                    "Liste Textangaben (Künstler, Kommentar, Software …) (LIST/INFO)",
                                    "Angehängte oder beschädigte Daten am Dateiende (62 Bytes)"]),
    "sprache.opus": (F.opus, "ogg", ["Kommentar-Kopf geleert (OpusTags: 3 Einträge, Encoder-Angabe)",
                                     "Unbekannte Daten zwischen den Ogg-Seiten (28 Bytes)"]),
    "zwei.ogg": (F.vorbis, "ogg", ["Kommentar-Kopf geleert (Vorbis-Kommentar: 2 Einträge, Encoder-Angabe)"] * 2),
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", list(CASES))
def test_canary(tmp_path: Path, exiftool, name: str) -> None:
    build, fmt, parts = CASES[name]
    src = build(tmp_path / name)
    before = _sha(src)
    assert b"RMCANARY" in src.read_bytes()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, (rep.error, rep.warnings)
    out = Path(rep.output)
    data = out.read_bytes()
    assert b"RMCANARY" not in data and b"Mustermann" not in data  # Prüfung 1
    assert not any("RMCANARY" in v or "Mustermann" in v for v in rep.after.values())  # Prüfung 3
    assert any("RMCANARY" in v or "Mustermann" in v for v in rep.before.values())
    assert audio._payload(fmt, src.read_bytes()) == audio._payload(fmt, data)  # Prüfung 4: Ton unverändert
    assert _sha(src) == before  # Prüfung 5
    for part in parts:
        assert part in rep.removed, rep.removed
    assert rep.removed.count(parts[0]) == parts.count(parts[0])


def test_detect_behind_id3(tmp_path: Path) -> None:
    assert detect(F.flac(tmp_path / "a.mp3")).kind == "flac"
    assert detect(F.aac(tmp_path / "b.mp3")).kind == "aac"
    assert detect(F.mp3(tmp_path / "c.mp3")).kind == "mp3"


def test_ogg_pages(tmp_path: Path) -> None:
    """Kopf-Seiten neu verteilt, Seitennummern lückenlos, Prüfsummen gültig, Audio-Seiten sonst unverändert."""
    src = F.opus(tmp_path / "a.opus")
    cleaned, _ = oggpages.rebuild(src.read_bytes())
    plist, junk = oggpages.pages(cleaned)  # prüft jede Prüfsumme
    assert not junk
    assert [p.seq for p in plist] == list(range(len(plist)))
    assert len(plist) == 1 + 1 + 4  # Kennung, leerer Kommentar (vorher 2 Seiten), 4 Audio-Seiten
    assert plist[-1].flags & 4 and plist[0].flags & 2

    def ref_crc(b: bytes) -> int:  # Ogg-CRC bitweise nach Spezifikation
        c = 0
        for x in b:
            c ^= x << 24
            for _ in range(8):
                c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
        return c

    assert oggpages.crc(cleaned[:500]) == ref_crc(cleaned[:500])


def test_errors(tmp_path: Path, exiftool) -> None:
    """Kaputte oder (noch) nicht unterstützte Dateien → Fehler mit Meldung, keine Kopie."""
    flac = F.flac(tmp_path / "kaputt.flac", appended=False).read_bytes()
    cut = tmp_path / "abgeschnitten.flac"
    cut.write_bytes(flac[:flac.index(b"\xff\xf8") + 12])  # letzter Frame fehlt
    theora = tmp_path / "video.ogv"
    head = b"\x80theora" + b"\0" * 34
    page = bytearray(struct.pack("<4sBBqIII", b"OggS", 0, 2, 0, 7, 0, 0) + bytes([1, len(head)]) + head)
    struct.pack_into("<I", page, 22, oggpages.crc(bytes(page)))
    theora.write_bytes(bytes(page))
    noframes = tmp_path / "leer.mp3"
    noframes.write_bytes(F.id3_canary() + b"RMCANARY kein Ton" * 10)

    for path, msg in ((theora, "Theora"), (noframes, "Keine Audio-Frames")):
        rep = clean_file(path, et=exiftool)
        assert rep.status == ERROR and msg in (rep.error or ""), (path.name, rep.error)
        assert rep.output is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["abgeschnitten.flac", "kaputt.flac", "leer.mp3",
                                                         "video.ogv"]
    # abgeschnittene FLAC: Metadaten trotzdem weg, Ton bis zum letzten vollständigen Frame, Hinweis
    rep = clean_file(cut, et=exiftool)
    assert rep.ok and any("Ton kürzer als angegeben" in w for w in rep.warnings), rep.warnings
    assert b"RMCANARY" not in Path(rep.output).read_bytes()


def test_cli(tmp_path: Path, capsys) -> None:
    src = F.wav(tmp_path / "a.wav")
    assert main(["clean", str(src), "--out", str(tmp_path / "aus")]) == 0
    assert (tmp_path / "aus" / "a_clean.wav").is_file()
    assert "Sauber" in capsys.readouterr().out
