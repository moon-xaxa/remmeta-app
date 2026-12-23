"""TB1a: Randfälle Bereinigen für Audio und Dateisystem (TESTLISTE.md Abschnitt 3), mit selbst gebauten Dateien.

Jeder Fall prüft: Canary weg, Ton Byte für Byte gleich (``audio._payload``), Bericht nennt das Entfernte, bzw. bei
nicht unterstützten Dateien eine verständliche Fehlermeldung ohne Kopie. Echte Gegenproben folgen in TB1d.
Die Tondaten sind Platzhalter (Stille), es geht um den Aufbau der Dateien.
"""

from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

import fixtures_m3a as F
import pytest

from remmeta.cli import main
from remmeta.core import fsclean
from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN, ERROR, HINTS
from remmeta.handlers import audio, flacblocks, oggpages, riffchunks

SECRET = b"RMCANARY_GEHEIM max.mustermann@example.com"


def _synchsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def _clean(path: Path, exiftool, fmt: str, status: str = CLEAN):
    """Bereinigen und die Grundprüfungen machen; gibt (Bericht, Inhalt der Kopie) zurück."""
    original = path.read_bytes()
    rep = clean_file(path, et=exiftool)
    assert rep.status == status, (rep.error, rep.warnings)
    data = Path(rep.output).read_bytes()
    assert b"RMCANARY" not in data
    assert audio._payload(fmt, original) == audio._payload(fmt, data)
    assert path.read_bytes() == original
    return rep, data


# --- MP3 / AAC -------------------------------------------------------------------------------------------


def _id3v24_footer() -> bytes:
    body = b"TXXX" + _synchsafe(len(SECRET) + 5) + b"\0\0" + b"\x03Ort\x00" + SECRET
    return b"ID3\x04\x00\x10" + _synchsafe(len(body)) + body + b"3DI\x04\x00\x10" + _synchsafe(len(body))


def _lyrics3v2() -> bytes:
    body = b"LYRICSBEGIN" + b"IND0000210" + b"LYR%05d" % len(SECRET) + SECRET
    return body + b"%06d" % len(body) + b"LYRICS200"


def _mpeg_frames(b1: int, b2: int, size: int, n: int = 12) -> bytes:
    return (bytes([0xFF, b1, b2, 0x64]) + b"\0" * (size - 4)) * n


MP3_CASES = {  # Name → (Inhalt, Teile, die im Bericht stehen müssen)
    "id3v24_fusszeile_am_ende": (F.mp3_frames() + _id3v24_footer(), ["ID3v2-Tag (Ende)"]),
    "id3v2_mitten_im_ton": (F.mp3_frames(10) + F.id3_canary() + F.mp3_frames(10), ["ID3v2-Tag (mitten im Ton)"]),
    "zwei_id3v2_am_anfang": (F.id3_canary() + F.id3_canary() + F.mp3_frames(), ["ID3v2-Tag (Anfang)"] * 2),
    "lyrics3v2_und_id3v1": (F.mp3_frames() + _lyrics3v2() + F.id3v1_canary(),
                            ["Liedtext-Tag Lyrics3 (Ende)", "ID3v1-Tag (Ende)"]),
    "lyrics3v1": (F.mp3_frames() + b"LYRICSBEGIN" + SECRET + b"LYRICSEND" + F.id3v1_canary(),
                  ["Liedtext-Tag Lyrics3 (Ende)"]),
    "tag_plus": (F.mp3_frames() + b"TAG+" + SECRET.ljust(223, b"\0") + F.id3v1_canary(),
                 ["Erweiterter ID3v1-Tag „TAG+“ (Ende)", "ID3v1-Tag (Ende)"]),
    # MPEG-2.5 Layer III, 64 kbit/s, 11 025 Hz (417 Bytes); MPEG-1 Layer II, 128 kbit/s, 44,1 kHz (417 Bytes)
    "mpeg25_layer3": (F.id3_canary() + _mpeg_frames(0xE3, 0x80, 417), ["ID3v2-Tag (Anfang)"]),
    "mpeg1_layer2": (F.id3_canary() + _mpeg_frames(0xFD, 0x80, 417), ["ID3v2-Tag (Anfang)"]),
    "letzter_frame_abgeschnitten": (F.id3_canary() + F.mp3_frames()[:-200], ["ID3v2-Tag (Anfang)"]),
    # zufälliger Frame-Kopf in angehängten Daten: darf deren Rest nicht als „abgeschnittenen Frame“ mitnehmen
    "framekopf_in_angehaengten_daten": (F.mp3_frames() + b"PK\x03\x04" + b"\xff\xfb\x90\x64" + SECRET * 3,
                                        ["Unbekannte Daten hinter den Audiodaten (134 Bytes)"]),
}


