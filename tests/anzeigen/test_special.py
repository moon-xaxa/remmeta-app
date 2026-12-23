"""Spezial-Analysen (V3): Bilder, Video, Audio. Nur ausgedachte Testdaten."""

from __future__ import annotations

import json

import pytest

import fixtures_v3 as fx
from remmeta.inspect import formats, inspect_path
from remmeta.inspect.export_html import render_html
from remmeta.inspect.model import RISK_WARN, Report
from remmeta.inspect.special import ai, jpeg, timeinfo, video
from remmeta.inspect.summary import summarize
from remmeta.ui.api import export_json, report_payload


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    """Jede Testdatei einmal erzeugen und untersuchen (spart Zeit)."""
    d = tmp_path_factory.mktemp("v3")
    makers = {
        "ijg": lambda p: fx.jpeg_ijg(p, 75), "ijg_cam": lambda p: fx.jpeg_ijg(p, 90, make="RMCANARY_Make"),
        "thumb_ok": lambda p: fx.jpeg_with_thumbnail(p, True), "thumb_bad": lambda p: fx.jpeg_with_thumbnail(p, False),
        "mpf": fx.jpeg_with_mpf, "motion": fx.jpeg_motion_photo, "gps": fx.jpeg_gps, "ai_xmp": fx.jpeg_ai_xmp,
    }
    files = {"ijg": "a.jpg", "ijg_cam": "b.jpg", "thumb_ok": "c.jpg", "thumb_bad": "d.jpg", "mpf": "e.jpg",
             "motion": "f.jpg", "gps": "g.jpg", "ai_xmp": "h.jpg"}
    makers.update({"a1111": fx.png_a1111, "comfy": fx.png_comfy, "svg": fx.svg_traces, "mov": fx.mov_apple,
                   "mkv": fx.mkv_attachment, "mp3": fx.mp3_id3, "flac": fx.flac, "midi": fx.midi,
                   "m4a": fx.m4a_itunes, "bwf": fx.bwf,
                   "mp3_junk": lambda p: fx.mp3_id3(p, v1=False, junk=b"PK\x05\x06RMCANARY_versteckt" * 8)})
    files.update({"a1111": "i.png", "comfy": "j.png", "svg": "k.svg", "mov": "l.mov", "mkv": "m.mkv", "mp3": "n.mp3",
                  "flac": "o.flac", "midi": "p.mid", "m4a": "q.m4a", "bwf": "r.wav", "mp3_junk": "s.mp3"})
    cache: dict[str, Report] = {}

    def get(name: str) -> Report:
        if name not in cache:
            cache[name] = inspect_path(makers[name](d / files[name]))
        return cache[name]

    return get


def values(r: Report, group: str) -> dict[str, str]:
    return {f.name: str(f.value) for f in r.groups.get(group, [])}


# --- JPEG-Speicherung -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("q", [50, 75, 90, 95])
def test_ijg_quality_exact(q):
    data = fx._pil_jpeg(quality=q)
    tables, comps = jpeg.read_tables(data, len(data))
    assert jpeg.ijg_quality(tables) == (q, True)
    assert jpeg.subsampling(comps) == "4:2:0"


def test_subsampling_444():
    data = fx._pil_jpeg(quality=90, subsampling=0)
    assert jpeg.subsampling(jpeg.read_tables(data, len(data))[1]) == "4:4:4"


def test_jpeg_save_group(reports):
    v = values(reports("ijg"), "JPEG-Speicherung")
    assert "Quality 75" in v["Erkannt an den Tabellen"] or "Qualität 75" in v["Erkannt an den Tabellen"]
    assert v["Qualität (geschätzt)"].startswith("75")
    assert "Hinweis" not in v
    cam = values(reports("ijg_cam"), "JPEG-Speicherung")
    assert "neu gespeichert" in reports("ijg_cam").field("JPEG-Speicherung", "Hinweis").note
    assert "RMCANARY_Make" in cam["Hinweis"]
    assert any(f.label == "Zuletzt gespeichert mit" for f in summarize(reports("ijg")).facts)


