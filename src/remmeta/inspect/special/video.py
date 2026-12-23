"""Video: Telemetrie-Spuren (GPS-Verlauf und Sensoren von GoPro, DJI, Apple, Dashcams …) und MKV-Anhänge."""

from __future__ import annotations

import math
import re

from ...core import tools
from .. import fmt, formats
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_PLACE
from . import as_float

GROUP_TRACK = "Telemetrie (GPS-Verlauf)"
GROUP_SENSORS = "Telemetrie (Sensoren)"
GROUP_ATTACH = "MKV-Anhänge"
MAX_ROWS = 12
_DOC = re.compile(r"^Doc(\d+)(?:-(\d+))?:([^:]+):(.+)$")


def haversine(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Entfernung in Metern."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(h)))


_STREAMS = {"Accelerometer": "Beschleunigung", "Gyroscope": "Drehrate (Gyroskop)", "Magnetometer": "Kompass",
            "Gravity Vector": "Schwerkraft-Richtung", "CameraOrientation": "Kamera-Ausrichtung",
            "ImageOrientation": "Bild-Ausrichtung", "Face Coordinates and details": "Gesichtserkennung",
            "Exposure time (shutter speed)": "Belichtungszeit", "Sensor ISO": "ISO",
            "White Balance temperature (Kelvin)": "Weißabgleich", "Average luminance": "Helligkeit",
            "Scene classification": "Szenen-Erkennung (z. B. Schnee, Stadt, Innenraum)",
            "Microphone is Wet": "Mikrofon nass", "Wind Processing": "Windgeräusch-Filter",
            "AGC audio level": "Audiopegel", "Predominant hue": "Vorherrschende Farbe"}


def track_points(meta: dict) -> tuple[list[dict], dict]:
    """Messpunkte und weitere Angaben aus ExifTool-Ausgabe mit ``-ee -G3:1`` (Schlüssel „Doc3-2:Track4:Tag“).

    Ortungsgüte (GPSMeasureMode/GPSHPositioningError) steht nur beim ersten Messpunkt eines Blocks und gilt für
    alle Punkte dieses Blocks. Punkte ohne Satellitenempfang werden mit ``valid=False`` geliefert.
    """
    docs: dict[tuple[int, int], dict] = {}
    extra: dict[str, list[str]] = {"streams": [], "devices": []}
    for key, value in meta.items():
        m = _DOC.match(key.split(" (")[0])
        if not m:
            continue
        idx = (int(m.group(1)), int(m.group(2) or 0))
        tag = m.group(4)
        if tag in ("StreamName", "DeviceName"):
            for v in (value if isinstance(value, list) else [value]):
                name = str(v).split("[")[0].strip()
                lst = extra["streams" if tag == "StreamName" else "devices"]
                if name and name not in lst:
                    lst.append(name)
            continue
        docs.setdefault(idx, {"track": m.group(3)})[tag] = value
    points = []
    fix: dict[int, bool] = {}
    for idx in sorted(docs):
        d = docs[idx]
        if "GPSMeasureMode" in d or "GPSHPositioningError" in d:
            mode = str(d.get("GPSMeasureMode", "3"))
            err = as_float(d.get("GPSHPositioningError"))
            fix[idx[0]] = mode not in ("0", "1") and not (err is not None and err >= 99)
        lat, lon = as_float(d.get("GPSLatitude")), as_float(d.get("GPSLongitude"))
        if lat is None or lon is None or (abs(lat) < 1e-7 and abs(lon) < 1e-7) or abs(lat) > 90 or abs(lon) > 180:
            continue
        points.append({"lat": lat, "lon": lon, "alt": as_float(d.get("GPSAltitude")),
                       "speed": as_float(d.get("GPSSpeed")), "time": d.get("GPSDateTime"),
                       "track": d["track"], "valid": fix.get(idx[0], True)})
    return points, extra


def summarize_track(points: list[dict]) -> dict:
    """Kennzahlen; Sprünge über 1 km zwischen zwei Messpunkten (Messfehler) zählen nicht zur Strecke."""
    dist = 0.0
    jumps = 0
    for p, q in zip(points, points[1:]):
        d = haversine((p["lat"], p["lon"]), (q["lat"], q["lon"]))
        if d > 1000:
            jumps += 1
        else:
            dist += d
    lats, lons = [p["lat"] for p in points], [p["lon"] for p in points]
    alts = [p["alt"] for p in points if p["alt"] is not None]
    speeds = [p["speed"] for p in points if p["speed"] is not None]
    times = [p["time"] for p in points if p["time"]]
    return {"n": len(points), "dist": dist, "jumps": jumps, "bbox": (min(lats), min(lons), max(lats), max(lons)),
            "alt": (min(alts), max(alts)) if alts else None, "vmax": max(speeds) if speeds else None,
            "start": points[0], "end": points[-1], "t0": times[0] if times else None,
            "t1": times[-1] if times else None}


def _num(v: float, d: int = 1) -> str:
    return fmt.num(v, d)


def _has_telemetry(f: FileInput) -> bool:
    if f.probe and any(s.get("codec_type") == "data" for s in f.probe.get("streams", [])):
        return True
    p = f.parsed
    if p and any("Datenspur" in w or "Metadaten-Spur" in w for w in p.warnings):
        return True
    return any(k.startswith("Track") and ("GPS" in k or "Accelerometer" in k) for k in (f.exif or {}))


class Telemetry:
    name = "Telemetrie"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.family == "video" and ctx.exiftool is not None and ctx.options.engines and _has_telemetry(f)

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        meta = ctx.exiftool.read(f.path, args=("-j", "-a", "-n", "-ee", "-G3:1", "-api", "LargeFileSupport=1",
                                               "-GPSLatitude", "-GPSLongitude", "-GPSAltitude", "-GPSSpeed",
                                               "-GPSDateTime", "-GPSMeasureMode", "-GPSHPositioningError",
                                               "-StreamName", "-DeviceName"), timeout=600)
        all_points, extra = track_points(meta)
        for dev in extra["devices"]:
            r.add(GROUP_SENSORS, "Gerät", dev, risk=RISK_INFO, note="Name aus der Datenspur")
        if extra["streams"]:
            names = ["GPS-Position" if s.startswith("GPS") else _STREAMS.get(s, s) for s in extra["streams"]]
            r.add(GROUP_SENSORS, "Messwerte", ", ".join(dict.fromkeys(names)),
                  note="laufend während der Aufnahme mitgeschrieben (bei ExifTool steht nur der letzte Wert)")
            if any("Face" in s for s in extra["streams"]):
                r.add(GROUP_SENSORS, "Gesichtserkennung", "Positionen erkannter Gesichter werden mitgeschrieben",
                      risk=RISK_INFO)
        points = [p for p in all_points if p["valid"]]
        add_track(r, points, len(all_points) - len(points))
        return r


def add_track(r: AnalyzerResult, points: list[dict], invalid: int = 0, source: str = "") -> None:
    """GPS-Verlauf als Zeilen der Gruppe „Telemetrie (GPS-Verlauf)“ (Kennzahlen und Stichproben)."""
    g = GROUP_TRACK
    if invalid and not points:
        r.add(g, "GPS-Spur", f"{_num(invalid, 0)} Messpunkte, aber ohne Satellitenempfang",
              note="die Koordinaten sind ungültig (Gerät hatte noch keine Ortung) und verraten keinen Ort")
        return
    if not points:
        return
    if source:
        r.add(g, "Quelle", source)
    s = summarize_track(points)
    tracks = sorted({p["track"] for p in points})
    r.add(g, "Messpunkte", f"{_num(s['n'], 0)} (Spur {', '.join(tracks)})" +
          (f"; {_num(invalid, 0)} weitere ohne Satellitenempfang übergangen" if invalid else ""),
          risk=RISK_WARN, cat=CAT_PLACE)
    if s["t0"]:
        r.add(g, "Zeitraum", f"{s['t0']} bis {s['t1']}" if s["t1"] != s["t0"] else str(s["t0"]), risk=RISK_INFO)
    r.add(g, "Start", f"{s['start']['lat']:.6f}, {s['start']['lon']:.6f}", risk=RISK_WARN, cat=CAT_PLACE)
    r.add(g, "Ende", f"{s['end']['lat']:.6f}, {s['end']['lon']:.6f}", risk=RISK_WARN, cat=CAT_PLACE)
    r.add(g, "Strecke", f"{_num(s['dist'] / 1000, 2)} km" +
          (f" ({s['jumps']} Sprünge über 1 km als Messfehler übergangen)" if s["jumps"] else ""))
    la0, lo0, la1, lo1 = s["bbox"]
    r.add(g, "Gebiet", f"{la0:.5f}, {lo0:.5f} bis {la1:.5f}, {lo1:.5f}", risk=RISK_WARN, cat=CAT_PLACE)
    if s["alt"]:
        r.add(g, "Höhe", f"{_num(s['alt'][0])} bis {_num(s['alt'][1])} m")
    if s["vmax"]:
        r.add(g, "Höchste Geschwindigkeit", f"{_num(s['vmax'])} km/h")
    step = max(1, (len(points) - 1) // (MAX_ROWS - 1)) if len(points) > MAX_ROWS else 1
    rows = points[::step][:MAX_ROWS - 1] + ([points[-1]] if len(points) > MAX_ROWS else [])
    for i, p in enumerate(rows, 1):
        extra_txt = (f", {_num(p['alt'])} m" if p["alt"] is not None else "") + \
            (f", {_num(p['speed'])} km/h" if p["speed"] else "")
        r.add(g, f"Punkt {i}" + (f" ({p['time']})" if p["time"] else ""), f"{p['lat']:.6f}, {p['lon']:.6f}{extra_txt}",
              risk=RISK_WARN, cat=CAT_PLACE)
    r.warnings.append(f"GPS-Verlauf mit {_num(s['n'], 0)} Messpunkten eingebettet "
                      f"({_num(s['dist'] / 1000, 2)} km Strecke)")


# --- DJI-Untertitel (Telemetrie als Text, je Bild eine Zeile) --------------------------------------------------

_SRT_TIME = re.compile(r"(\d{4}[-.]\d{2}[-.]\d{2}[ T]\d{2}:\d{2}:\d{2})")
_DJI_NEW = re.compile(r"\[latitude\s*:\s*(-?\d+(?:\.\d+)?)\]\s*\[long(?:i|t)tude\s*:\s*(-?\d+(?:\.\d+)?)\]", re.I)
_DJI_ALT = re.compile(r"abs_alt\s*:\s*(-?\d+(?:\.\d+)?)", re.I)
_DJI_GPS = re.compile(r"GPS\s*\(\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*(?:,\s*(-?\d+(?:\.\d+)?))?")  # Länge zuerst
_DJI_HOME = re.compile(r"HOME\s*\(\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)")
MAX_SRT = 32 * 1024 * 1024


def dji_points(text: str) -> tuple[list[dict], tuple[float, float] | None]:
    """Messpunkte aus DJI-Untertiteln (alle bekannten Schreibweisen) und der Startpunkt (HOME), falls vorhanden."""
    points: list[dict] = []
    home = None
    for cue in re.split(r"\r?\n\s*\r?\n", text):
        lat = lon = alt = None
        m = _DJI_NEW.search(cue)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            a = _DJI_ALT.search(cue)
            alt = float(a.group(1)) if a else None
        else:
            m = _DJI_GPS.search(cue)
            if m:
                lon, lat = float(m.group(1)), float(m.group(2))
                alt = float(m.group(3)) if m.group(3) else None
        h = _DJI_HOME.search(cue)
        if h and home is None and (float(h.group(1)) or float(h.group(2))):
            home = (float(h.group(2)), float(h.group(1)))
        if lat is None or lon is None or (abs(lat) < 1e-7 and abs(lon) < 1e-7) or abs(lat) > 90 or abs(lon) > 180:
            continue
        t = _SRT_TIME.search(cue)
        points.append({"lat": lat, "lon": lon, "alt": alt, "speed": None, "time": t.group(1) if t else None,
                       "track": "Untertitel", "valid": True})
    return points, home


def _subtitle_streams(f: FileInput) -> list[dict]:
    return [s for s in (f.probe or {}).get("streams", []) if s.get("codec_type") == "subtitle"
            and s.get("codec_name") in ("mov_text", "subrip", "srt", "text", "ass", "ssa", "webvtt")]


class DjiSubtitles:
    """DJI-Drohnen und manche Action-Kameras schreiben GPS je Bild als Untertitel (in die Datei oder als .SRT)."""

    name = "Untertitel-Telemetrie"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        if f.kind.family == "video":
            return ctx.options.engines and bool(_subtitle_streams(f))
        return f.display_name.lower().endswith(".srt") and 0 < f.size <= MAX_SRT

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        if f.kind.family == "video":
            idx = _subtitle_streams(f)[0].get("index")
            proc = tools.run("ffmpeg", ["-v", "error", "-i", f.path.absolute(), "-map", f"0:{idx}", "-f", "srt", "-"],
                             timeout=300)
            text = proc.stdout[:MAX_SRT].decode("utf-8", "replace")
            source = f"Untertitelspur {idx}, DJI-Format"
        else:
            text = bytes(f.data[:MAX_SRT]).decode("utf-8", "replace")
            source = "Untertiteldatei, DJI-Format"
        points, home = dji_points(text)
        if home:
            r.add(GROUP_TRACK, "Startpunkt (HOME)", f"{home[0]:.6f}, {home[1]:.6f}", risk=RISK_WARN, cat=CAT_PLACE,
                  note="Ort, an dem die Drohne gestartet ist")
        add_track(r, points, source=source)
        return r


# --- Vorschaubild ----------------------------------------------------------------------------------------------

class VideoPreview:
    """Ein Einzelbild aus dem Video als Vorschau (bei 10 % der Dauer, höchstens nach 5 Sekunden)."""

    name = "Video-Vorschau"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        if f.kind.family != "video" or not ctx.options.engines or not f.probe:
            return False
        return any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
                   for s in f.probe.get("streams", []))

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        from .images import make_preview

        r = AnalyzerResult()
        dur = as_float(f.probe.get("format", {}).get("duration")) or 0
        at = min(5.0, dur * 0.1) if dur > 0.5 else 0
        out = ctx.new_temp_path("vorschau.png")
        proc = tools.run("ffmpeg", ["-v", "error", "-ss", f"{at:.2f}", "-i", f.path.absolute(), "-map", "0:v:0",
                                    "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-y", out], timeout=120)
        if proc.returncode == 0 and out.is_file() and out.stat().st_size:
            r.preview = make_preview(out)
        return r


# --- MKV-Anhänge -----------------------------------------------------------------------------------------------

_SEGMENT, _ATTACHMENTS, _ATTACHED, _FNAME, _FMIME, _FDATA, _FDESC = (0x18538067, 0x1941A469, 0x61A7, 0x466E,
                                                                      0x4660, 0x465C, 0x467E)
_CLUSTER = 0x1F43B675


def _elements(b, pos: int, end: int):
    while pos < end:
        try:
            eid, p = formats._ebml_vint(b, pos, end, True)
            size, p = formats._ebml_vint(b, p, end, False)
        except (IndexError, ValueError, formats.ParseError):
            return
        unknown = size < 0  # unbekannte Größe (Live-Aufnahme): reicht bis zum Ende des Elternelements
        yield eid, p, (end - p if unknown else size), unknown
        if unknown:
            return
        pos = p + size


def mkv_attachments(b, size: int) -> list[tuple[str, str, str, int, int]]:
    """[(Dateiname, MIME, Beschreibung, Offset, Länge)] aller Anhänge."""
    out = []
    for eid, p, sz, unknown in _elements(b, 0, size):
        if eid != _SEGMENT:
            continue
        seg_end = size if unknown or p + sz > size else p + sz
        for eid2, p2, sz2, unk2 in _elements(b, p, seg_end):
            if eid2 == _CLUSTER and unk2:
                break
            if eid2 != _ATTACHMENTS:
                continue
            for eid3, p3, sz3, _u in _elements(b, p2, min(p2 + sz2, seg_end)):
                if eid3 != _ATTACHED:
                    continue
                name = mime = desc = ""
                data = None
                for eid4, p4, sz4, _u4 in _elements(b, p3, min(p3 + sz3, seg_end)):
                    if eid4 == _FNAME:
                        name = bytes(b[p4:p4 + min(sz4, 512)]).decode("utf-8", "replace")
                    elif eid4 == _FMIME:
                        mime = bytes(b[p4:p4 + min(sz4, 128)]).decode("latin-1", "replace")
                    elif eid4 == _FDESC:
                        desc = bytes(b[p4:p4 + min(sz4, 1024)]).decode("utf-8", "replace")
                    elif eid4 == _FDATA:
                        data = (p4, min(sz4, size - p4))
                if data:
                    out.append((name or "anhang.bin", mime, desc, data[0], data[1]))
    return out


class MkvAttachments:
    name = "MKV-Anhänge"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("mkv", "webm") and f.size > 16

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        for name, mime, desc, off, size in mkv_attachments(f.data, f.size)[:ctx.options.limits.max_children]:
            base = re.split(r"[\\/]", name)[-1] or "anhang.bin"
            fonts = mime.startswith(("font/", "application/x-truetype", "application/vnd.ms-opentype",
                                     "application/font")) or base.lower().endswith((".ttf", ".otf", ".woff", ".woff2"))
            r.add(GROUP_ATTACH, base, f"{mime or 'unbekannter Typ'}, {size} Bytes" + (f" – „{desc}“" if desc else ""),
                  key=f"{off}:{size}", risk=RISK_INFO if fonts else RISK_WARN,
                  note="Schrift für Untertitel (üblich)" if fonts else "angehängte Datei")
            if base != name:
                r.add(GROUP_ATTACH, "Gespeicherter Name", name, risk=RISK_WARN,
                      note="Pfad auf dem Rechner, auf dem das Video erstellt wurde (oft mit Benutzername)")
            r.children.append(EmbeddedItem(base, "MKV-Anhang", size, offset=off))
        non_fonts = [c for c in r.groups.get(GROUP_ATTACH, []) if c.risk == RISK_WARN and c.name != "Gespeicherter Name"]
        if non_fonts:
            r.warnings.append(f"{len(non_fonts)} Datei(en) an das Video angehängt")
        return r
