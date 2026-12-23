"""Einteilung nach Bedeutung, Erklärungen pro Feld und der Feinschliff nach V3. Nur ausgedachte Testdaten."""

from __future__ import annotations

import struct

import pytest

import fixtures_v3 as fx
import make_fixtures as mf
from remmeta.core import tools
from remmeta.inspect import inspect_path
from remmeta.inspect.export_html import render_html
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.render import render_text
from remmeta.inspect.sections import SECTIONS, section_fields, sections
from remmeta.inspect.sensitive import CAT_DEVICE_ID, CAT_PERSON, CAT_PLACE, CAT_TEXT
from remmeta.inspect.special.audio import find_ape, find_id3v2, parse_ape
from remmeta.inspect.special.video import dji_points
from remmeta.inspect.summary import summarize
from remmeta.ui.api import export_json, report_payload

INTERNAL = {"Person/Text", "Standort", "Software", "Gerät", "Zeitpunkt", "Geräte-Kennung", "KI-Prompt", "Person",
            "Text", "Kennung", "Kennung (verknüpft Dateien)", "Eingebettetes Bild"}


@pytest.fixture(scope="module")
def jpg(tmp_path_factory):
    return inspect_path(mf.make_jpeg(tmp_path_factory.mktemp("s") / "a.jpg"))


@pytest.fixture(scope="module")
def mov(tmp_path_factory):
    return inspect_path(mf.make_mov(tmp_path_factory.mktemp("s") / "b.mov"))


def _where(r, name: str, group_prefix: str = "") -> set[str]:
    """Abschnitte, in denen ein Feld dieses Namens steht."""
    out = set()
    for sec in sections(r):
        for part, fields in section_fields(r, sec):
            if part.group.startswith(group_prefix) and any(f.name == name for f in fields):
                out.add(sec.key)
    return out


# --- Einteilung ------------------------------------------------------------------------------------------------

def test_every_field_once_and_fixed_order(jpg, mov):
    for r in (jpg, mov):
        secs = sections(r)
        keys = [s.key for s in secs]
        assert keys == [k for k, _ in SECTIONS if k in keys]
        seen = [(p.group, i) for s in secs for p in s.parts for i in p.idx]
        assert len(seen) == len(set(seen)) == sum(len(fs) for fs in r.groups.values())


def test_jpeg_fields_by_meaning(jpg):
    assert _where(jpg, "Artist", "ExifTool") == {"personen"}
    assert _where(jpg, "GPSLatitude", "ExifTool") == {"ort"}
    assert _where(jpg, "Koordinaten") == {"ort"}
    assert _where(jpg, "DateTimeOriginal") == {"zeit"}
    assert _where(jpg, "Make") == {"geraet"}
    assert _where(jpg, "SerialNumber") == {"geraet"}
    assert _where(jpg, "Software") == {"herkunft"}
    assert _where(jpg, "Comment", "ExifTool") == {"beschreibung"}
    assert _where(jpg, "ImageWidth") == {"bild"}
    assert _where(jpg, "Name") == {"datei"}
    assert _where(jpg, "MD5") == {"technik"}


def test_video_fields_by_meaning(mov):
    # Bildangaben der Videospur gehören zum Video, nicht zu „Bild“
    assert "bild" not in {s.key for s in sections(mov)}
    assert _where(mov, "GPSCoordinates") == {"ort"}
    assert _where(mov, "Tag location") == {"ort"}
    assert _where(mov, "CreateDate") == {"zeit"}
    assert _where(mov, "codec_name") == {"video", "audio"}
    assert _where(mov, "Artist", "ExifTool") == {"personen"}


def test_part_labels_name_the_source(jpg):
    ort = next(s for s in sections(jpg) if s.key == "ort")
    labels = [p.label for p in ort.parts]
    assert "Standort (GPS)" in labels and "ExifTool · GPS" in labels


def test_payload_html_and_text_use_sections(jpg):
    d = report_payload(jpg)
    assert d["sections"][0]["parts"][0]["idx"]
    title = {k: t for k, t in SECTIONS}
    html = render_html(jpg)
    assert "<h3>Personen" in html and "<h3>Ort" in html and 'class="src"' in html and "ExifTool · GPS" in html
    text = render_text(jpg)
    assert f"[{title['ort']}]" in text and "– ExifTool · GPS" in text
    assert '"sections"' not in export_json(jpg)  # nur Anzeige, nicht im JSON-Export