# --- Vorschaubild ---------------------------------------------------------------------------------------------

def test_preview_present_for_images(reports):
    r = reports("ijg")
    assert r.preview.startswith("data:image/jpeg;base64,")
    assert reports("mp3").preview == ""


def test_thumbnail_matching(reports):
    r = reports("thumb_ok")
    f = r.field("Vorschaubilder", "EXIF-Vorschaubild")
    assert f is not None and f.value.startswith("stimmt überein") and f.risk != RISK_WARN
    assert summarize(r).pairs == []


def test_thumbnail_mismatch(reports):
    r = reports("thumb_bad")
    f = r.field("Vorschaubilder", "EXIF-Vorschaubild")
    assert f is not None and f.value.startswith("weicht deutlich ab") and f.risk == RISK_WARN
    assert any("Vorschaubild zeigt etwas anderes" in w for w in r.warnings)
    s = summarize(r)
    assert "abweichendes Vorschaubild" in s.verdict
    assert len(s.pairs) == 1 and s.pairs[0]["main"] == r.preview and s.pairs[0]["other"].startswith("data:image/jpeg")
    payload = report_payload(r)
    assert payload["preview"] and payload["summary"]["pairs"]
    exported = json.loads(export_json(r))["bericht"]
    assert "preview" not in exported and "pairs" not in exported["summary"]
    assert "data:image" not in json.dumps(exported)
    html = render_html(r)
    assert 'class="pair"' in html and "img-src data:" in html


