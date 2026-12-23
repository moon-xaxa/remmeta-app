"""V6h: GPX, KML/KMZ, GeoJSON und Torrent. Nur ausgedachte Testdaten (Canary-Werte, Orte auf offenem Meer)."""

from __future__ import annotations

import hashlib
import json
import zipfile

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special.torrent import parse_torrent
from remmeta.inspect.summary import summarize

G = "Geodaten"
G_TRACK = "Geodaten: Strecken"
G_PLACE = "Geodaten: Orte"
G_SENS = "Geodaten: Messwerte"
G_T = "Torrent"


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def _trk(name: str, lat0: float, start_min: int) -> str:
    pts = []
    for i in range(30):  # Runde: hin und wieder zurück zum Start
        d = (i if i < 15 else 29 - i) * 0.001
        pts.append(f'<trkpt lat="{lat0 + d:.6f}" lon="{-30.0 + d:.6f}"><ele>{10 + i}</ele>'
                   f'<time>2024-05-06T07:{start_min + i:02d}:00+02:00</time><extensions><gpxtpx:TrackPointExtension>'
                   f'<gpxtpx:hr>{120 + i}</gpxtpx:hr><gpxtpx:cad>80</gpxtpx:cad></gpxtpx:TrackPointExtension>'
                   f'</extensions></trkpt>')
    return f"<trk><name>{name}</name><type>running</type><src>Garmin Forerunner 999</src><trkseg>" \
           f"{''.join(pts)}</trkseg></trk>"


def test_gpx(tmp_path):
    p = tmp_path / "lauf.gpx"
    p.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!-- exportiert von RMCANARY_APP -->\n'
                 '<gpx version="1.1" creator="Garmin Connect" xmlns="http://www.topografix.com/GPX/1/1" '
                 'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
                 '<metadata><name>RMCANARY Morgenrunde</name><author><name>RMCANARY_AUTHOR</name>'
                 '<email id="rmcanary" domain="example.org"/></author><time>2024-05-06T08:00:00Z</time></metadata>'
                 '<wpt lat="40.5" lon="-30.5"><name>RMCANARY Treffpunkt</name><desc>bei C:\\Users\\RMCANARY_USER'
                 '\\notiz.txt</desc></wpt>' + _trk("Runde 1", 40.0, 0) + _trk("Runde 2", 40.0, 30) + '</gpx>',
                 encoding="utf-8")
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "gpx"
    assert _vals(r, G, "Format") == ["GPX 1.1"]
    assert _vals(r, G, "Erstellt mit") == ["Garmin Connect"]
    assert _vals(r, G, "Autor") == ["RMCANARY_AUTHOR"]
    assert _vals(r, G, "E-Mail des Autors") == ["rmcanary@example.org"]
    assert _vals(r, G, "Punkte gesamt") == ["61 in 2 Strecken, 1 Orte"]
    assert _vals(r, G, "Zeitzone") == ["UTC+02:00"]
    assert _vals(r, G_TRACK, "Track 1: Quelle (Gerät)") == ["Garmin Forerunner 999"]
    assert _vals(r, G_TRACK, "Track 1: Zeit") == ["2024-05-06 05:00:00 UTC bis 2024-05-06 05:29:00 UTC (29:00 min)"]
    assert _vals(r, G_TRACK, "Track 1: Start") == ["40.000000, -30.000000"]
    assert r.field(G, "Häufiger Start-/Endpunkt").risk == RISK_WARN
    assert _vals(r, G_PLACE, "RMCANARY Treffpunkt") == ["40.500000, -30.500000"]
    assert "RMCANARY_USER" in _vals(r, G_PLACE, "Benutzername aus Pfad")
    assert r.field(G_SENS, "Puls").risk == RISK_WARN
    assert any("RMCANARY_APP" in v for v in _vals(r, "Geodaten: weitere Angaben", "Kommentar im Kopf"))
    s = summarize(r)
    fact = next(f for f in s.facts if f.label == "GPS-Daten")
    assert fact.link and "km" in fact.value


def test_kml_and_kmz(tmp_path):
    kml = ('<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2" '
           'xmlns:gx="http://www.google.com/kml/ext/2.2"><Document><name>RMCANARY Karte</name>'
           '<LookAt><longitude>-31.25</longitude><latitude>41.5</latitude><range>500</range></LookAt>'
           '<Style id="icon-1899-0288D1"><IconStyle><Icon><href>C:\\Users\\RMCANARY_USER\\pin.png</href></Icon>'
           '</IconStyle></Style>'
           '<Placemark><name>RMCANARY Ort</name><address>RMCANARY Straße 1</address>'
           '<ExtendedData><Data name="Kategorie"><value>Zuhause</value></Data></ExtendedData>'
           '<Point><coordinates>-31.0,41.0,5</coordinates></Point></Placemark>'
           '<Placemark><name>Fahrt</name><gx:Track><when>2024-05-06T07:00:00Z</when><when>2024-05-06T07:10:00Z'
           '</when><gx:coord>-31.0 41.0 5</gx:coord><gx:coord>-31.1 41.05 7</gx:coord></gx:Track></Placemark>'
           '</Document></kml>')
    p = tmp_path / "karte.kml"
    p.write_text(kml, encoding="utf-8")
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "kml"
    assert _vals(r, G, "Gespeicherte Ansicht") == ["41.500000, -31.250000"]
    assert "Google My Maps" in _vals(r, G, "Erstellt mit (Vermutung)")[0]
    assert _vals(r, G_PLACE, "RMCANARY Ort") == ["41.000000, -31.000000, 5 m"]
    assert _vals(r, G_PLACE, "RMCANARY Ort: Adresse") == ["RMCANARY Straße 1"]
    assert _vals(r, G_PLACE, "RMCANARY Ort: Kategorie") == ["Zuhause"]
    assert _vals(r, G_TRACK, "Track 1")[0].startswith("„Fahrt“, 2 Punkte")
    assert "RMCANARY_USER" in _vals(r, "Geodaten: weitere Angaben", "Benutzername aus Pfad")
    z = tmp_path / "karte.kmz"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("doc.kml", kml)
    rz = inspect_path(z, Options(engines=False))
    assert rz.kind == "kmz"
    child = next(c for c in rz.children if c.name.endswith("doc.kml"))
    assert child.kind == "kml" and _vals(child, G_PLACE, "RMCANARY Ort")