# --- Erklärungen -----------------------------------------------------------------------------------------------

def test_notes_are_explanations_not_internal_names(jpg, mov):
    for r in (jpg, mov):
        for x in r.walk():
            for fields in x.groups.values():
                assert not [f for f in fields if f.note in INTERNAL], [f for f in fields if f.note in INTERNAL]
    artist = jpg.field("ExifTool: IFD0", "Artist")
    assert artist.cat == CAT_PERSON and artist.note and artist.risk == RISK_WARN
    assert jpg.field("ExifTool: ExifIFD", "SerialNumber").cat == CAT_DEVICE_ID
    assert jpg.field("ExifTool: GPS", "GPSLatitude").cat == CAT_PLACE
    assert jpg.field("ExifTool: File", "Comment").cat == CAT_TEXT
    assert jpg.field("ExifTool: IFD0", "Artist").topic == "Author"


def test_mediainfo_track_names_are_not_names(mov):
    for g, fields in mov.groups.items():
        if g.startswith("MediaInfo:") and g != "MediaInfo: General":
            assert all(f.risk != RISK_WARN for f in fields if f.name == "title")
        if g.startswith("ffprobe: Spur"):
            assert all(f.risk != RISK_WARN for f in fields if f.name in ("Tag handler_name", "Tag title"))


# --- Vorschaubilder sind keine versteckten Dateien -------------------------------------------------------------

def test_exif_thumbnail_not_hidden(tmp_path):
    r = inspect_path(mf.make_jpeg(tmp_path / "t.jpg", appended_zip=False))
    assert not r.groups.get("Eingebettete Dateien (Signatursuche)")
    assert "versteckte Zusatzdaten" not in summarize(r).verdict
    assert [c.origin for c in r.children] == ["ExifTool (ThumbnailImage)"]
    # angehängte Daten werden weiter gefunden
    r2 = inspect_path(mf.make_jpeg(tmp_path / "z.jpg"))
    assert "versteckte Zusatzdaten" in summarize(r2).verdict


def _app11(payload: bytes) -> bytes:
    return b"\xff\xeb" + struct.pack(">H", len(payload) + 2) + payload


def test_c2pa_segments_no_broken_pseudo_jpeg(tmp_path):
    base = fx.jpeg_ijg(tmp_path / "base.jpg", 80).read_bytes()
    thumb = fx.jpeg_ijg(tmp_path / "thumb.jpg", 60).read_bytes()
    half = len(thumb) // 2
    # JUMBF über zwei APP11-Segmente verteilt: das Vorschaubild ist mittendrin zerschnitten
    head = b"JP\x00\x01" + struct.pack(">I", 1) + b"\x00\x00\x00\x10jumbc2pa"
    data = base[:2] + _app11(head + thumb[:half]) + _app11(head[:4] + struct.pack(">I", 2) + thumb[half:]) + base[2:]
    p = tmp_path / "c2pa.jpg"
    p.write_bytes(data)
    r = inspect_path(p)
    assert not r.groups.get("Eingebettete Dateien (Signatursuche)")
    assert not any("per Signatur" in w for w in r.warnings)


# --- Video: Vorschau und DJI-Untertitel --------------------------------------------------------------------------

def _dji_srt(n: int = 20) -> str:
    cues = []
    for i in range(n):
        cues.append(f"{i + 1}\n00:00:00,{i * 40:03d} --> 00:00:00,{i * 40 + 40:03d}\n<font size=\"28\">FrameCnt: {i + 1}\n"
                    f"2024-08-17 16:42:{i:02d}.000\n[iso: 100] [shutter: 1/1000.0] [latitude: {47.6779 + i * 1e-4:.6f}] "
                    f"[longitude: {19.1732 + i * 1e-4:.6f}] [rel_alt: 1.2 abs_alt: {402 + i}.0] </font>\n")
    return "\n".join(cues)


