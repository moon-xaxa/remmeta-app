"""Geodaten: GPX (Tracks, Routen, Wegpunkte), KML/KMZ (Google Earth/Maps) und GeoJSON.

Solche Dateien bestehen fast nur aus Orten und Zeiten: Wer einen Lauf als GPX weitergibt, verrät meist auch, wo die
Runde beginnt (oft vor der Haustür), wann trainiert wird, mit welcher Uhr und welchem Puls. Gelesen wird mit dem
vorhandenen lxml (sicherer Parser aus docutil) bzw. ``json``; eine eigene Bibliothek wie gpxpy deckt nur GPX ab und
liefert die Erweiterungen (Puls, Trittfrequenz, Genauigkeit) ohnehin nur als rohe XML-Elemente.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from dataclasses import dataclass, field

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE, CAT_LINK_ID, CAT_PERSON, CAT_PLACE, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, URL_RE, add_path, attr, find_paths, local, parse_xml, text_of
from .video import haversine

G = "Geodaten"
G_TRACK = "Geodaten: Strecken"
G_PLACE = "Geodaten: Orte"
G_SENS = "Geodaten: Messwerte"
G_MORE = "Geodaten: weitere Angaben"
MAX_GEO = 64 << 20
MAX_FEATURES = 20000
MAX_TRACKS = 20
MAX_PLACES = 40
MAX_MORE = 60
HOME_RADIUS = 200  # Meter: Start/Ende so nah beieinander gelten als derselbe Ort


@dataclass
class Pt:
    lat: float
    lon: float
    alt: float | None = None
    time: dt.datetime | None = None
    raw_time: str = ""


@dataclass
class Track:
    kind: str  # „Track“, „Route“, „Linie“ …
    name: str = ""
    points: list[Pt] = field(default_factory=list)
    info: dict[str, str] = field(default_factory=dict)  # Typ, Beschreibung, Quelle …


@dataclass
class Place:
    name: str
    pt: Pt
    info: dict[str, str] = field(default_factory=dict)


@dataclass
class Geo:
    fmt: str
    tracks: list[Track] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    other_points: int = 0  # Punkte von Flächen u. Ä. (zählen für Gebiet und Gesamtzahl)
    bbox_pts: list[Pt] = field(default_factory=list)
    sensors: dict[str, list[float]] = field(default_factory=dict)
    ext_tags: Counter = field(default_factory=Counter)


# --- Hilfen -------------------------------------------------------------------------------------------------------

def _time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    s = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?", s):
        try:
            return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if re.fullmatch(r"1\d{9}(\.\d+)?|1\d{12}", s):  # Unix-Zeit in s oder ms (GeoJSON-Eigenschaften)
        v = float(s)
        try:
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _t(d: dt.datetime | None) -> str:
    if d is None:
        return ""
    if d.tzinfo is None:
        return f"{d:%Y-%m-%d %H:%M:%S} (ohne Zeitzone)"
    return f"{d.astimezone(dt.UTC):%Y-%m-%d %H:%M:%S} UTC"


def _sort_key(d: dt.datetime) -> dt.datetime:
    return d if d.tzinfo else d.replace(tzinfo=dt.UTC)


def _coord(p: Pt) -> str:
    return f"{p.lat:.6f}, {p.lon:.6f}"


def _valid(lat: float | None, lon: float | None) -> bool:
    return lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and \
        not (abs(lat) < 1e-9 and abs(lon) < 1e-9)


def _float(v) -> float | None:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _dist(points: list[Pt]) -> tuple[float, int]:
    """Strecke in Metern. Bei Aufzeichnungen (Punkte mit Zeit) zählen Sprünge über 5 km (Lücken, Messfehler)
    nicht; bei geplanten Routen und gezeichneten Linien liegen Punkte oft weit auseinander."""
    total, jumps = 0.0, 0
    timed = sum(1 for p in points if p.time) > len(points) // 2
    for a, b in zip(points, points[1:]):
        d = haversine((a.lat, a.lon), (b.lat, b.lon))
        if timed and d > 5000:
            jumps += 1
        else:
            total += d
    return total, jumps


PAUSE = 600  # Sekunden ohne Punkt: Pause bzw. Aufzeichnung unterbrochen


def _moving(points: list[Pt]) -> tuple[float, int, float]:
    """Bewegungszeit in Sekunden, Zahl der Pausen (> 10 min oder Sprung > 5 km) und ihre Dauer."""
    moving = pause_s = 0.0
    pauses = 0
    prev = None
    for p in points:
        if p.time is None:
            continue
        if prev is not None:
            dtv = (_sort_key(p.time) - _sort_key(prev.time)).total_seconds()
            if dtv > PAUSE or haversine((prev.lat, prev.lon), (p.lat, p.lon)) > 5000:
                pauses += 1
                pause_s += max(dtv, 0)
            elif dtv > 0:
                moving += dtv
        prev = p
    return moving, pauses, pause_s


def _km(m: float) -> str:
    return f"{fmt.num(m / 1000, 2)} km"


def _device_like(text: str) -> bool:
    return bool(re.search(r"garmin|forerunner|fenix|fēnix|edge \d|epix|venu|vivo|instinct|enduro|etrex|gpsmap|oregon|"
                          r"montana|suunto|polar |coros|wahoo|elemnt|bryton|iphone|ipad|apple watch|android|pixel|"
                          r"galaxy|samsung|huawei|xiaomi|amazfit|fitbit|sigma|hammerhead|karoo", text, re.I))


def _add_text(r: AnalyzerResult, group: str, label: str, value: str, *, note: str = "") -> None:
    """Freitext: E-Mail-Adressen und Pfade darin zusätzlich melden."""
    value = value.strip()
    if not value:
        return
    r.add(group, label, value[:2000], risk=RISK_WARN, cat=CAT_TEXT, note=note)
    for m in dict.fromkeys(EMAIL_RE.findall(value)):
        r.add(group, f"E-Mail-Adresse ({label})", m, risk=RISK_WARN, cat=CAT_PERSON)
    for p in find_paths(value, 5):
        add_path(r, group, f"Pfad ({label})", p)


# --- GPX ----------------------------------------------------------------------------------------------------------

_SENSORS = {"hr": ("Puls", "Schläge/min"), "heartrate": ("Puls", "Schläge/min"), "cad": ("Trittfrequenz", "/min"),
            "cadence": ("Trittfrequenz", "/min"), "power": ("Leistung", "W"), "watts": ("Leistung", "W"),
            "atemp": ("Temperatur", "°C"), "temp": ("Temperatur", "°C"), "wtemp": ("Wassertemperatur", "°C"),
            "depth": ("Tiefe", "m"), "speed": ("Geschwindigkeit", "m/s"), "course": ("Richtung", "°"),
            "hacc": ("Genauigkeit waagrecht", "m"), "vacc": ("Genauigkeit senkrecht", "m"),
            "sat": ("Satelliten", ""), "hdop": ("HDOP", ""), "vdop": ("VDOP", ""), "pdop": ("PDOP", "")}
_HEALTH = {"Puls"}


def _child(el, name: str):
    for c in el:
        if local(c.tag) == name:
            return c
    return None


def _ctext(el, name: str) -> str:
    c = _child(el, name)
    return (c.text or "").strip() if c is not None and c.text else ""


def _gpx_pt(el, geo: Geo) -> Pt | None:
    lat, lon = _float(attr(el, "lat")), _float(attr(el, "lon"))
    if not _valid(lat, lon):
        return None
    raw = _ctext(el, "time")
    p = Pt(lat, lon, _float(_ctext(el, "ele")) if _ctext(el, "ele") else None, _time(raw), raw)
    for c in el:
        name = local(c.tag).lower()
        if name in ("sat", "hdop", "vdop", "pdop") and (v := _float(c.text)) is not None:
            geo.sensors.setdefault(name, []).append(v)
        elif name == "extensions":
            for e in c.iter():
                if not isinstance(e.tag, str) or len(e):
                    continue
                tag = local(e.tag)
                geo.ext_tags[tag] += 1
                v = _float(e.text)
                key = tag.lower()
                if v is not None and key in _SENSORS:
                    geo.sensors.setdefault(key, []).append(v)
    return p


def parse_gpx(root, r: AnalyzerResult) -> Geo:
    geo = Geo("GPX")
    r.add(G, "Format", f"GPX {attr(root, 'version') or '?'}")
    creator = attr(root, "creator") or ""
    if creator:
        r.add(G, "Erstellt mit", creator, risk=RISK_INFO, cat=CAT_DEVICE if _device_like(creator) else CAT_SOFTWARE,
              note="Programm oder Gerät, das die Datei geschrieben hat")
    ns = sorted({v for v in root.nsmap.values() if v and "topografix.com/GPX/1" not in v})
    if ns:
        r.add(G_MORE, "Erweiterungen (Namensräume)", ", ".join(ns)[:1500],
              note="zeigen, welche Programme/Geräte Zusatzdaten eingetragen haben (z. B. Garmin)")
    meta = _child(root, "metadata")
    if meta is not None:
        _gpx_meta(meta, r)
    for el in root:
        tag = local(el.tag)
        if tag == "wpt":
            p = _gpx_pt(el, geo)
            if p:
                geo.places.append(Place(_ctext(el, "name") or "(ohne Namen)", p, _gpx_info(el)))
        elif tag in ("trk", "rte"):
            tr = Track("Track" if tag == "trk" else "Route", _ctext(el, "name"), info=_gpx_info(el))
            pts_tag = "trkpt" if tag == "trk" else "rtept"
            segs = 0
            for pe in el.iter():
                if local(pe.tag) == "trkseg":
                    segs += 1
                elif local(pe.tag) == pts_tag and (p := _gpx_pt(pe, geo)):
                    tr.points.append(p)
            if segs > 1:
                tr.info["Abschnitte"] = str(segs)
            geo.tracks.append(tr)
    # Kommentare im Kopf (manche Programme schreiben dort Version und Exportzeit hinein)
    _xml_comments(root, r)
    return geo


def _gpx_info(el) -> dict[str, str]:
    out = {}
    for name, label in (("type", "Art"), ("desc", "Beschreibung"), ("cmt", "Kommentar"), ("src", "Quelle (Gerät)"),
                        ("sym", "Symbol"), ("number", "Nummer")):
        v = _ctext(el, name)
        if v:
            out[label] = v
    for link in el:
        if local(link.tag) == "link" and attr(link, "href"):
            out["Link"] = attr(link, "href") or ""
    ext = _child(el, "extensions")
    if ext is not None:  # Garmin gpxx:WaypointExtension (Adresse, Telefon, Kategorien) u. Ä.
        cats: list[str] = []
        for e in ext.iter():
            if not isinstance(e.tag, str):
                continue
            n, text = local(e.tag).lower(), (e.text or "").strip()
            if n == "address":
                parts = [(c.text or "").strip() for c in e if isinstance(c.tag, str) and (c.text or "").strip()]
                if parts or text:
                    out["Adresse"] = ", ".join(parts) if parts else text
            elif n in ("phonenumber", "phone") and text:
                out["Telefon"] = text
            elif n == "category" and text:
                cats.append(text)
        if cats:
            out["Kategorie"] = ", ".join(cats)
    return out


def _gpx_meta(meta, r: AnalyzerResult) -> None:
    for c in meta:
        tag = local(c.tag)
        if tag == "name":
            _add_text(r, G, "Name", c.text or "")
        elif tag == "desc":
            _add_text(r, G, "Beschreibung", c.text or "")
        elif tag == "keywords":
            _add_text(r, G, "Schlagwörter", c.text or "")
        elif tag == "time":
            d = _time(c.text)
            r.add(G, "Erstellt am", _t(d) or (c.text or "").strip(), risk=RISK_INFO, cat=CAT_TIME,
                  note="Zeitpunkt des Exports bzw. der Aufzeichnung")
        elif tag == "author":
            name = _ctext(c, "name")
            if name:
                r.add(G, "Autor", name, risk=RISK_WARN, cat=CAT_PERSON)
            em = _child(c, "email")
            if em is not None and attr(em, "id"):
                r.add(G, "E-Mail des Autors", f"{attr(em, 'id')}@{attr(em, 'domain') or ''}", risk=RISK_WARN,
                      cat=CAT_PERSON)
            lk = _child(c, "link")
            if lk is not None and attr(lk, "href"):
                r.add(G, "Link des Autors", attr(lk, "href"), risk=RISK_WARN, cat=CAT_PERSON)
        elif tag == "copyright":
            who = attr(c, "author") or ""
            year, lic = _ctext(c, "year"), _ctext(c, "license")
            r.add(G, "Urheberrecht", ", ".join(x for x in (who, year, lic) if x), risk=RISK_WARN if who else "",
                  cat=CAT_PERSON if who else "")
        elif tag == "link" and attr(c, "href"):
            txt = _ctext(c, "text")
            r.add(G, "Link", attr(c, "href") + (f" ({txt})" if txt else ""), risk=RISK_INFO)
        elif tag == "bounds":
            pass  # wird aus den Punkten selbst berechnet
        elif tag == "extensions":
            for e in c.iter():
                if isinstance(e.tag, str) and not len(e) and (e.text or "").strip():
                    r.add(G_MORE, f"Metadaten-Erweiterung {local(e.tag)}", e.text.strip()[:500])


def _xml_comments(root, r: AnalyzerResult) -> None:
    n = 0
    for c in root.itersiblings(preceding=True):
        if not isinstance(c.tag, str) and c.text and c.text.strip():
            _add_text(r, G_MORE, "Kommentar im Kopf", c.text.strip()[:500])
            n += 1
            if n >= 3:
                break


# --- KML ----------------------------------------------------------------------------------------------------------

def _kml_coords(text: str) -> list[Pt]:
    out = []
    for tup in (text or "").split():
        parts = tup.split(",")
        if len(parts) >= 2:
            lon, lat = _float(parts[0]), _float(parts[1])
            if _valid(lat, lon):
                out.append(Pt(lat, lon, _float(parts[2]) if len(parts) > 2 else None))
    return out


def _kml_time(pm) -> tuple[dt.datetime | None, str]:
    for e in pm:
        tag = local(e.tag)
        if tag == "TimeStamp":
            w = _ctext(e, "when")
            return _time(w), w
        if tag == "TimeSpan":
            b, en = _ctext(e, "begin"), _ctext(e, "end")
            return _time(b), f"{b} bis {en}" if en else b
    return None, ""


def parse_kml(root, r: AnalyzerResult) -> Geo:
    geo = Geo("KML")
    nsmap = {v for v in root.nsmap.values() if v}
    r.add(G, "Format", "KML" + (" 2.2" if any("kml/2.2" in v for v in nsmap) else
                                " 2.1" if any("kml/2.1" in v for v in nsmap) else ""))
    doc = next((e for e in root.iter() if local(e.tag) in ("Document", "Folder")), None)
    if doc is not None:
        name = _ctext(doc, "name")
        if name:
            _add_text(r, G, "Name", name)
        desc = _child(doc, "description")
        if desc is not None:
            _add_text(r, G, "Beschreibung", text_of(desc))
        for c in doc:
            if local(c.tag) == "author":
                for a in c:
                    if (a.text or "").strip():
                        r.add(G, "Autor" if local(a.tag) == "name" else f"Autor ({local(a.tag)})", a.text.strip(),
                              risk=RISK_WARN, cat=CAT_PERSON)
            elif local(c.tag) == "link" and attr(c, "href"):
                r.add(G, "Link", attr(c, "href"), risk=RISK_INFO)
    hints: list[str] = []
    styles = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        tag = local(el.tag)
        if tag == "Placemark":
            _kml_placemark(el, geo, r)
        elif tag in ("LookAt", "Camera") and el.getparent() is not None and \
                el.getparent() is doc and \
                not any(x.name == "Gespeicherte Ansicht" for x in r.groups.get(G, [])):
            lat, lon = _float(_ctext(el, "latitude")), _float(_ctext(el, "longitude"))
            if _valid(lat, lon):
                r.add(G, "Gespeicherte Ansicht", f"{lat:.6f}, {lon:.6f}", risk=RISK_WARN, cat=CAT_PLACE,
                      note="Kartenausschnitt beim Speichern (Google Earth merkt sich die letzte Ansicht)")
        elif tag == "Style":
            styles += 1
            sid = attr(el, "id") or ""
            if re.match(r"icon-\d{3,4}-[0-9A-F]{6}", sid) and "Google My Maps" not in hints:
                hints.append("Google My Maps")
        elif tag == "href" and el.text:
            href = el.text.strip()
            if re.match(r"(?:[A-Za-z]:[\\/]|\\\\|file:|/Users/|/home/)", href):
                add_path(r, G_MORE, "Verweis auf lokale Datei", href)
            elif href.lower().startswith(("http:", "https:")) and \
                    local(el.getparent().tag) in ("Link", "Url"):
                r.add(G_MORE, "Netzwerk-Verweis", href[:500], risk=RISK_INFO,
                      note="wird beim Öffnen in Google Earth nachgeladen")
    if any("google.com/kml/ext" in v for v in nsmap):
        hints.append("Google Earth (gx-Erweiterung)")
    if doc is not None and re.match(r"(Location history|Standortverlauf)", _ctext(doc, "name") or "", re.I):
        hints.append("Google-Standortverlauf (Zeitachse)")
    if any(local(e.tag) == "Schema" for e in root.iter() if isinstance(e.tag, str)):
        hints.append("GDAL/QGIS o. Ä. (Schema-Definition)")
    if hints:
        r.add(G, "Erstellt mit (Vermutung)", ", ".join(dict.fromkeys(hints)), risk=RISK_INFO, cat=CAT_SOFTWARE)
    if styles:
        r.add(G_MORE, "Stile", fmt.num(styles))
    _xml_comments(root, r)
    return geo


def _kml_placemark(pm, geo: Geo, r: AnalyzerResult) -> None:
    name = _ctext(pm, "name")
    info: dict[str, str] = {}
    desc = _child(pm, "description")
    if desc is not None and text_of(desc):
        info["Beschreibung"] = text_of(desc, 600)
    for tag, label in (("address", "Adresse"), ("phoneNumber", "Telefon"), ("Snippet", "Kurztext")):
        v = _ctext(pm, tag)
        if v:
            info[label] = v
    ext = _child(pm, "ExtendedData")
    if ext is not None:
        for d in ext.iter():
            if local(d.tag) == "Data":
                v = _ctext(d, "value")
                if v:
                    info[attr(d, "name") or "Wert"] = v[:300]
            elif local(d.tag) == "SimpleData" and (d.text or "").strip():
                info[attr(d, "name") or "Wert"] = d.text.strip()[:300]
    when, raw = _kml_time(pm)
    lines: list[list[Pt]] = []
    point: Pt | None = None
    for g in pm.iter():
        tag = local(g.tag) if isinstance(g.tag, str) else ""
        if tag == "Point" and point is None:
            pts = _kml_coords(_ctext(g, "coordinates"))
            point = pts[0] if pts else None
        elif tag == "LineString" or (tag == "LinearRing" and
                                     local(g.getparent().tag) not in ("outerBoundaryIs", "innerBoundaryIs")):
            lines.append(_kml_coords(_ctext(g, "coordinates")))
        elif tag in ("outerBoundaryIs", "innerBoundaryIs"):
            for ring in g.iter():
                if local(ring.tag) == "coordinates":
                    pts = _kml_coords(ring.text or "")
                    geo.other_points += len(pts)
                    geo.bbox_pts += pts[:: max(1, len(pts) // 50)]
        elif tag == "Track":  # gx:Track: when-Liste + gx:coord „lon lat alt“
            whens = [c.text or "" for c in g if local(c.tag) == "when"]
            coords = [c.text or "" for c in g if local(c.tag) == "coord"]
            pts = []
            for i, c in enumerate(coords):
                parts = c.split()
                if len(parts) >= 2 and _valid(_float(parts[1]), _float(parts[0])):
                    w = whens[i].strip() if i < len(whens) else ""
                    pts.append(Pt(float(parts[1]), float(parts[0]), _float(parts[2]) if len(parts) > 2 else None,
                                  _time(w), w))
            lines.append(pts)
    if raw:
        info["Zeit"] = _t(when) or raw
    if lines:
        for pts in lines:
            if pts and when and all(p.time is None for p in pts):
                pts[0].time = when
            geo.tracks.append(Track("Linie" if not any(p.time for p in pts[1:]) else "Track", name, pts, dict(info)))
    elif point is not None:
        point.time, point.raw_time = when, raw
        geo.places.append(Place(name or "(ohne Namen)", point, info))


# --- GeoJSON ------------------------------------------------------------------------------------------------------

_NAME_KEYS = ("name", "Name", "title", "titel", "label", "NAME")
_TIME_KEYS = ("time", "timestamp", "date", "datetime", "created", "created_at", "start", "end", "begin")
_PERSON_KEYS = re.compile(r"^(?:user|username|author|creator|owner|email|e-mail|phone|telefon|tel|contact|"
                          r"device|device_?id|uid|user_?id|address|adresse)$", re.I)


def _geojson_points(coords, depth: int = 0) -> list[Pt]:
    if depth > 6 or not isinstance(coords, list):
        return []
    if len(coords) >= 2 and all(isinstance(c, (int, float)) for c in coords[:2]):
        lon, lat = float(coords[0]), float(coords[1])
        alt = float(coords[2]) if len(coords) > 2 and isinstance(coords[2], (int, float)) else None
        return [Pt(lat, lon, alt)] if _valid(lat, lon) else []
    out: list[Pt] = []
    for c in coords:
        out += _geojson_points(c, depth + 1)
    return out


def _geojson_lines(geom: dict) -> list[list[Pt]]:
    t = geom.get("type")
    c = geom.get("coordinates")
    if t == "LineString":
        return [_geojson_points(c)]
    if t == "MultiLineString" and isinstance(c, list):
        return [_geojson_points(x) for x in c]
    return []


def parse_geojson(data, r: AnalyzerResult, label: str = "") -> Geo:
    geo = Geo("GeoJSON")
    t = data.get("type") if isinstance(data, dict) else None
    if isinstance(data, dict) and t == "FeatureCollection":
        feats = [f for f in data.get("features") or [] if isinstance(f, dict)]
    elif isinstance(data, dict) and t == "Feature":
        feats = [data]
    elif isinstance(data, dict) and t:
        feats = [{"type": "Feature", "geometry": data, "properties": {}}]
    else:
        feats = []
    r.add(G, "Format", label or f"GeoJSON ({t or 'unbekannter Aufbau'})")
    types: Counter = Counter()
    keys: Counter = Counter()
    hints: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k in ("type", "features", "geometry", "properties", "bbox", "coordinates", "geometries"):
                continue
            if k == "crs":
                name = (v.get("properties") or {}).get("name") if isinstance(v, dict) else None
                r.add(G, "Bezugssystem (crs)", str(name or v)[:200])
                hints.append("GDAL/QGIS o. Ä. (crs-Angabe)")
            elif k == "generator":
                r.add(G, "Erstellt mit", str(v)[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
            elif k in ("_umap_options", "_storage"):
                hints.append("uMap")
            elif k == "name":
                _add_text(r, G, "Name", str(v))
            elif k in ("timestamp", "time", "created"):
                d = _time(str(v))
                r.add(G, "Zeitpunkt (Datei)", _t(d) or str(v)[:100], risk=RISK_INFO, cat=CAT_TIME)
            elif k in ("copyright", "attribution", "license"):
                r.add(G, k.capitalize(), str(v)[:300])
            else:
                r.add(G_MORE, f"Zusatzangabe „{k}“", json.dumps(v, ensure_ascii=False)[:300])
    simplestyle = False
    for i, feat in enumerate(feats):
        geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
        props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        gt = str(geom.get("type") or "ohne Geometrie")
        types[gt] += 1
        if i >= MAX_FEATURES:
            continue  # nur noch zählen
        keys.update(props.keys())
        simplestyle = simplestyle or any(k in props for k in ("marker-color", "stroke", "fill"))
        name = next((str(props[k]) for k in _NAME_KEYS if props.get(k) not in (None, "")), "")
        when_raw = next((str(props[k]) for k in _TIME_KEYS if props.get(k) not in (None, "")), "")
        when = _time(when_raw)
        info = {}
        if when_raw:
            info["Zeit"] = _t(when) or when_raw
        for k, v in props.items():
            if isinstance(v, (str, int, float)) and str(v).strip() and _PERSON_KEYS.match(k):
                info[k] = str(v)[:200]
            if isinstance(v, str) and len(info) < 12 and (EMAIL_RE.search(v) or find_paths(v, 1)) and k not in info:
                info[k] = v[:300]
        if gt in ("Point", "MultiPoint"):
            pts = _geojson_points(geom.get("coordinates"))
            for p in pts[:1]:
                p.time, p.raw_time = when, when_raw
                geo.places.append(Place(name or f"Objekt {i + 1}", p, info))
            geo.other_points += max(0, len(pts) - 1)
        elif gt in ("LineString", "MultiLineString"):
            cp = props.get("coordinateProperties")
            times = props.get("coordTimes") or (cp.get("times") if isinstance(cp, dict) else None)
            for j, pts in enumerate(_geojson_lines(geom)):
                tl = times[j] if isinstance(times, list) and times and isinstance(times[0], list) else times
                if isinstance(tl, list):
                    for p, tv in zip(pts, tl):
                        p.raw_time = str(tv)
                        p.time = _time(str(tv))
                elif pts and when:
                    pts[0].time, pts[0].raw_time = when, when_raw
                geo.tracks.append(Track("Linie" if not any(p.time for p in pts[1:]) else "Track", name, pts, info))
        else:
            pts = _geojson_points(geom.get("coordinates")) if geom.get("type") != "GeometryCollection" else \
                [p for g in geom.get("geometries") or [] if isinstance(g, dict)
                 for p in _geojson_points(g.get("coordinates"))]
            geo.other_points += len(pts)
            geo.bbox_pts += pts[:: max(1, len(pts) // 50)]
    if feats:
        r.add(G, "Objekte", ", ".join(f"{fmt.num(n)} × {k}" for k, n in types.most_common()))
    if len(feats) > MAX_FEATURES:
        r.add(G, "Hinweis", f"nur die ersten {fmt.num(MAX_FEATURES)} Objekte im Einzelnen ausgewertet; Punkte, Gebiet "
                            "und Zeitraum beziehen sich auf diese")
    if keys:
        r.add(G_MORE, "Eigenschaften (Schlüssel)", ", ".join(f"{k} ({n})" if n > 1 else k
                                                            for k, n in keys.most_common(40))[:1500],
              note="Namen der Felder an den Objekten, mit Anzahl")
        if {"@id", "osm_id"} & set(keys):
            hints.append("OpenStreetMap-Abfrage (Overpass o. Ä.)")
        if "coordTimes" in keys:
            hints.append("Umwandlung aus GPX/KML (togeojson)")
    if simplestyle:
        hints.append("geojson.io/Mapbox (simplestyle)")
    if hints:
        r.add(G, "Erstellt mit (Vermutung)", ", ".join(dict.fromkeys(hints)), risk=RISK_INFO, cat=CAT_SOFTWARE)
    return geo


def _json_lines(text: str) -> dict | None:
    """GeoJSON-Zeilen (.geojsonl, ndjson) und Textfolgen nach RFC 8142 (Trennzeichen 0x1E) als FeatureCollection."""
    feats = []
    for line in text.replace("\x1e", "\n").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return None
        if isinstance(obj, dict) and obj.get("type") == "Feature":
            feats.append(obj)
        elif isinstance(obj, dict) and obj.get("type"):
            feats.append({"type": "Feature", "geometry": obj, "properties": {}})
    return {"type": "FeatureCollection", "features": feats} if feats else None


def parse_topojson(data: dict, r: AnalyzerResult) -> Geo:
    """TopoJSON: Linien und Flächen teilen sich „Bögen“ (arcs), oft gerundet (transform). Punkte und Bögen werden
    entschlüsselt; Flächen und Linien zählen nur für Gebiet und Punktzahl."""
    geo = Geo("TopoJSON")
    r.add(G, "Format", "TopoJSON")
    tf = data.get("transform") if isinstance(data.get("transform"), dict) else None
    try:
        (sx, sy), (tx, ty) = tf["scale"], tf["translate"]
    except (TypeError, KeyError, ValueError):
        tf = None

    def pos(x, y) -> Pt | None:
        lon, lat = (x * sx + tx, y * sy + ty) if tf else (x, y)
        return Pt(float(lat), float(lon)) if _valid(lat, lon) else None
    types: Counter = Counter()
    objs = data.get("objects") if isinstance(data.get("objects"), dict) else {}
    for oname, obj in list(objs.items())[:200]:
        geoms = obj.get("geometries") if isinstance(obj, dict) and obj.get("type") == "GeometryCollection" else [obj]
        for gm in geoms or []:
            if not isinstance(gm, dict):
                continue
            types[str(gm.get("type"))] += 1
            if gm.get("type") in ("Point", "MultiPoint") and isinstance(gm.get("coordinates"), list):
                c = gm["coordinates"]
                first = c if gm["type"] == "Point" else (c[0] if c else None)
                props = gm.get("properties") if isinstance(gm.get("properties"), dict) else {}
                name = next((str(props[k]) for k in _NAME_KEYS if props.get(k) not in (None, "")), "")
                try:
                    p = pos(*first[:2])
                except (TypeError, ValueError):
                    p = None
                if p and len(geo.places) < MAX_FEATURES:
                    geo.places.append(Place(name or f"{oname}: Punkt", p, {}))
    arcs = data.get("arcs") if isinstance(data.get("arcs"), list) else []
    for arc in arcs[:MAX_FEATURES]:
        x = y = 0
        pts = []
        for q in arc if isinstance(arc, list) else []:
            try:
                x, y = (x + q[0], y + q[1]) if tf else (q[0], q[1])  # mit transform: Abstände zum Vorgänger
            except (TypeError, IndexError):
                break
            if (p := pos(x, y)):
                pts.append(p)
        geo.other_points += len(pts)
        geo.bbox_pts += pts[:: max(1, len(pts) // 20)]
    if objs:
        r.add(G, "Ebenen (objects)", ", ".join(list(objs)[:30])[:500])
    if types:
        r.add(G, "Objekte", ", ".join(f"{fmt.num(n)} × {k}" for k, n in types.most_common()))
    r.add(G, "Bögen (arcs)", fmt.num(len(arcs)) + (", gerundet (transform)" if tf else ""))
    return geo


def parse_umap(data: dict, r: AnalyzerResult) -> Geo:
    """uMap-Karte (Export von umap.openstreetmap.fr): Kartenname, Adresse, Startansicht und Ebenen mit Objekten."""
    props = data.get("properties") if isinstance(data.get("properties"), dict) else {}
    feats: list = []
    names = []
    for layer in data.get("layers") or []:
        if isinstance(layer, dict):
            feats += [f for f in layer.get("features") or [] if isinstance(f, dict)]
            lo = layer.get("_umap_options")
            if isinstance(lo, dict) and lo.get("name"):
                names.append(str(lo["name"]))
    geo = parse_geojson({"type": "FeatureCollection", "features": feats}, r, "uMap-Karte")
    r.add(G, "Erstellt mit", "uMap", risk=RISK_INFO, cat=CAT_SOFTWARE)
    if props.get("name"):
        _add_text(r, G, "Name", str(props["name"]))
    if props.get("description"):
        _add_text(r, G, "Beschreibung", str(props["description"]))
    if data.get("uri"):
        r.add(G, "Adresse der Karte", str(data["uri"])[:300], risk=RISK_INFO, cat=CAT_LINK_ID,
              note="Online-Karte, aus der exportiert wurde")
    if names:
        r.add(G, "Ebenen", ", ".join(names)[:500])
    center = data.get("geometry")
    if isinstance(center, dict) and center.get("type") == "Point":
        pts = _geojson_points(center.get("coordinates"))
        if pts:
            geo.places.insert(0, Place("Startansicht der Karte (Mitte)", pts[0], {}))
    return geo


# --- Ausgabe ------------------------------------------------------------------------------------------------------

def _sensor_text(key: str, vals: list[float]) -> tuple[str, str]:
    label, unit = _SENSORS.get(key, (key, ""))
    u = f" {unit}" if unit and not unit.startswith("/") else unit
    lo, hi, avg = min(vals), max(vals), sum(vals) / len(vals)
    if key in ("speed",):
        return label, f"Ø {fmt.num(avg * 3.6, 1)} km/h, höchstens {fmt.num(hi * 3.6, 1)} km/h"
    if lo == hi:
        return label, f"{fmt.num(lo, 1, strip=True)}{u}"
    return label, f"{fmt.num(lo, 1, strip=True)} bis {fmt.num(hi, 1, strip=True)}{u} (Ø {fmt.num(avg, 1)}{u})"


def emit(geo: Geo, r: AnalyzerResult) -> None:
    all_pts = [p for t in geo.tracks for p in t.points] + [pl.pt for pl in geo.places]
    total = len(all_pts) + geo.other_points
    box = all_pts + geo.bbox_pts
    if not total:
        r.add(G, "Punkte", "keine Koordinaten gefunden")
        return
    n_tr = sum(1 for t in geo.tracks if t.points)
    areas_only = not all_pts
    r.add(G, "Punkte gesamt", fmt.num(total) + (f" in {fmt.num(n_tr)} " + ("Strecke" if n_tr == 1 else "Strecken")
                                               if n_tr else "") +
          (f", {fmt.num(len(geo.places))} Orte" if geo.places else "") + (" (nur Flächen)" if areas_only else ""),
          risk=RISK_INFO if areas_only else RISK_WARN, cat="" if areas_only else CAT_PLACE,
          note="nur Flächen wie Länder- oder Gebietsgrenzen, keine einzelnen Orte" if areas_only else "")
    lats, lons = [p.lat for p in box], [p.lon for p in box]
    if len(box) > 1:
        r.add(G, "Gebiet", f"{min(lats):.5f}, {min(lons):.5f} bis {max(lats):.5f}, {max(lons):.5f}",
              risk=RISK_INFO if areas_only else RISK_WARN, cat="" if areas_only else CAT_PLACE)
    first = next((t.points[0] for t in geo.tracks if t.points), None) or (geo.places[0].pt if geo.places else None)
    if first:
        r.add(G, "Erster Punkt", _coord(first), risk=RISK_WARN, cat=CAT_PLACE)
    times = sorted((p.time for p in all_pts if p.time), key=_sort_key)
    if times:
        r.add(G, "Zeitraum", f"{_t(times[0])} bis {_t(times[-1])}" if times[0] != times[-1] else _t(times[0]),
              risk=RISK_INFO, cat=CAT_TIME)
        offsets = Counter(p.time.utcoffset() for p in all_pts if p.time and p.time.tzinfo)
        local_offs = [o for o in offsets if o and o.total_seconds() != 0]
        if local_offs:
            def _o(o: dt.timedelta) -> str:
                m = int(o.total_seconds() // 60)
                return f"UTC{'+' if m >= 0 else '-'}{abs(m) // 60:02d}:{abs(m) % 60:02d}"
            r.add(G, "Zeitzone", ", ".join(_o(o) for o in local_offs[:3]), risk=RISK_INFO, cat=CAT_TIME,
                  note="Ortszeit des Geräts; verrät grob die Gegend bzw. das Land")
        if len(times) >= 2 and len({t.date() for t in times}) >= 3:
            r.add(G, "Tage mit Daten", fmt.num(len({t.date() for t in times})), risk=RISK_INFO, cat=CAT_TIME,
                  note="Aufzeichnungen an verschiedenen Tagen zeigen Gewohnheiten")
    total_dist = 0.0
    ends: list[tuple[str, Pt]] = []
    for i, tr in enumerate(geo.tracks[:MAX_TRACKS], 1):
        pts = tr.points
        label = f"{tr.kind} {i}"
        if not pts:
            r.add(G_TRACK, label, (f"„{tr.name}“, " if tr.name else "") + "ohne Punkte")
            continue
        d, jumps = _dist(pts)
        total_dist += d
        parts = [f"„{tr.name}“" if tr.name else "", f"{fmt.num(len(pts))} Punkte", _km(d)]
        if tr.info.get("Art"):
            parts.append(tr.info["Art"])
        r.add(G_TRACK, label, ", ".join(x for x in parts if x), risk=RISK_WARN, cat=CAT_PLACE)
        tts = [p.time for p in pts if p.time]
        if tts:
            a, b = min(tts, key=_sort_key), max(tts, key=_sort_key)
            dur = (_sort_key(b) - _sort_key(a)).total_seconds()
            r.add(G_TRACK, f"{label}: Zeit", f"{_t(a)} bis {_t(b)}" + (f" ({fmt.duration(dur)})" if dur > 0 else ""),
                  risk=RISK_INFO, cat=CAT_TIME)
            moving, pauses, pause_s = _moving(pts)
            if pauses and moving > 60 and d > 100:
                r.add(G_TRACK, f"{label}: Tempo", f"Ø {fmt.num(d / moving * 3.6, 1)} km/h in Bewegung")
                r.add(G_TRACK, f"{label}: Pausen", f"{pauses} ({fmt.duration(pause_s)})",
                      note="Abschnitte ohne Punkte über 10 Minuten bzw. Sprünge über 5 km")
            elif dur > 60 and d > 100:
                r.add(G_TRACK, f"{label}: Tempo", f"Ø {fmt.num(d / dur * 3.6, 1)} km/h")
        r.add(G_TRACK, f"{label}: Start", _coord(pts[0]), risk=RISK_WARN, cat=CAT_PLACE)
        if len(pts) > 1:
            r.add(G_TRACK, f"{label}: Ende", _coord(pts[-1]), risk=RISK_WARN, cat=CAT_PLACE)
            gap = haversine((pts[0].lat, pts[0].lon), (pts[-1].lat, pts[-1].lon))
            if gap < HOME_RADIUS and d > 1000 and tr.kind != "Linie":
                r.add(G_TRACK, f"{label}: Rundweg", f"Start und Ende liegen nur {fmt.num(gap)} m auseinander",
                      risk=RISK_WARN, cat=CAT_PLACE, note="solche Runden beginnen oft an der Wohnung")
        alts = [p.alt for p in pts if p.alt is not None]
        if alts:
            r.add(G_TRACK, f"{label}: Höhe", f"{fmt.num(min(alts))} bis {fmt.num(max(alts))} m")
        if jumps:
            r.add(G_TRACK, f"{label}: Lücken", f"{jumps} Sprünge über 5 km (nicht mitgezählt)")
        for k, v in tr.info.items():
            if k == "Art":
                continue
            if k == "Quelle (Gerät)":
                r.add(G_TRACK, f"{label}: {k}", v, risk=RISK_INFO, cat=CAT_DEVICE)
            elif k in ("Beschreibung", "Kommentar", "Adresse", "Telefon") or _PERSON_KEYS.match(k):
                _add_text(r, G_TRACK, f"{label}: {k}", v)
            else:
                r.add(G_TRACK, f"{label}: {k}", v[:300])
        if tr.kind != "Linie":
            ends += [(label + " (Start)", pts[0]), (label + " (Ende)", pts[-1])]
    if len(geo.tracks) > MAX_TRACKS:
        rest = geo.tracks[MAX_TRACKS:]
        rest_d = sum(_dist(t.points)[0] for t in rest)
        total_dist += rest_d
        r.add(G_TRACK, "Weitere Strecken", f"{fmt.num(len(rest))} ({_km(rest_d)}) nicht einzeln aufgeführt")
    if total_dist:
        r.add(G, "Strecke gesamt", _km(total_dist))
    _frequent_spot(ends, r)
    for i, pl in enumerate(geo.places[:MAX_PLACES], 1):
        val = _coord(pl.pt) + (f", {fmt.num(pl.pt.alt)} m" if pl.pt.alt is not None else "")
        if pl.pt.time or pl.pt.raw_time:
            val += f" ({_t(pl.pt.time) or pl.pt.raw_time})"
        r.add(G_PLACE, pl.name[:200], val, risk=RISK_WARN, cat=CAT_PLACE)
        for k, v in pl.info.items():
            if k == "Zeit":
                continue
            if k in ("Beschreibung", "Kommentar", "Adresse", "Telefon") or _PERSON_KEYS.match(k):
                _add_text(r, G_PLACE, f"{pl.name[:60]}: {k}", v)
            elif k != "Symbol":
                r.add(G_PLACE, f"{pl.name[:60]}: {k}", v[:300])
    if len(geo.places) > MAX_PLACES:
        r.add(G_PLACE, "Weitere Orte", f"{fmt.num(len(geo.places) - MAX_PLACES)} nicht einzeln aufgeführt")
    for key in sorted(geo.sensors, key=lambda k: list(_SENSORS).index(k) if k in _SENSORS else 99):
        vals = geo.sensors[key]
        label, text = _sensor_text(key, vals)
        health = label in _HEALTH
        r.add(G_SENS, label, f"{text}, {fmt.num(len(vals))} Werte", risk=RISK_WARN if health else "",
              note="Gesundheitsdaten (Brustgurt/Uhr)" if health else "")
        if health:
            r.warnings.append("Gesundheitsdaten (Puls) in den GPS-Daten")
    others = [f"{k} ({fmt.num(n)})" for k, n in geo.ext_tags.most_common(30) if k.lower() not in _SENSORS]
    if others:
        r.add(G_SENS, "Weitere Zusatzwerte", ", ".join(others)[:1000], note="Erweiterungen an den Punkten")
    if not areas_only:
        r.warnings.append("Standortangaben (GPS/Ort) vorhanden")
        r.warnings.append(f"GPS-Daten: {fmt.num(total)} Punkte" +
                          (f", {_km(total_dist)} Strecke" if total_dist else ""))


def _frequent_spot(ends: list[tuple[str, Pt]], r: AnalyzerResult) -> None:
    """Ein Ort, an dem mehrere Strecken beginnen oder enden: oft Wohnung oder Arbeitsstelle."""
    if len(ends) < 4:
        return
    best: list[tuple[str, Pt]] = []
    for _, p in ends:
        near = [(n, q) for n, q in ends if haversine((p.lat, p.lon), (q.lat, q.lon)) < HOME_RADIUS]
        tracks = {n.split(" (")[0] for n, _ in near}
        if len(tracks) >= 2 and len(near) > len(best):
            best = near
    if best:
        tracks = sorted({n.split(" (")[0] for n, _ in best})
        r.add(G, "Häufiger Start-/Endpunkt", f"{_coord(best[0][1])} ({len(tracks)} Strecken: {', '.join(tracks[:5])})",
              risk=RISK_WARN, cat=CAT_PLACE, note="oft die Wohnung oder Arbeitsstelle")
        r.warnings.append("Mehrere Strecken beginnen oder enden am selben Ort (oft Wohnung/Arbeit)")


class GeoDetails:
    name = "Geodaten"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("gpx", "kml", "geojson") and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        if f.size > MAX_GEO:
            head = bytes(f.data[:65536]).decode("utf-8", "replace")
            r.add(G, "Format", {"geojson": "GeoJSON"}.get(f.kind.kind, f.kind.kind.upper()))
            if (m := re.search(r'<gpx[^>]*\screator="([^"]{1,200})"', head)):
                r.add(G, "Erstellt mit", m.group(1), risk=RISK_INFO,
                      cat=CAT_DEVICE if _device_like(m.group(1)) else CAT_SOFTWARE)
            r.add(G, "Hinweis", f"Datei sehr groß ({fmt.size(f.size, exact=False)}): Punkte und Strecken nicht "
                                f"ausgewertet (Grenze {fmt.size(MAX_GEO, exact=False)})")
            r.warnings.append("Geodaten wegen der Größe nicht ausgewertet (enthält vermutlich Standortangaben)")
            return r
        raw = bytes(f.data)
        if f.kind.kind == "geojson":
            text = raw.decode("utf-8-sig", "replace")
            label = ""
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError) as e:
                data = _json_lines(text)
                if data is None:
                    r.add(G, "Format", "GeoJSON")
                    r.add(G, "Fehler", f"kein gültiges JSON, beschädigt oder abgeschnitten? ({str(e)[:120]})")
                    return r
                label = "GeoJSON-Zeilen (ein Objekt je Zeile)"
            if isinstance(data, dict) and data.get("type") == "Topology":
                geo = parse_topojson(data, r)
            elif isinstance(data, dict) and data.get("type") == "umap":
                geo = parse_umap(data, r)
            else:
                geo = parse_geojson(data, r, label)
        else:
            root = parse_xml(raw)
            if root is None:
                r.add(G, "Format", f.kind.kind.upper())
                r.add(G, "Fehler", "XML nicht lesbar")
                return r
            geo = parse_gpx(root, r) if local(root.tag) == "gpx" else parse_kml(root, r)
        emit(geo, r)
        for u in sorted({m.split("/")[2].lower() for m in URL_RE.findall(raw[:4 << 20].decode("utf-8", "replace"))
                         if m.count("/") >= 2})[:20]:
            if u not in ("www.topografix.com", "www.opengis.net", "www.w3.org", "www.garmin.com",
                         "www8.garmin.com", "www.google.com", "earth.google.com", "schemas.microsoft.com"):
                r.add(G_MORE, "Internetadresse (Domain)", u, risk=RISK_INFO)
        return r