@pytest.mark.parametrize("name", list(MP3_CASES))
def test_mp3(tmp_path: Path, exiftool, name: str) -> None:
    content, parts = MP3_CASES[name]
    src = tmp_path / f"{name}.mp3"
    src.write_bytes(content)
    rep, data = _clean(src, exiftool, "mp3")
    for part in parts:
        assert rep.removed.count(part) == parts.count(part), rep.removed
    if name == "letzter_frame_abgeschnitten":
        assert data.endswith(F.mp3_frames()[-217:-200])  # Rest des letzten Frames bleibt (Ton, keine Metadaten)


def test_mp3_free_format(tmp_path: Path, exiftool) -> None:
    """Bitrate „free format“ (Index 0) wird nicht unterstützt → Fehler statt leerer Kopie."""
    src = tmp_path / "frei.mp3"
    src.write_bytes(F.id3_canary() + _mpeg_frames(0xFB, 0x00, 417))
    rep = clean_file(src, et=exiftool)
    assert rep.status == ERROR and "Keine Audio-Frames" in rep.error and rep.output is None


def test_aac_with_crc_mpeg2(tmp_path: Path, exiftool) -> None:
    """ADTS mit Prüfsumme (9 Byte Kopf) und MPEG-2-Kennung."""
    size = 40
    head = bytes([0xFF, 0xF8, (1 << 6) | (4 << 2), (2 << 6) | (size >> 11), (size >> 3) & 0xFF,
                  ((size & 7) << 5) | 0x1F, 0xFC]) + b"\x12\x34"
    src = tmp_path / "crc.aac"
    src.write_bytes(F.id3_canary() + (head + b"\x21" * (size - 9)) * 15 + F.id3v1_canary())
    rep, data = _clean(src, exiftool, "aac")
    assert len(data) == size * 15 and "ID3v1-Tag (Ende)" in rep.removed


# --- FLAC ------------------------------------------------------------------------------------------------


def _streaminfo(total: int) -> bytes:
    return struct.pack(">HH", 4096, 4096) + b"\0" * 6 + \
        ((44100 << 44) | (0 << 41) | (15 << 36) | total).to_bytes(8, "big") + b"\0" * 16


def _flac(extra: bytes = b"", *, total: int = 3 * 4096 + 1000, frames: bytes | None = None, tail: bytes = b"") -> bytes:
    frames = frames if frames is not None else b"".join(F.flac_frame(i) for i in range(3)) + F.flac_frame(3, bs=1000)
    return b"fLaC" + F._block(0, _streaminfo(total)) + extra + F._block(1, b"\0" * 8, last=True) + frames + tail


def _frame_with_early_crc_zero(num: int, bs: int) -> bytes:
    """Frame (unkomprimiert, 16 Bit) mit zwei Sample-Bytes, bei denen die CRC-16 seines Anfangs schon aufgeht."""
    head = bytes([0xFF, 0xF8, 0x7 << 4 | 0x9, 0x08, num]) + struct.pack(">H", bs - 1)
    head += bytes([flacblocks._crc8(head)])
    body = bytearray(head + b"\x02" + b"\0" * (2 * bs))
    cut = len(head) + 21
    body[cut:cut + 2] = struct.pack(">H", F._crc16(bytes(body[:cut])))
    return bytes(body) + struct.pack(">H", F._crc16(bytes(body)))