def test_dji_formats():
    pts, home = dji_points(_dji_srt(3))
    assert len(pts) == 3 and pts[0]["lat"] == pytest.approx(47.6779) and pts[0]["alt"] == 402
    old = "1\n00:00:00,000 --> 00:00:01,000\nHOME(19.1700,47.6700) 2017.08.05 14:11:51\nGPS(19.1732,47.6779,19) BAROMETER:3.2\n"
    pts, home = dji_points(old)
    assert pts[0]["lat"] == pytest.approx(47.6779) and pts[0]["lon"] == pytest.approx(19.1732)
    assert home == pytest.approx((47.67, 19.17))
    mid = "1\n00:00:00,000 --> 00:00:01,000\nF/2.8, SS 1000.0, ISO 100, EV 0, GPS (19.1732, 47.6779, 19), D 12.3m\n"
    assert dji_points(mid)[0][0]["lat"] == pytest.approx(47.6779)
    assert dji_points("1\n00:00:00,000 --> 00:00:01,000\nHallo Welt\n") == ([], None)


def test_dji_subtitle_track_and_srt_file(tmp_path):
    srt = tmp_path / "DJI_0001.SRT"
    srt.write_text(_dji_srt(), encoding="utf-8")
    mp4 = tmp_path / "DJI_0001.MP4"
    proc = tools.run("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25", "-i", srt,
                                "-t", "1", "-c:v", "mpeg4", "-c:s", "mov_text", "-y", mp4])
    assert proc.returncode == 0, proc.stderr
    for p in (mp4, srt):
        r = inspect_path(p)
        start = r.field("Telemetrie (GPS-Verlauf)", "Start")
        assert start is not None and start.value.startswith("47.677900") and start.risk == RISK_WARN
        assert "Standort" in summarize(r).verdict
    assert inspect_path(mp4).preview.startswith("data:image/jpeg;base64,")


def test_video_preview(mov):
    assert mov.preview.startswith("data:image/jpeg;base64,")


# --- Audio: mehrere ID3-Tags, ID3 in WAV/AIFF, APE --------------------------------------------------------------

def _ape(items: dict[str, str]) -> bytes:
    body = b"".join(struct.pack("<II", len(v.encode()), 0) + k.encode() + b"\0" + v.encode() for k, v in items.items())
    footer = b"APETAGEX" + struct.pack("<IIII", 2000, len(body) + 32, len(items), 0) + b"\0" * 8
    return body + footer


def test_two_id3_tags_and_ape(tmp_path):
    p = fx.mp3_id3(tmp_path / "a.mp3", v1=True)
    data = p.read_bytes()
    second = fx.id3v23([fx._frame("COMM", b"\x00deu\x00RMCANARY_ZWEITES_TAG")])
    v1 = data[-128:]
    data = second + data[:-128] + _ape({"Comment": "RMCANARY_APE_KOMMENTAR", "Title": "Lied"}) + v1
    p.write_bytes(data)
    assert len(find_id3v2(data, len(data), "mp3")) == 2
    start, end = find_ape(data, len(data), None)
    assert ("Comment", "RMCANARY_APE_KOMMENTAR", False) in parse_ape(data, start, end)
    r = inspect_path(p)
    groups = [g for g in r.groups if g.startswith("ID3-Tag")]
    assert len(groups) == 2
    ape = r.field("APE-Tag", "Comment")
    assert ape.risk == RISK_WARN and ape.cat == CAT_TEXT
    assert {"audio", "beschreibung"} >= _where(r, "Comment", "APE-Tag")


def test_id3_chunk_in_wav_and_aiff(tmp_path):
    tag = fx.id3v23([fx._frame("TOWN", b"\x00RMCANARY_BESITZER")])
    pad = b"\0" if len(tag) % 2 else b""
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    data = b"\0\0" * 400
    chunks = (b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data +
              b"id3 " + struct.pack("<I", len(tag)) + tag + pad)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)
    r = inspect_path(wav)
    g = next(g for g in r.groups if g.startswith("ID3-Tag"))
    assert "WAV" in g and any("RMCANARY_BESITZER" in str(f.value) and f.risk == RISK_WARN for f in r.groups[g])

    aiff = tmp_path / "a.aiff"
    proc = tools.run("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "sine=d=0.2", "-y", aiff])
    assert proc.returncode == 0, proc.stderr
    raw = aiff.read_bytes()
    body = raw[12:] + b"ID3 " + struct.pack(">I", len(tag)) + tag + pad
    aiff.write_bytes(b"FORM" + struct.pack(">I", 4 + len(body)) + raw[8:12] + body)
    r = inspect_path(aiff)
    assert any(g.startswith("ID3-Tag") and "AIFF" in g for g in r.groups)
