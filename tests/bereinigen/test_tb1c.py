"""TB1c: Randfälle Video (TESTLISTE.md Abschnitt 3), dazu die Befunde aus den öffentlichen Testsammlungen:
Motion-Photo-Datenleck (HEIF mit ``mpvd``), JPEG-Motion-Photo im Bericht. Nur ausgedachte Daten.
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

import fixtures_m3b2 as F
import pytest
from test_tb1b import _box, _clean, _heif, _photo, _rgba_frames

from remmeta.core.pipeline import clean_file
from remmeta.core.report import CLEAN, HINTS
from remmeta.handlers import heif
from remmeta.handlers import mkvelements as M
from remmeta.handlers.image import _unsupported_hint

# eingebettetes „Video“: MP4-Kopf und Android-Ortsangabe wie im Samsung-Motion-Photo
_VIDEO = (_box(b"ftyp", b"mp42\0\0\0\0isommp42")
          + _box(b"moov", _box(b"udta", _box(b"\xa9xyz", b"\0\x12\x15\xc7+47.1234+019.5678/")
                               + _box(b"\xa9cmt", b"RMCANARY_VIDEO"))))


@pytest.mark.parametrize("where", ["ende", "mitte"])
def test_heif_motion_photo_video_removed(tmp_path: Path, exiftool, where: str) -> None:
    """Samsung-Motion-Photo: Kasten ``mpvd`` (Video mit GPS) fällt weg; am Ende abgeschnitten, in der Mitte geleert."""
    if where == "ende":
        raw = _heif("mdat64") + _box(b"mpvd", _VIDEO)
    else:  # Daten im idat (relative Offsets) → ein Kasten vor meta verschiebt nichts
        raw = _heif("idat")
        ftyp_end = struct.unpack_from(">I", raw, 0)[0]
        raw = raw[:ftyp_end] + _box(b"mpvd", _VIDEO) + raw[ftyp_end:]
    src = tmp_path / f"motion_{where}.heic"
    src.write_bytes(raw)

    rep, data = _clean(src, exiftool, CLEAN)

    assert b"+47.1234" not in data and b"mpvd" not in data
    assert any(x.startswith("Bewegtbild (Motion Photo") for x in rep.removed)
    assert heif.same_image(raw, data)
    if where == "ende":
        assert len(data) < len(raw) - len(_VIDEO)


def test_jpeg_motion_photo_named_in_report(tmp_path: Path, exiftool) -> None:
    buf = io.BytesIO()
    _photo().save(buf, "JPEG", quality=90)
    src = tmp_path / "motion.MP.jpg"
    src.write_bytes(buf.getvalue() + b"MotionPhoto_Data" + _VIDEO)

    rep, data = _clean(src, exiftool, CLEAN)

    assert b"+47.1234" not in data
    assert any(x.startswith("Bewegtbild (Motion Photo") for x in rep.removed), rep.removed


# --- Matroska/WebM: gültige Dateien, die vorher abgelehnt wurden (offizielle Matroska-/Chromium-Testdateien) -----

_CRC = F.el(0xBF, b"\x12\x34\x56\x78")


def _simple_mkv(*, cues: bytes = b"", junk: bytes = b"", cluster2: bytes | None = None, live: bool = False) -> bytes:
    """Info, Tracks (Bild + Ton), zwei Cluster, optional Cues; Segment ggf. ohne Größe."""
    info = F.el(0x1549A966, F.u(0x2AD7B1, 1_000_000), F.f64(0x4489, 2000.0))
    tracks = F.el(0x1654AE6B, F.el(0xAE, F.u(0xD7, 1), F.u(0x73C5, 1), F.u(0x83, 1), F.s(0x86, "V_VP8"),
                                   F.el(0xE0, F.u(0xB0, 64), F.u(0xBA, 48))),
                  F.el(0xAE, F.u(0xD7, 2), F.u(0x73C5, 2), F.u(0x83, 2), F.s(0x86, "A_OPUS"),
                       F.el(0xE1, F.f64(0xB5, 48000.0), F.u(0x9F, 1))))
    c1 = F.el8(0x1F43B675, F.u(0xE7, 0), *(F.el(0xA3, F.block(1 + i % 2, i, F.VIDEO[i])) for i in range(4)))
    c2 = cluster2 if cluster2 is not None else F.el8(
        0x1F43B675, F.u(0xE7, 1000), *(F.el(0xA3, F.block(1 + i % 2, i, F.AUDIO[i])) for i in range(4)))
    body = junk + info + tracks + c1 + c2 + cues
    seg = F.enc_id(0x18538067) + F.UNKNOWN + body if live else F.el8(0x18538067, body)
    return F.header(void=False) + seg


def _clean_mkv(tmp_path: Path, exiftool, name: str, data: bytes, status: str):
    src = tmp_path / name
    src.write_bytes(data)
    rep = clean_file(src, et=exiftool)
    assert rep.status == status, (rep.error, rep.warnings, rep.residual)
    return rep, Path(rep.output).read_bytes()


def test_mkv_crc_in_cues(tmp_path: Path, exiftool) -> None:
    """mkvmerge/mkclean schreiben CRC-32 auch in Cues (test2/test3/test8.mkv); vorher „ragt hinaus“."""
    cues = F.el(0x1C53BB6B, _CRC, F.el(0xBB, _CRC, F.u(0xB3, 0), F.el(0xB7, F.u(0xF7, 1), F.u(0xF1, 0))))
    rep, data = _clean_mkv(tmp_path, exiftool, "crc.mkv", _simple_mkv(cues=cues), CLEAN)
    assert b"\x12\x34\x56\x78" not in data
    assert M.signature(data) == M.signature((tmp_path / "crc.mkv").read_bytes())


def test_webm_live_with_unknown_size_cues(tmp_path: Path, exiftool) -> None:
    """Chrome/libwebm (bear-320x240-live.webm): auch Cues und CuePoint ohne Größe."""
    cues = (F.enc_id(0x1C53BB6B) + F.UNKNOWN + F.enc_id(0xBB) + F.UNKNOWN + F.u(0xB3, 0)
            + F.el(0xB7, F.u(0xF7, 1), F.u(0xF1, 0)))
    rep, data = _clean_mkv(tmp_path, exiftool, "live.webm", _simple_mkv(cues=cues, live=True), CLEAN)
    assert F.UNKNOWN not in data


def test_mkv_junk_after_segment_head(tmp_path: Path, exiftool) -> None:
    """Unlesbare Bytes zwischen Segment-Kopf und Info (test4.mkv: 134 × 0x0A) → bis zum nächsten Hauptelement
    überspringen, mit Hinweis."""
    rep, data = _clean_mkv(tmp_path, exiftool, "junk.mkv", _simple_mkv(junk=b"\x0a" * 40, live=True), HINTS)
    assert "beschädigte Stellen (40 Bytes)" in rep.warnings[0]
    assert b"\x0a" * 40 not in data


def test_mkv_damaged_cluster_skipped(tmp_path: Path, exiftool) -> None:
    """Kaputtes Element mitten im Cluster (test7.mkv) → Rest dieses Clusters fällt weg, der nächste Cluster bleibt."""
    good = [F.el(0xA3, F.block(1 + i % 2, i, F.AUDIO[i])) for i in range(4)]
    bad = F.el8(0x1F43B675, F.u(0xE7, 1000), good[0], b"\xa3\x8f" + b"\x00" * 3, good[1])  # Größe zu groß
    raw = _simple_mkv(cluster2=bad + F.el8(0x1F43B675, F.u(0xE7, 2000), good[2], good[3]))
    rep, data = _clean_mkv(tmp_path, exiftool, "kaputt.mkv", raw, HINTS)
    assert "beschädigte Stellen" in rep.warnings[0]
    assert F.AUDIO[0] in data and F.AUDIO[2] in data and F.AUDIO[3] in data


# --- Bildfolgen und „nicht unterstützt“ ----------------------------------------------------------------------


def test_avif_sequence_with_avis_brand(tmp_path: Path, exiftool) -> None:
    """GPAC/libavif schreiben Bildfolgen mit Hauptmarke „avis“; ExifTool schreibt die nur als „avif“."""
    src = tmp_path / "folge.avifs"
    frames = [_photo((32, 32)).rotate(i * 30) for i in range(3)]
    frames[0].save(src.with_suffix(".avif"), save_all=True, append_images=frames[1:], duration=50)
    raw = bytearray(src.with_suffix(".avif").read_bytes())
    raw[8:12] = b"avis"
    src.write_bytes(raw)
    rep, data = _clean(src, exiftool, CLEAN)
    assert data[8:12] == b"avis"
    assert _rgba_frames(src) == _rgba_frames(Path(rep.output))


def test_unsupported_variants_named() -> None:
    """ExifTools „Can't create … files“ wird zu einer verständlichen Meldung (Status „nicht unterstützt“)."""
    scratch = ["Can't create JPEG files from scratch"]
    assert "MJPEG" in _unsupported_hint(scratch, "jpeg", b"\xff\xd8\xff\xe0\x00\x21AVI1\x00")
    assert "RAW" in _unsupported_hint(["Can't create JPEG files from other types"], "jpeg", b"\xff\xd8\xff\xe0")
    assert "Bildfolge" in _unsupported_hint(["Can't create MOV files from scratch"], "avif", b"")
    assert _unsupported_hint(["Truncated JPEG"], "jpeg", b"") == ""
