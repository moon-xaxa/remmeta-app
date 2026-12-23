"""Standort im Detail (Bilder, Videos): Koordinaten als Dezimalgrad, Höhe, Blick- und Bewegungsrichtung,
Geschwindigkeit, Genauigkeit, GPS-Zeit. Die Karte öffnet nur der Nutzer selbst (Zusammenfassung)."""

from __future__ import annotations

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_PLACE
from .. import fmt
from . import as_float

GROUP = "Standort (GPS)"
_COMPASS = ["Nord", "Nordnordost", "Nordost", "Ostnordost", "Ost", "Ostsüdost", "Südost", "Südsüdost", "Süd",
            "Südsüdwest", "Südwest", "Westsüdwest", "West", "Westnordwest", "Nordwest", "Nordnordwest"]


def compass(deg: float) -> str:
    return _COMPASS[int((deg % 360) / 22.5 + 0.5) % 16]


def _num(v: float, digits: int = 1) -> str:
    return fmt.num(v, digits)


def _has_gps(exif: dict | None) -> bool:
    return any(("GPS" in k or "Location" in k or "ISO6709" in k) for k in (exif or {}))


class GpsDetails:
    name = "Standort"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return ctx.exiftool is not None and ctx.options.engines and _has_gps(f.exif)

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        # zweiter Lesevorgang mit Zahlenwerten (-n), nur GPS-Felder: genauer als die formatierten Texte
        meta = ctx.exiftool.read(f.path, args=("-j", "-G1", "-n", "-GPS*", "-LocationAccuracyHorizontal",
                                               "-Location*"))
        v: dict[str, object] = {}
        for k, val in meta.items():
            tag = k.partition(":")[2].split(" (")[0]
            if tag and tag not in v and val not in ("", None):
                v[tag] = val
        lat, lon = as_float(v.get("GPSLatitude")), as_float(v.get("GPSLongitude"))
        if (lat is None or lon is None) and isinstance(v.get("GPSCoordinates"), str):
            parts = str(v["GPSCoordinates"]).replace(",", " ").split()
            if len(parts) >= 2:
                lat, lon = as_float(parts[0]), as_float(parts[1])
                if len(parts) >= 3 and "GPSAltitude" not in v:
                    v["GPSAltitude"] = parts[2]
        if lat is not None and lon is not None:
            if str(v.get("GPSLatitudeRef", "N")).upper().startswith("S") and lat > 0:
                lat = -lat
            if str(v.get("GPSLongitudeRef", "E")).upper().startswith("W") and lon > 0:
                lon = -lon
            no_fix = str(v.get("GPSMeasureMode", "")) in ("0", "1") or (as_float(v.get("GPSHPositioningError")) or 0) >= 99
            if abs(lat) < 1e-9 and abs(lon) < 1e-9:
                r.add(GROUP, "Koordinaten", "0, 0 (Platzhalter ohne echten Standort)")
            elif no_fix:
                r.add(GROUP, "Koordinaten", f"{lat:.6f}, {lon:.6f} (ungültig: Gerät hatte keinen Satellitenempfang)",
                      note="verrät keinen Ort")
                return r
            else:
                r.add(GROUP, "Koordinaten", f"{lat:.6f}, {lon:.6f}", risk=RISK_WARN, cat=CAT_PLACE)
                r.warnings.append("Standortangaben (GPS/Ort) vorhanden")
        alt = as_float(v.get("GPSAltitude"))
        if alt is not None and alt != 0:
            below = str(v.get("GPSAltitudeRef", "0")) in ("1", "Below Sea Level")
            r.add(GROUP, "Höhe", f"{_num(-alt if below and alt > 0 else alt)} m über dem Meer", risk=RISK_WARN, cat=CAT_PLACE)
        for tag, label, extra in (("GPSImgDirection", "Blickrichtung der Kamera", "GPSImgDirectionRef"),
                                  ("GPSTrack", "Bewegungsrichtung", "GPSTrackRef"),
                                  ("GPSDestBearing", "Richtung zum Ziel", "GPSDestBearingRef")):
            d = as_float(v.get(tag))
            if d is not None:
                ref = " (magnetisch Nord)" if str(v.get(extra, "T")).upper().startswith("M") else ""
                r.add(GROUP, label, f"{_num(d)}° – {compass(d)}{ref}", risk=RISK_INFO, cat=CAT_PLACE)
        sp = as_float(v.get("GPSSpeed"))
        if sp is not None and sp > 0:
            ref = str(v.get("GPSSpeedRef", "K")).upper()[:1]
            kmh = sp * {"K": 1, "M": 1.609344, "N": 1.852}.get(ref, 1)
            r.add(GROUP, "Geschwindigkeit", f"{_num(kmh)} km/h", risk=RISK_INFO,
                  note="z. B. im Auto oder Zug aufgenommen" if kmh > 20 else "")
        err = as_float(v.get("GPSHPositioningError")) or as_float(v.get("LocationAccuracyHorizontal"))
        if err:
            r.add(GROUP, "Genauigkeit", f"± {_num(err)} m", note="je kleiner, desto genauer der Standort")
        dop = as_float(v.get("GPSDOP"))
        if dop:
            r.add(GROUP, "Messgüte (DOP)", _num(dop), note="unter 2 sehr gut, über 10 ungenau")
        when = v.get("GPSDateTime") or (f"{v['GPSDateStamp']} {v['GPSTimeStamp']}" if v.get("GPSDateStamp")
                                        and v.get("GPSTimeStamp") is not None else None)
        if when:
            r.add(GROUP, "GPS-Zeit (UTC)", str(when), risk=RISK_INFO, note="Weltzeit vom Satelliten, unabhängig von der Geräteuhr")
        for tag, label in (("GPSProcessingMethod", "Ortungsverfahren"), ("GPSSatellites", "Satelliten"),
                           ("GPSMapDatum", "Kartenbezug"), ("GPSAreaInformation", "Gebiet"),
                           ("GPSMeasureMode", "Messart")):
            if v.get(tag) not in (None, ""):
                val = {"2": "2D", "3": "3D"}.get(str(v[tag]), str(v[tag])) if tag == "GPSMeasureMode" else str(v[tag])
                r.add(GROUP, label, val, risk=RISK_WARN if tag == "GPSAreaInformation" else "",
                      cat=CAT_PLACE if tag == "GPSAreaInformation" else "")
        dlat, dlon = as_float(v.get("GPSDestLatitude")), as_float(v.get("GPSDestLongitude"))
        if dlat is not None and dlon is not None and (dlat or dlon):
            r.add(GROUP, "Zielort", f"{dlat:.6f}, {dlon:.6f}", risk=RISK_WARN, cat=CAT_PLACE)
        return r