def test_flac_cuesheet(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "cd.flac"
    src.write_bytes(_flac(F._block(5, SECRET + b"\0" * 100)))
    rep, _ = _clean(src, exiftool, "flac")
    assert "CD-Inhaltsverzeichnis (CUESHEET)" in rep.removed


def test_flac_without_total_finds_appended_data(tmp_path: Path, exiftool) -> None:
    """Live aufgenommen (Gesamtlänge 0): Ende des Tons über die Frames selbst, angehängte Daten fallen weg."""
    src = tmp_path / "live.flac"
    src.write_bytes(_flac(total=0, tail=F.APPENDED))
    rep, data = _clean(src, exiftool, "flac")
    assert "Daten hinter den Audiodaten (62 Bytes)" in rep.removed and not rep.warnings


def test_flac_crc_opens_early(tmp_path: Path, exiftool) -> None:
    """Angehängte Daten und eine CRC-16, die im letzten Frame zufällig früher aufgeht: der Frame bleibt ganz."""
    frames = b"".join(F.flac_frame(i) for i in range(3))
    last = _frame_with_early_crc_zero(3, 1000)
    src = tmp_path / "frueh.flac"
    src.write_bytes(_flac(frames=frames + last, tail=F.APPENDED))
    rep, data = _clean(src, exiftool, "flac")
    assert data.endswith(last) and "Daten hinter den Audiodaten (62 Bytes)" in rep.removed


def test_flac_id3_with_padding_before(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "id3.flac"
    src.write_bytes(F.id3_canary() + b"\0" * 300 + _flac())
    rep, data = _clean(src, exiftool, "flac")
    assert data.startswith(b"fLaC") and "ID3v2-Tag (Anfang)" in rep.removed


# --- WAV -------------------------------------------------------------------------------------------------

_PCM_FMT = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
_INFO = F._riff(b"LIST", b"INFO" + F._riff(b"IART", SECRET + b"\0"))


def test_wav_crashed_recorder(tmp_path: Path, exiftool) -> None:
    """RIFF- und data-Größe 0 (Kopf nie nachgetragen): der Ton dahinter bleibt, mit Hinweis."""
    pcm = b"\x01\x02" * 4000
    src = tmp_path / "absturz.wav"
    src.write_bytes(b"RIFF" + b"\0" * 4 + b"WAVE" + F._riff(b"fmt ", _PCM_FMT) + b"data" + b"\0" * 4 + pcm)
    rep, data = _clean(src, exiftool, "wav", status=HINTS)
    assert riffchunks.payload(data)[1] == pcm
    assert any("Größe der Tondaten fehlt im Kopf" in w for w in rep.warnings), rep.warnings


def test_wav_empty_data_chunk_stays_empty(tmp_path: Path, exiftool) -> None:
    """Echter leerer data-Chunk mit einem Chunk dahinter: kein Ton erfunden."""
    src = tmp_path / "leer.wav"
    body = b"WAVE" + F._riff(b"fmt ", _PCM_FMT) + F._riff(b"data", b"") + _INFO
    src.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    rep, data = _clean(src, exiftool, "wav")
    assert riffchunks.payload(data)[1] == b"" and any("LIST/INFO" in r for r in rep.removed)


def test_wav_extensible_cue_smpl_adtl(tmp_path: Path, exiftool) -> None:
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 2, 48000, 192000, 4, 16, 22, 16, 3) + \
        b"\x01\x00\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
    adtl = F._riff(b"LIST", b"adtl" + F._riff(b"labl", b"\1\0\0\0" + SECRET + b"\0"))
    body = (b"WAVE" + F._riff(b"fmt ", fmt) + F._riff(b"data", b"\0\1" * 2000) + F._riff(b"cue ", b"\1\0\0\0" + b"\0" * 24)
            + F._riff(b"smpl", b"\0" * 36) + adtl)
    src = tmp_path / "ext.wav"
    src.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    rep, data = _clean(src, exiftool, "wav")
    for part in ("Cue-Marken (cue)", "Sampler-Daten (smpl)", "Liste Marken-Beschriftungen (LIST/adtl)"):
        assert part in rep.removed, rep.removed
    assert riffchunks.payload(data)[0] == fmt


def test_wav_rf64(tmp_path: Path, exiftool) -> None:
    """RF64: Größen im ds64-Chunk werden für die Kopie neu berechnet."""
    pcm = b"\x03\x04" * 3000
    tail = F._riff(b"fmt ", _PCM_FMT) + b"data" + b"\xff" * 4 + pcm + _INFO
    ds64_len = 8 + 28
    riff_size = 4 + ds64_len + len(tail)
    ds64 = b"ds64" + struct.pack("<IQQQI", 28, riff_size, len(pcm), len(pcm) // 2, 0)
    src = tmp_path / "gross.wav"
    src.write_bytes(b"RF64" + b"\xff" * 4 + b"WAVE" + ds64 + tail)
    rep, data = _clean(src, exiftool, "wav")
    assert data[:4] == b"RF64" and riffchunks.payload(data)[1] == pcm
    riff, size = struct.unpack_from("<QQ", data, 20)
    assert riff == len(data) - 8 and size == len(pcm)


# --- Ogg -------------------------------------------------------------------------------------------------


def test_ogg_page_with_bad_crc_in_audio(tmp_path: Path, exiftool) -> None:
    """Beschädigte Audio-Seite fällt als unbekannte Daten weg (Player überspringen sie auch); Rest bleibt."""
    raw = bytearray(F.opus(tmp_path / "x.opus").read_bytes())
    plist, _ = oggpages.pages(bytes(raw))
    raw[plist[-2].body_start + 3] ^= 0xFF
    src = tmp_path / "kaputt.opus"
    src.write_bytes(bytes(raw))
    rep, data = _clean(src, exiftool, "ogg")
    assert sum("zwischen den Ogg-Seiten" in r for r in rep.removed) == 2, rep.removed
    assert [p.seq for p in oggpages.pages(data)[0]] == list(range(len(oggpages.pages(data)[0])))


@pytest.mark.parametrize("head,name", [(b"\x7fFLAC\x01\x00\x00\x01fLaC" + b"\0" * 38, "FLAC"),
                                       (b"Speex   1.2" + b"\0" * 69, "Speex")])
def test_ogg_unsupported_codecs(tmp_path: Path, exiftool, head: bytes, name: str) -> None:
    src = tmp_path / f"{name}.ogg"
    src.write_bytes(F._ogg_page([head], 9, 0, 0, flags=2) + F._ogg_page([SECRET], 9, 1, 0, flags=4))
    rep = clean_file(src, et=exiftool)
    assert rep.status == ERROR and f"Ogg mit {name} wird noch nicht unterstützt" in rep.error
    assert rep.output is None


# --- Dateisystem -----------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS-Datenströme nur unter Windows")
def test_ads_not_copied_source_unchanged(tmp_path: Path, exiftool) -> None:
    src = F.wav(tmp_path / "download.wav")
    zone = b"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://example.com/RMCANARY\r\n"
    with open(f"{src}:Zone.Identifier", "wb") as fh:
        fh.write(zone)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()

    rep = clean_file(src, et=exiftool)

    assert rep.status == CLEAN, rep.warnings
    assert fsclean.alternate_streams(Path(rep.output)) == []
    assert fsclean.alternate_streams(src) == [":Zone.Identifier:$DATA"]
    with open(f"{src}:Zone.Identifier", "rb") as fh:
        assert fh.read() == zone
    assert hashlib.sha256(src.read_bytes()).hexdigest() == sha


def test_folders_same_names_and_rename(tmp_path: Path, capsys) -> None:
    """Gleiche Namen in Unterordnern mit --out (Ordner gespiegelt) und --rename über mehrere Ordner."""
    root = tmp_path / "Aufnahmen"
    for sub in ("a", "b"):
        (root / sub).mkdir(parents=True)
        F.wav(root / sub / "lied.wav")
    assert main(["clean", str(root), "--out", str(tmp_path / "aus")]) == 0
    assert (tmp_path / "aus" / "Aufnahmen" / "a" / "lied_clean.wav").is_file()
    assert (tmp_path / "aus" / "Aufnahmen" / "b" / "lied_clean.wav").is_file()
    assert main(["clean", str(root), "--out", str(tmp_path / "neu"), "--rename"]) == 0
    names = sorted(p.relative_to(tmp_path / "neu").as_posix() for p in (tmp_path / "neu").rglob("*.wav"))
    assert names == ["Aufnahmen/a/datei_0001.wav", "Aufnahmen/b/datei_0002.wav"]
    capsys.readouterr()


def test_output_folder_not_writable(tmp_path: Path, exiftool) -> None:
    """Zielordner lässt sich nicht anlegen (dort liegt eine Datei) → Fehler dieser Datei, kein Absturz."""
    blocker = tmp_path / "ziel"
    blocker.write_text("keine Ordner")
    src = F.wav(tmp_path / "a.wav")
    rep = clean_file(src, CleanOptions(out_dir=blocker / "unter"), et=exiftool)
    assert rep.status == ERROR and "Schreiben fehlgeschlagen" in rep.error and rep.output is None