def test_geojson(tmp_path):
    data = {"type": "FeatureCollection", "name": "RMCANARY Ebene",
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
            "features": [
                {"type": "Feature", "properties": {"name": "Weg", "coordTimes": ["2024-05-06T07:00:00Z",
                                                                                 "2024-05-06T07:30:00Z"]},
                 "geometry": {"type": "LineString", "coordinates": [[-30.0, 40.0, 3], [-30.01, 40.01, 4]]}},
                {"type": "Feature", "properties": {"name": "Punkt", "user": "RMCANARY_USER"},
                 "geometry": {"type": "Point", "coordinates": [-30.2, 40.2]}},
                {"type": "Feature", "properties": {},
                 "geometry": {"type": "Polygon", "coordinates": [[[-30, 40], [-30.1, 40], [-30.1, 40.1], [-30, 40]]]}}]}
    p = tmp_path / "ebene.json"  # Endung .json: erkannt am Inhalt
    p.write_text(json.dumps(data), encoding="utf-8")
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "geojson"
    assert _vals(r, G, "Objekte") == ["1 × LineString, 1 × Point, 1 × Polygon"]
    assert "GDAL/QGIS" in _vals(r, G, "Erstellt mit (Vermutung)")[0]
    assert _vals(r, G_TRACK, "Track 1: Zeit")[0].endswith("(30:00 min)")
    assert _vals(r, G_PLACE, "Punkt: user") == ["RMCANARY_USER"]
    assert _vals(r, G, "Punkte gesamt") == ["7 in 1 Strecke, 1 Orte"]


def _b(v) -> bytes:
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode()
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(_b(x) for x in v) + b"e"
    return b"d" + b"".join(_b(k) + _b(v[k]) for k in sorted(v)) + b"e"


def test_torrent(tmp_path):
    info = {"name": "RMCANARY Urlaub", "piece length": 262144, "pieces": b"\x01" * 40, "private": 1, "source": "RMC",
            "files": [{"length": 300000, "path": ["fotos", "bild1.jpg"]},
                      {"length": 1000, "path": ["fotos", "Thumbs.db"]},
                      {"length": 12, "path": [".pad", "12"], "attr": "p"}]}
    top = {"announce": "https://tracker.example.org/announce.php?passkey=0123456789abcdef0123456789abcdef",
           "comment": "für rmcanary@example.org", "created by": "qBittorrent v9.9.9", "creation date": 1714979289,
           "info": info, "nodes": [["192.168.1.23", 6881], ["router.bittorrent.com", 6881]]}
    raw = _b(top)
    p = tmp_path / "urlaub.torrent"
    p.write_bytes(raw)
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "torrent"
    assert _vals(r, G_T, "Erstellt mit") == ["qBittorrent v9.9.9"]
    assert _vals(r, G_T, "Erstellt am") == ["2024-05-06 07:08:09 UTC"]
    tracker = r.field(G_T, "Tracker")
    assert "0123…" in tracker.value and "0123456789abcdef0123" not in tracker.value and tracker.risk == RISK_WARN
    _, span, _ = parse_torrent(raw)
    assert _vals(r, G_T, "Info-Hash (v1)") == [hashlib.sha1(raw[span[0]:span[1]]).hexdigest()]
    assert hashlib.sha1(_b(info)).hexdigest() == _vals(r, G_T, "Info-Hash (v1)")[0]
    assert _vals(r, G_T, "Inhalt") == ["2 Dateien, 293,9 KB (301.000 B) (+ 1 Füllblöcke)"]
    assert _vals(r, G_T, "Systemspuren in der Dateiliste") == ["Windows (1)"]
    assert _vals(r, G_T, "E-Mail-Adresse (Kommentar)") == ["rmcanary@example.org"]
    nodes = r.groups["Torrent: weitere Angaben"]
    assert any(f.value == "192.168.1.23:6881" and f.risk == RISK_WARN for f in nodes)
    assert any("Passkey" in w for w in r.warnings)
    assert "0123456789abcdef0123" not in json.dumps(r.to_dict(), ensure_ascii=False, default=str)
    broken = tmp_path / "kaputt.torrent"
    broken.write_bytes(raw[:50])
    rb = inspect_path(broken, Options(engines=False))  # darf nicht abstürzen
    assert _vals(rb, G_T, "Fehler")