def test_thumbnail_compare_pure():
    from remmeta.inspect.special.images import compare
    grad = [x * 10 for x in range(24)] * 24
    brighter = [min(255, v + 15) for v in grad]
    stripes = [255 * ((i // 3) % 2) for i in range(576)]
    assert compare((320, 240, grad), (160, 120, brighter))[0] == "stimmt überein"
    assert compare((320, 240, grad), (160, 90, grad))[0] == "weicht deutlich ab"  # anderes Seitenverhältnis
    assert compare((320, 240, grad), (160, 120, stripes))[0] == "weicht deutlich ab"
    assert compare((320, 240, [100] * 576), (160, 120, [102] * 576))[0] == "stimmt überein"  # einfarbig


# --- Mehrbild-JPEG / Bewegungsfoto ---------------------------------------------------------------------------

def test_mpf_extra_image(reports):
    r = reports("mpf")
    v = values(r, "Zusatzteile (MPF/XMP)")
    assert any("Disparität" in k for k in v)
    assert not any("unbekannte Daten" in w or "nach dem regulären Dateiende" in w for w in r.warnings)
    assert values(r, "Angehängte Daten")["Nach dem Dateiende"].endswith("Zusatzteile des Bildes (siehe oben)")
    assert any(c.origin.startswith("Zusatzteil") for c in r.children)


def test_motion_photo(reports):
    r = reports("motion")
    v = values(r, "Zusatzteile (MPF/XMP)")
    assert "Container: Bewegungsfoto (Video) (video/mp4)" in v
    assert "Bewegungsfoto (Video) (video/mp4) im Bild enthalten" in r.warnings
    child = next(c for c in r.children if c.name.startswith("Bewegungsfoto"))
    assert child.kind == "mp4"
    assert "versteckte Zusatzdaten" in summarize(r).verdict


# --- KI-Kennzeichen -------------------------------------------------------------------------------------------

def test_parse_a1111():
    prompt, neg, settings = ai.parse_a1111(fx.A1111)
    assert prompt.startswith("RMCANARY Katze") and neg.startswith("unscharf")
    d = dict(settings)
    assert d["Seed"] == "123456789" and d["Model"] == "RMCANARY_modell_v1" and d["Lora hashes"] == "a: 1, b: 2"


def test_png_a1111(reports):
    r = reports("a1111")
    v = values(r, "KI-Kennzeichen")
    assert v["Prompt"].startswith("RMCANARY Katze") and v["Seed"] == "123456789"
    assert r.field("KI-Kennzeichen", "Prompt").cat == "KI-Prompt"
    s = summarize(r)
    assert "KI-Prompt" in s.verdict
    assert any(f.label == "KI-Kennzeichen" and "Prompt eingebettet" in f.value for f in s.facts)
    assert not any(x.text.startswith("KI-Kennzeichen:") for x in s.findings)  # steht schon als Eckdatum da


def test_png_comfy(reports):
    v = values(reports("comfy"), "KI-Kennzeichen")
    assert v["Erzeugt mit"].startswith("ComfyUI")
    assert "RMCANARY_sdxl.safetensors" in v["Modelle"] and "RMCANARY_COMFY" in v["Prompt"]
    assert v["Seed"] == "4242" and "RMCANARY_urlaub_2024.jpg" in v["Eingabedateien"]


def test_ai_source_type_and_software(reports):
    r = reports("ai_xmp")
    v = values(r, "KI-Kennzeichen")
    assert v["Quellenart (IPTC)"].startswith("mit KI erzeugt")
    assert v["Hinweis auf KI-Programm"] == "Adobe Firefly"
    assert any(w.startswith("KI-Kennzeichen:") for w in r.warnings)


def test_source_type_mapping():
    assert ai.source_type("Trained Algorithmic Media")[1] is True
    assert ai.source_type("http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture") == \
        ("Aufnahme einer Kamera", False)


# --- Standort und Zeit ----------------------------------------------------------------------------------------

def test_gps_details(reports):
    r = reports("gps")
    v = values(r, "Standort (GPS)")
    assert v["Koordinaten"] == "47.123400, 19.567800"
    assert v["Höhe"].startswith("520") and "Südost" in v["Blickrichtung der Kamera"]
    assert v["Geschwindigkeit"].startswith("50") and v["Genauigkeit"] == "± 4,5 m"
    assert "2024:05:06 05:08:09" in v["GPS-Zeit (UTC)"]
    t = values(r, "Aufnahmezeit")
    assert t["Zeitzone (abgeleitet)"] == "UTC+2"
    assert "14 Tage nach der Aufnahme" in t["Zuletzt geändert"]
    assert any(f.label == "Zeitzone" and f.value == "UTC+2" for f in summarize(r).facts)


def test_timezone_helpers():
    local = timeinfo.parse("2024:05:06 07:08:09")[0]
    utc = timeinfo.parse("2024:05:06 05:08:11")[0]
    assert timeinfo.offset_text(timeinfo.derive_offset(local, utc)) == "UTC+2"
    assert timeinfo.offset_text(timeinfo.parse("2024:01:01 00:00:00-05:30")[1]) == "UTC−5:30"
    assert timeinfo.derive_offset(local, timeinfo.parse("2024:05:01 05:08:11")[0]) is None


def test_apple_live_photo_video(reports):
    r = reports("mov")
    v = values(r, "Apple-Kennungen")
    assert v["Live-Photo-ID"] == "RMCANARY-LIVE-1234"
    assert values(r, "Aufnahmezeit")["Zeitzone (angegeben)"] == "UTC+2"
    s = summarize(r)
    assert any(f.label == "Verknüpfung" and "RMCANARY-LIVE-1234" in f.value for f in s.facts)


# --- SVG ------------------------------------------------------------------------------------------------------

def test_svg_traces(reports):
    r = reports("svg")
    fields = r.groups["SVG-Spuren"]
    v = {f.name: str(f.value) for f in fields}
    assert v["Erstellt mit"].startswith("Inkscape 1.3.2")
    assert v["Original-Dateiname"] == "RMCANARY_entwurf.svg"
    assert any(f.name == "Pfad" and f.value == fx.CANARY_PATH for f in fields)
    assert any(f.name == "Externer Verweis" and "RMCANARY_track" in f.value for f in fields)
    assert "RMCANARY_CREATOR" in " ".join(v.values())
    assert any("Kommentar" == f.name and "RMCANARY Kommentar" in f.value for f in fields)
    assert "SVG enthält JavaScript" in r.warnings
    assert any("Internet" in w for w in r.warnings)
    child = next(c for c in r.children if c.origin.startswith("SVG"))
    assert child.kind == "png"
    assert any("RMCANARY_SVG_EMBED" in str(f.value) for c in child.walk() for fs in c.groups.values() for f in fs)
    s = summarize(r)
    assert "Pfade oder Adressen" in s.verdict and "Verweise ins Internet" in s.verdict


def test_svg_path_regex_ignores_urls():
    from remmeta.inspect.special.svg import _PATH
    assert not _PATH.search('xmlns="http://www.w3.org/2000/svg"')
    assert _PATH.search(r'x="C:\Users\Max\a.png"')
    assert _PATH.search('href="file:///Users/max/Desktop/a.png"')


# --- Video ----------------------------------------------------------------------------------------------------

def test_mkv_attachment(reports):
    r = reports("mkv")
    v = values(r, "MKV-Anhänge")
    assert "notiz.txt" in v
    assert r.field("MKV-Anhänge", "Gespeicherter Name").risk == RISK_WARN  # ffmpeg speichert den vollen Pfad
    child = next(c for c in r.children if c.origin == "MKV-Anhang")
    assert child.name == "notiz.txt" and child.offset is not None
    texts = " ".join(str(f.value) for fs in child.groups.values() for f in fs)
    assert "max.mustermann@example.com" in texts
    assert any("angehängt" in w for w in r.warnings)


def test_track_points_and_summary():
    meta = {"Doc1:Track4:GPSLatitude": 47.0, "Doc1:Track4:GPSLongitude": 19.0, "Doc1:Track4:GPSMeasureMode": 3,
            "Doc1:Track4:GPSDateTime": "2024:05:06 07:00:00", "Doc1:Track4:GPSSpeed": 36.0,
            "Doc1-1:Track4:GPSLatitude": 47.001, "Doc1-1:Track4:GPSLongitude": 19.0,
            "Doc2:Track4:GPSLatitude": 47.002, "Doc2:Track4:GPSLongitude": 19.0, "Doc2:Track4:GPSMeasureMode": 3,
            "Doc2:Track4:GPSDateTime": "2024:05:06 07:00:02",
            "Doc3:Track4:GPSLatitude": 12.0, "Doc3:Track4:GPSLongitude": 99.0, "Doc3:Track4:GPSMeasureMode": 0,
            "Doc3-1:Track4:GPSLatitude": 13.0, "Doc3-1:Track4:GPSLongitude": 98.0,
            "Doc1:Track4:StreamName": "Accelerometer", "Doc1:Track4:StreamName (2)": "GPS (Lat., Long.)",
            "Doc1:Track4:DeviceName": "RMCANARY Cam"}
    pts, extra = video.track_points(meta)
    assert len(pts) == 5 and [p["valid"] for p in pts] == [True, True, True, False, False]
    assert extra["streams"] == ["Accelerometer", "GPS (Lat., Long.)"] and extra["devices"] == ["RMCANARY Cam"]
    s = video.summarize_track([p for p in pts if p["valid"]])
    assert 200 < s["dist"] < 250 and s["jumps"] == 0 and s["vmax"] == 36.0
    assert s["t0"] == "2024:05:06 07:00:00" and s["t1"] == "2024:05:06 07:00:02"


def test_haversine():
    assert abs(video.haversine((48.0, 11.0), (49.0, 11.0)) - 111195) < 200


# --- Audio ----------------------------------------------------------------------------------------------------

def test_mp3_structure_and_id3(reports):
    r = reports("mp3")
    p = formats.parse_main("mp3", open(r.path, "rb").read(), r.size)
    assert p.end == r.size and p.info["format"].startswith("MPEG-1 Layer III")
    assert [b.name for b in p.blocks][0] == "ID3v2.3" and p.blocks[-1].name == "ID3v1"
    v = values(r, "ID3-Tag (alle Frames)")
    assert v["TOWN (Datei-Besitzer)"] == "RMCANARY_BESITZER Max Mustermann"
    assert "max.mustermann@example.com" in v["POPM (Bewertung (mit E-Mail))"]
    assert "www.amazon.com (Amazon (Kauf))" in v["PRIV (Privater Frame)"]
    assert v["COMM (Kommentar)"] == "RMCANARY_KOMMENTAR [Sprache deu]"
    assert "RMCANARY_TXXX [Quelle]" == v["TXXX (Eigenes Textfeld)"]
    for w in ("ID3: Bewertung mit E-Mail-Adresse (POPM)", "ID3: Datei-Besitzer eingetragen (TOWN)",
              "ID3: eingebettetes Objekt (GEOB)"):
        assert w in r.warnings
    child = next(c for c in r.children if c.origin == "ID3-Frame GEOB")
    assert child.name == "geheim.txt" and child.size == len(fx.GEOB_TEXT)
    assert values(r, "ID3v1-Tag")["Kommentar"] == "RMCANARY_V1KOMM"
    assert values(r, "Kodierung")["Encoder"].startswith(("Lavc", "LAME"))
    assert not any("nach dem regulären Dateiende" in w for w in r.warnings)


def test_mp3_appended_data(reports):
    r = reports("mp3_junk")
    assert any("nach dem regulären Dateiende" in w for w in r.warnings)


def test_flac(reports):
    r = reports("flac")
    v = values(r, "Kodierung")
    assert v["Encoder"].startswith("Lavf") and len(v["Prüfsumme der Audiodaten (MD5)"]) == 32
    assert any(f.name.startswith("STREAMINFO") for f in r.groups["Struktur"])


def test_midi(reports):
    r = reports("midi")
    texts = values(r, "Texte aus der Struktur")
    assert texts["MIDI Copyright (Spur 1)"] == "RMCANARY_COPYRIGHT Max Mustermann"
    assert texts["MIDI Liedtext (Spur 1)"] == "La la RMCANARY"
    assert texts["MIDI Gerätedaten von"] == "Roland"
    p = formats.parse_main("midi", open(r.path, "rb").read(), r.size)
    assert p.end == r.size and "Ereignisse" in p.blocks[1].info


def test_midi_running_status_and_truncation():
    raw = b"MThd" + b"\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0" + b"MTrk\x00\x00\x00\x40\x00\xff\x03"
    p = formats.parse_midi(raw, 0, len(raw))
    assert p.end is None and any("abgeschnitten" in n for n in p.notes)


def test_itunes_purchase(reports):
    r = reports("m4a")
    v = values(r, "iTunes-Kauf")
    assert v["Apple-ID des Käufers"] == "max.mustermann@example.com"
    assert v["Besitzer"] == "RMCANARY Max Mustermann"
    assert any(w.startswith("Kaufdaten aus dem iTunes Store") for w in r.warnings)
    s = summarize(r)
    assert any(f.label == "Käufer (iTunes)" for f in s.facts) and "Namen" in s.verdict


def test_broadcast_wav(reports):
    v = values(reports("bwf"), "Broadcast-WAV")
    assert v["Urheber (Gerät/Programm/Person)"] == "RMCANARY Recorder"
    assert v["Urheber-Kennung"] == "DEZOOM1234567890RMSERIAL"
    assert "RMCANARY_Zoom" in v["Bearbeitungsverlauf"]


def test_id3_v24_synchsafe_and_unsync():
    from remmeta.inspect import id3
    body = b"TIT2" + bytes([0, 0, 0, 6]) + b"\x00\x00" + b"\x03Test\x00"
    tag = b"ID3\x04\x00\x00" + bytes([0, 0, 0, len(body)]) + body
    t = id3.parse_id3v2(tag, 0, len(tag))
    assert t.version == "2.4" and id3.decode_frame(t.frames[0]).value == "Test"
    # Unsynchronisation auf Tag-Ebene (v2.3): FF 00 → FF
    data = b"\x00a\xff\x00b"
    fr = b"TXXX" + len(data).to_bytes(4, "big") + b"\x00\x00" + data
    tag = b"ID3\x03\x00\x80" + bytes([0, 0, 0, len(fr)]) + fr
    t = id3.parse_id3v2(tag, 0, len(tag))
    assert t.frames[0].data == b"\x00a\xffb" and t.frames[0].data_offset is None
